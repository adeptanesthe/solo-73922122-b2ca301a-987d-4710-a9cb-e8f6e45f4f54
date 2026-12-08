#!/usr/bin/env python3
"""对正在运行的网页服务做端到端实测（仅用标准库）。

用法：
    python3 scripts/live_check.py [BASE_URL]

默认 BASE_URL=http://127.0.0.1:8000

核验内容：
  1. 页面与静态资源可访问、健康检查正常；
  2. 新建两个相邻小奖励期，走“推进块高 -> 存入 -> 跨期转让 -> 封账 -> 领取”；
  3. 份额不足整笔退回（HTTP 400 且账目不变）；
  4. 跨期转让落在边界块 e1=200：P1 不含、P2 含，权重为独立手算值；
  5. 每地址每期只付一次：重复领取返回 409；
  6. 封账 P1 后 P2 仍可存取；重复封账 409；
  7. 载入合成样例，两期封账、逐地址领取、重复领取被拒。
"""

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

passed = 0
failed = 0
lines = []


def record(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        lines.append(f"  PASS  {name} {detail}")
        print(f"PASS  {name} {detail}")
    else:
        failed += 1
        lines.append(f"  FAIL  {name} {detail}")
        print(f"FAIL  {name} {detail}")


def call(method, path, payload=None, raw=False):
    url = BASE + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, (body if raw else json.loads(body))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body}
        return exc.code, parsed


