"""Flask API 端到端测试：路由、错误码、SQLite 持久化、完整业务走查。"""

import json
import os

import pytest

from app.web import create_app


@pytest.fixture()
def client(tmp_path):
    db = str(tmp_path / "test-ledger.db")
    app = create_app(db_path=db, initial="blank")
    app.testing = True
    with app.test_client() as c:
        yield c


def post(client, path, payload=None):
    return client.post(path, data=json.dumps(payload or {}),
                       content_type="application/json")


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True and body["periods"] == ["p1", "p2"]


def test_index_serves_page(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "借贷池份额奖励台".encode() in resp.data
    assert b"app.js" in resp.data


def test_blank_state_starts_at_zero(client):
    body = client.get("/api/state").get_json()
    assert body["state"]["head"] == 0
    assert body["view"]["total_shares"] == 0
    assert body["view"]["periods"][0]["start"] == 100


def test_full_walkthrough_cross_period_transfer_and_duplicate_claim(client):
    # 自定义小跨度两期：P1=[10,20) R=100；P2=[20,30) R=200
    r = post(client, "/api/setup", {
        "p1_start": 10, "p1_end": 20, "p1_reward": 100,
        "p2_end": 30, "p2_reward": 200,
    })
    assert r.status_code == 200, r.get_data(as_text=True)

    # 块 5：alice 存入 100；块 15：bob 存入 300
    assert post(client, "/api/advance", {"to": 5}).status_code == 200
    r = post(client, "/api/ops/deposit", {"address": "alice", "amount": "100"})
    assert r.status_code == 200
    assert post(client, "/api/advance", {"to": 15}).status_code == 200
    assert post(client, "/api/ops/deposit", {"address": "bob", "amount": "300"}).status_code == 200

    # 推进到边界块 20，做跨期转让 60：P1 不含块20，P2 从块20起算
    assert post(client, "/api/advance", {"to": 20}).status_code == 200
    r = post(client, "/api/ops/transfer", {"from": "alice", "to": "carol", "amount": 60})
    assert r.status_code == 200, r.get_data(as_text=True)

    # 未到止块不能封 P1？此时 head=20 == e1=20，可以封
    r = post(client, "/api/periods/p1/seal", {})
    assert r.status_code == 200, r.get_data(as_text=True)
    p1 = r.get_json()["period"]
    # P1 权重：alice 块[10,20)? 她的事件在块5（早于起块10）余额100 贯穿 [10,20)
    # => 100*10=1000；bob 块[15,20) 5块*300=1500。W=2500
    assert p1["total_weight"] == 2500
    # R=100：alice = floor(100*1000/2500)=40；bob=60 整除
    assert p1["allocations"] == {"alice": 40, "bob": 60, "carol": 0}

    # P1 封账期间 P2 仍可操作：块 25 carol 取回？carol 有 60，取回 10
    assert post(client, "/api/advance", {"to": 25}).status_code == 200
    r = post(client, "/api/ops/withdraw", {"address": "carol", "amount": 10})
    assert r.status_code == 200

    # 领取 P1：alice 成功，重复领取被拒 409
    r = post(client, "/api/periods/p1/claim", {"address": "alice"})
    assert r.status_code == 200 and r.get_json()["claim"]["amount"] == 40
    r = post(client, "/api/periods/p1/claim", {"address": "alice"})
    assert r.status_code == 409
    assert "只付一次" in r.get_json()["error"]["message"]
    # bob 领取 60
    assert post(client, "/api/periods/p1/claim", {"address": "bob"}).status_code == 200
    # carol P1 应领 0 -> 400
    r = post(client, "/api/periods/p1/claim", {"address": "carol"})
    assert r.status_code == 400

    # 重复封账被拒
    r = post(client, "/api/periods/p1/seal", {})
    assert r.status_code == 409

    # 推进到 P2 止块 30 并封账
    assert post(client, "/api/advance", {"to": 30}).status_code == 200
    r = post(client, "/api/periods/p2/seal", {})
    assert r.status_code == 200, r.get_data(as_text=True)
    p2 = r.get_json()["period"]
    # P2 [20,30) 权重：
    # alice：块20转让后余额40 全程10块 -> 400
    # bob：300 全程 -> 3000
    # carol：块20转入60（块[20,25) 5块*60=300），块25取回10余50（[25,30) 5*50=250）-> 550
    assert p2["total_weight"] == 3950
    # R=200 分配并验证总额
    assert p2["total_allocated"] == 200
    assert sum(p2["allocations"].values()) == 200
    # alice 在 P2 仍可领取（与 P1 独立）
    r = post(client, "/api/periods/p2/claim", {"address": "alice"})
    assert r.status_code == 200
    r = post(client, "/api/periods/p2/claim", {"address": "alice"})
    assert r.status_code == 409


def test_insufficient_shares_api_returns_400_and_state_unchanged(client):
    post(client, "/api/setup", {
        "p1_start": 0, "p1_end": 100, "p1_reward": 10,
        "p2_end": 200, "p2_reward": 20,
    })
    post(client, "/api/ops/deposit", {"address": "alice", "amount": "100"})
    before = client.get("/api/state").get_json()["state"]
    r = post(client, "/api/ops/transfer", {"from": "alice", "to": "bob", "amount": "101"})
    assert r.status_code == 400
    body = r.get_json()
    assert body["ok"] is False and "份额不足" in body["error"]["message"]
    after = client.get("/api/state").get_json()["state"]
    assert after == before  # 整笔退回，状态字节级一致（同序列化结构）
    # 合法转让仍可成功
    r = post(client, "/api/ops/transfer", {"from": "alice", "to": "bob", "amount": "40"})
    assert r.status_code == 200
    st = client.get("/api/state").get_json()["state"]
    assert st["balances"] == {"alice": 60, "bob": 40}


def test_advance_backwards_rejected(client):
    post(client, "/api/advance", {"to": 50})
    r = post(client, "/api/advance", {"to": 49})
    assert r.status_code == 400


def test_seal_before_end_rejected(client):
    r = post(client, "/api/periods/p1/seal", {})  # head=0, end=100
    assert r.status_code == 409


def test_claim_before_seal_rejected(client):
    r = post(client, "/api/periods/p1/claim", {"address": "alice"})
    assert r.status_code == 409


def test_sample_endpoint_loads_demo(client):
    r = post(client, "/api/sample", {})
    assert r.status_code == 200
    view = r.get_json()["view"]
    assert view["head"] == 300
    assert len(view["events"]) == 13
    assert view["periods"][0]["total_weight"] == 599_600
    assert view["periods"][1]["total_weight"] == 663_100


def test_persistence_across_app_instances(tmp_path):
    db = str(tmp_path / "persist.db")
    app1 = create_app(db_path=db, initial="blank")
    app1.testing = True
    with app1.test_client() as c:
        post(c, "/api/ops/deposit", {"address": "alice", "amount": 777})
    app2 = create_app(db_path=db, initial="blank")  # 已有数据，不应被样例覆盖
    app2.testing = True
    with app2.test_client() as c:
        body = c.get("/api/state").get_json()
        assert body["state"]["balances"] == {"alice": 777}


def test_bad_json_and_unknown_route(client):
    r = client.post("/api/advance", data="not-json", content_type="application/json")
    assert r.status_code == 400
    r = client.get("/api/nope")
    assert r.status_code == 404
    assert r.get_json()["ok"] is False
