"""命令行工具：初始化 / 重置 SQLite 中的合成样例。

用法：
    python -m app.cli ensure-sample [--db PATH]   # 库为空时写入样例（容器入口用）
    python -m app.cli seed [--reset] [--db PATH]   # 写入样例，--reset 先清空
"""

from __future__ import annotations

import argparse
import os
from typing import List, Optional

from .ledger import build_sample_state
from .store import Store

DEFAULT_DB = os.environ.get("LEDGER_DB", os.path.join(os.getcwd(), "data", "ledger.db"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="借贷池奖励台账：数据初始化工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ensure = sub.add_parser("ensure-sample", help="数据库为空时载入合成样例")
    p_ensure.add_argument("--db", default=DEFAULT_DB)

    p_seed = sub.add_parser("seed", help="载入合成样例")
    p_seed.add_argument("--db", default=DEFAULT_DB)
    p_seed.add_argument("--reset", action="store_true", help="覆盖已有数据")

    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        existing = store.load()
        if args.cmd == "ensure-sample":
            if existing is None:
                store.save(build_sample_state())
                print(f"[cli] 已在 {args.db} 写入合成样例")
            else:
                print(f"[cli] {args.db} 已有数据，保持不变")
        elif args.cmd == "seed":
            if existing is not None and not args.reset:
                print(f"[cli] {args.db} 已存在数据；如需覆盖请加 --reset")
                return 1
            store.save(build_sample_state())
            print(f"[cli] 合成样例已写入 {args.db}")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