def get_text(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def main():
    print(f"== 在线核验目标：{BASE} ==\n")

    # 0. 页面 / 静态资源 / 健康检查
    status, health = call("GET", "/healthz")
    record("健康检查 /healthz", status == 200 and health.get("ok") is True,
           f"head={health.get('head')}")
    status, page = get_text("/")
    record("首页 HTML 返回 200 且含标题", status == 200 and "借贷池份额奖励台" in page,
           f"HTTP {status}")
    for asset in ("/static/app.js", "/static/style.css"):
        status, _ = get_text(asset)
        record(f"静态资源 {asset}", status == 200, f"HTTP {status}")

    # 1. 自定义两期 P1=[10,20) R=100；P2=[20,30) R=200
    status, body = call("POST", "/api/setup", {
        "p1_start": "10", "p1_end": "20", "p1_reward": "100",
        "p2_end": "30", "p2_reward": "200",
    })
    record("设置两个相邻奖励期", status == 200 and body["view"]["periods"][1]["start"] == 20,
           f"HTTP {status}")

    call("POST", "/api/advance", {"to": "5"})
    status, body = call("POST", "/api/ops/deposit", {"address": "alice", "amount": "100"})
    record("块5 alice 存入 100", status == 200, body.get("error", {}).get("message", ""))

    call("POST", "/api/advance", {"to": "15"})
    status, body = call("POST", "/api/ops/deposit", {"address": "bob", "amount": "300"})
    record("块15 bob 存入 300", status == 200, body.get("error", {}).get("message", ""))

    # 2. 边界块 20 的跨期转让
    call("POST", "/api/advance", {"to": "20"})
    status, body = call("POST", "/api/ops/transfer",
                        {"from": "alice", "to": "carol", "amount": "60"})
    record("块20 跨期转让 alice→carol 60", status == 200,
           f"event.block={body.get('event', {}).get('block')}")

    # 3. 份额不足整笔退回
    before = call("GET", "/api/state")[1]["state"]
    status, body = call("POST", "/api/ops/transfer",
                        {"from": "alice", "to": "dave", "amount": "999"})
    after = call("GET", "/api/state")[1]["state"]
    record("份额不足返回 400", status == 400 and "份额不足" in body["error"]["message"],
           body.get("error", {}).get("message", "")[:60])
    record("不足额交易整笔退回（账目不变、无流水）", after == before, "")
    record("退回后 alice 仍为 40、carol 为 60",
           after["balances"].get("alice") == 40 and after["balances"].get("carol") == 60,
           str(after["balances"]))

    # 4. 封 P1 并核对区间权重
    status, body = call("POST", "/api/periods/p1/seal", {})
    p1 = body.get("period", {})
    record("P1 在 head=20 封账成功", status == 200 and p1.get("sealed") is True,
           f"total_weight={p1.get('total_weight')}")
    record("P1 权重为手算值 {alice:1000, bob:1500, carol:0}",
           p1.get("total_weight") == 2500
           and p1.get("allocations") == {"alice": 40, "bob": 60, "carol": 0},
           f"weights/alloc={p1.get('allocations')}")

    # 5. 领取 + 重复领取
    status, body = call("POST", "/api/periods/p1/claim", {"address": "alice"})
    record("alice 领取 P1 应领 40",
           status == 200 and body["claim"]["amount"] == 40,
           f"claim={body.get('claim')}")
    status, body = call("POST", "/api/periods/p1/claim", {"address": "alice"})
    record("alice 重复领取 P1 被拒 409",
           status == 409 and "只付一次" in body["error"]["message"],
           body.get("error", {}).get("message", "")[:70])
    status, body = call("POST", "/api/periods/p1/claim", {"address": "bob"})
    record("bob 领取 P1 应领 60", status == 200 and body["claim"]["amount"] == 60, "")
    status, body = call("POST", "/api/periods/p1/claim", {"address": "carol"})
    record("carol P1 应领 0 不可领取", status == 400, body.get("error", {}).get("message", "")[:50])

    # 6. P1 封账后 P2 继续操作
    call("POST", "/api/advance", {"to": "25"})
    status, body = call("POST", "/api/ops/withdraw", {"address": "carol", "amount": "10"})
    record("封账 P1 后块25 carol 取回 10（P2 核算期内）", status == 200,
           body.get("error", {}).get("message", ""))

    # 重复封账
    status, _ = call("POST", "/api/periods/p1/seal", {})
    record("重复封账 P1 被拒 409", status == 409, f"HTTP {status}")

    # 7. 封 P2 并核对
    call("POST", "/api/advance", {"to": "30"})
    status, body = call("POST", "/api/periods/p2/seal", {})
    p2 = body.get("period", {})
    expected_w2 = {"alice": 400, "bob": 3000, "carol": 550}
    record("P2 封账成功且跨期权重正确",
           status == 200 and p2.get("total_weight") == 3950
           and p2.get("allocations", {}).get("alice") == 20
           and sum(p2.get("allocations", {}).values()) == 200,
           f"alloc={p2.get('allocations')}")
    record("P2 分配总额等于奖励 200", p2.get("total_allocated") == 200,
           f"total_allocated={p2.get('total_allocated')}")
    status, body = call("POST", "/api/periods/p2/claim", {"address": "alice"})
    record("alice 在 P2 独立领取（跨期可各领一次）",
           status == 200 and body["claim"]["amount"] == p2["allocations"]["alice"],
           f"amount={body.get('claim', {}).get('amount')}")
    status, body = call("POST", "/api/periods/p2/claim", {"address": "alice"})
    record("alice 重复领取 P2 被拒 409", status == 409,
           body.get("error", {}).get("message", "")[:70])

    # 8. 合成样例：完整封账 + 领取 + 重复领取
    status, body = call("POST", "/api/sample", {})
    record("载入合成样例", status == 200 and len(body["view"]["events"]) == 13,
           f"head={body['view']['head']}")
    sample_alloc = {}
    for pid in ("p1", "p2"):
        status, body = call("POST", f"/api/periods/{pid}/seal", {})
        p = body.get("period", {})
        sample_alloc[pid] = p.get("allocations", {})
        record(f"样例 {pid.upper()} 封账且分奖总额=奖励",
               status == 200 and p.get("total_allocated") == p.get("reward"),
               f"W={p.get('total_weight')} alloc_sum={p.get('total_allocated')}")
        for addr, amount in p.get("allocations", {}).items():
            if amount > 0:
                st_, cl = call("POST", f"/api/periods/{pid}/claim", {"address": addr})
                record(f"样例 {pid.upper()} {addr} 领取 {amount}", st_ == 200,
                       cl.get("error", {}).get("message", ""))
    status, body = call("POST", "/api/periods/p1/claim", {"address": "alice"})
    record("样例 alice P1 重复领取被拒 409", status == 409,
           body.get("error", {}).get("message", "")[:70])

    print("\n== 样例实际分配结果 ==")
    for pid, alloc in sample_alloc.items():
        print(f"  {pid}: {json.dumps(alloc, ensure_ascii=False, sort_keys=True)}")

    print(f"\n== 核验汇总：{passed} 通过 / {failed} 失败 ==")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
