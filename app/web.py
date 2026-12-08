"""Flask Web 层：JSON API + 单页离线界面。

所有业务规则都在 app.ledger 中；本模块只负责 HTTP 解析、持久化与序列化。
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, Optional

from flask import Flask, jsonify, render_template, request

from . import ledger
from .store import Store

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB_PATH = os.path.join(PROJECT_ROOT, "data", "ledger.db")


def create_app(db_path: Optional[str] = None, initial: str = "auto") -> Flask:
    """创建 Flask 应用。

    :param db_path: SQLite 路径；默认读 LEDGER_DB 或项目 data/ledger.db。
    :param initial: 数据库为空时的初始内容：
                    "sample" = 合成样例；"blank" = 空白默认期；
                    "auto"   = 环境变量 AUTO_SEED != "0" 时载入样例，否则空白。
    """
    app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(__file__), "templates"),
        static_folder=os.path.join(os.path.dirname(__file__), "static"),
    )
    app.json.ensure_ascii = False
    app.config["JSON_SORT_KEYS"] = False

    db_path = db_path or os.environ.get("LEDGER_DB") or DEFAULT_DB_PATH
    store = Store(db_path)
    app.extensions["ledger_store"] = store
    app.extensions["ledger_lock"] = threading.RLock()

    if store.load() is None:
        if initial == "sample" or (
            initial == "auto" and os.environ.get("AUTO_SEED", "1") != "0"
        ):
            store.save(ledger.build_sample_state())
        else:
            store.save(ledger.build_fresh_state())

    # ------------------------------------------------------------------ helpers

    def snapshot(state: Dict[str, Any]):
        return {"ok": True, "state": state, "view": ledger.build_view(state)}

    def read_payload() -> Dict[str, Any]:
        ctype = request.content_type or ""
        if "application/json" in ctype:
            data = request.get_json(silent=True)
            if data is None:
                raise ledger.ValidationError("请求体不是合法的 JSON")
            if not isinstance(data, dict):
                raise ledger.ValidationError("请求体必须是 JSON 对象")
            return data
        # 兼容表单编码的 POST（curl -d 或无 JS 场景）
        return request.form.to_dict()

    def mutate(fn):
        """在进程锁内 读取-变更-保存，返回 (state, view)。"""
        store: Store = app.extensions["ledger_store"]
        lock: threading.RLock = app.extensions["ledger_lock"]
        with lock:
            state = store.load()
            if state is None:  # 理论上不会发生，兜底
                state = ledger.build_fresh_state()
            result = fn(state)
            store.save(state)
            return result, ledger.build_view(state), state

    # ------------------------------------------------------------------ pages

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/healthz")
    def healthz():
        store: Store = app.extensions["ledger_store"]
        with app.extensions["ledger_lock"]:
            state = store.load()
        return jsonify(
            {
                "ok": True,
                "service": "lending-pool-rewards",
                "head": (state or {}).get("head"),
                "periods": [p["id"] for p in (state or {}).get("periods", [])],
            }
        )

    # ------------------------------------------------------------------ state

    @app.get("/api/state")
    def api_state():
        store: Store = app.extensions["ledger_store"]
        with app.extensions["ledger_lock"]:
            state = store.load()
            if state is None:
                state = ledger.build_fresh_state()
                store.save(state)
        return jsonify(snapshot(state))

    # ------------------------------------------------------------------ setup

    @app.post("/api/setup")
    def api_setup():
        data = read_payload()
        periods = ledger.validate_period_config(
            data.get("p1_start"),
            data.get("p1_end"),
            data.get("p1_reward"),
            data.get("p2_end"),
            data.get("p2_reward"),
        )
        head = data.get("head", 0)
        state = ledger.new_state(periods, head=head)
        store: Store = app.extensions["ledger_store"]
        with app.extensions["ledger_lock"]:
            store.save(state)
        return jsonify(snapshot(state))

    @app.post("/api/sample")
    def api_load_sample():
        # 显式的演示数据入口：重置为内置合成样例（前端会先弹确认）
        state = ledger.build_sample_state()
        store: Store = app.extensions["ledger_store"]
        with app.extensions["ledger_lock"]:
            store.save(state)
        return jsonify(snapshot(state))

    @app.post("/api/reset")
    def api_reset_blank():
        # 重置为空白账本与默认两期配置（前端会先弹确认）
        state = ledger.build_fresh_state()
        store: Store = app.extensions["ledger_store"]
        with app.extensions["ledger_lock"]:
            store.save(state)
        return jsonify(snapshot(state))

    # ------------------------------------------------------------------ block

    @app.post("/api/advance")
    def api_advance():
        data = read_payload()

        def do(state):
            if data.get("to") is not None and data.get("to") != "":
                return ledger.advance(state, target=data.get("to"))
            return ledger.advance(state, step=data.get("step", 1))

        result, view, state = mutate(do)
        return jsonify({"ok": True, "head": result, "state": state, "view": view})

    # ------------------------------------------------------------------ ops

    def _op_endpoint(kind: str):
        def handler():
            data = read_payload()

            def do(state):
                return ledger.apply_operation(
                    state,
                    kind,
                    data.get("address") if kind != "transfer" else data.get("from"),
                    data.get("amount"),
                    to=data.get("to"),
                    note=str(data.get("note", "") or ""),
                )

            event, view, state = mutate(do)
            return jsonify({"ok": True, "event": event, "state": state, "view": view})

        handler.__name__ = f"api_op_{kind}"
        return handler

    app.add_url_rule(
        "/api/ops/deposit", "api_deposit", _op_endpoint("deposit"), methods=["POST"]
    )
    app.add_url_rule(
        "/api/ops/withdraw", "api_withdraw", _op_endpoint("withdraw"), methods=["POST"]
    )
    app.add_url_rule(
        "/api/ops/transfer", "api_transfer", _op_endpoint("transfer"), methods=["POST"]
    )

    # ------------------------------------------------------------------ seal / claim

    @app.post("/api/periods/<period_id>/seal")
    def api_seal(period_id: str):
        def do(state):
            return ledger.seal_period(state, period_id)

        period, view, state = mutate(do)
        return jsonify({"ok": True, "period": period, "state": state, "view": view})

    @app.post("/api/periods/<period_id>/claim")
    def api_claim(period_id: str):
        data = read_payload()

        def do(state):
            return ledger.claim_reward(state, period_id, data.get("address"))

        record, view, state = mutate(do)
        return jsonify({"ok": True, "claim": record, "state": state, "view": view})

    # ------------------------------------------------------------------ errors

    @app.errorhandler(ledger.LedgerError)
    def handle_ledger_error(exc: ledger.LedgerError):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                }
            ),
            getattr(exc, "status_code", 400),
        )

    @app.errorhandler(404)
    def handle_404(exc):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": {"type": "NotFound", "message": "接口不存在"}}), 404
        return render_template("index.html"), 404

    return app
