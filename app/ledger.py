"""借贷池份额奖励台账 —— 纯领域逻辑（不依赖 Flask / 数据库）。

业务规则（与任务约定一一对应）：

* 份额、奖励一律使用整数最小单位，不做任何浮点运算。
* 设置两个相邻奖励期：P1 = [s1, e1)，P2 = [e1, e2)；每期有奖励总额 R1 / R2。
  区间含起块、不含止块。
* 份额从零开始；块高只进不退；存入 / 取回 / 转让都按录入时的当前块高记账。
* 份额不足时整笔交易拒绝（先校验后变更，状态不留任何痕迹）。
* 地址 A 在期 [s, e) 的权重：
      W_A = sum_{b=s}^{e-1} 余额_A(第 b 块结束时)
  余额只在事件块上变化，因此用“事件区间法”求和，复杂度 O(事件数)，
  绝不逐块展开，块高可达 10**12。
* 分奖（最大余数法）：
      q_A = floor(R * W_A / W)，余数 r_A = R*W_A - q_A*W；
  先发 q_A；剩余 k = R - sum q_A 个最小单位，按 r_A 从大到小逐个 +1，
  余数平手时按地址字典序升序，靠前的地址先补。
* 总权重 W = 0 时本期不发。
* 块高到达止块（head >= e）后可封账；封账是一次性快照，封账后列出各地址
  应领额并开放领取；每个地址在每个奖励期只能领取一次。
* 封账 P1 之后、P2 结束之前，下一期仍可正常存取与转让（新事件块高 >= e1，
  不会回写 P1 的半开区间）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

STATE_VERSION = 1
MAX_BLOCK_HINT = 10**12  # 任务要求块高可达 10^12；整数本身没有上限，仅用于提示

# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class LedgerError(Exception):
    """领域错误基类，status_code 供 Web 层映射 HTTP 状态。"""

    status_code = 400


class ValidationError(LedgerError):
    """输入不合法。"""


class InsufficientShares(LedgerError):
    """份额不足，整笔退回。"""


class NotFound(LedgerError):
    status_code = 404


class StateConflict(LedgerError):
    """与当前状态冲突（重复封账 / 重复领取 / 未封账领取等）。"""

    status_code = 409


class AlreadySealed(StateConflict):
    pass


class AlreadyClaimed(StateConflict):
    pass


class NotSealed(StateConflict):
    pass


class NothingToClaim(LedgerError):
    pass


# ---------------------------------------------------------------------------
# 基础解析 / 校验
# ---------------------------------------------------------------------------

def as_int(value: Any, field: str, *, minimum: int = 0) -> int:
    """把 JSON 整数或十进制数字字符串严格转成非负（或 >= minimum）整数。

    拒绝 bool、浮点、负数、含空白/非数字的字符串，避免 10^12 量级的精度问题。
    """
    if isinstance(value, bool):
        raise ValidationError(f"{field} 必须是整数，不能是布尔值")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or not text.isdigit():
            raise ValidationError(f"{field} 必须是十进制整数（最小单位），收到 {value!r}")
        result = int(text)
    else:
        raise ValidationError(f"{field} 必须是整数，收到 {type(value).__name__}")
    if result < minimum:
        raise ValidationError(f"{field} 不能小于 {minimum}")
    return result


def require_positive_int(value: Any, field: str) -> int:
    return as_int(value, field, minimum=1)


def normalize_address(address: Any) -> str:
    """地址为非空字符串：1..64 字符，不含空白与控制字符（支持字母数字/中文等）。"""
    if not isinstance(address, str):
        raise ValidationError(f"地址必须是字符串，收到 {type(address).__name__}")
    addr = address.strip()
    if not addr:
        raise ValidationError("地址不能为空")
    if len(addr) > 64:
        raise ValidationError("地址长度不能超过 64 个字符")
    if any(ch.isspace() or ord(ch) < 32 for ch in addr):
        raise ValidationError(f"地址不能包含空白或控制字符：{addr!r}")
    return addr


# ---------------------------------------------------------------------------
# 状态构造
# ---------------------------------------------------------------------------

def _make_period(index: int, start: int, end: int, reward: int) -> Dict[str, Any]:
    if start >= end:
        raise ValidationError(f"奖励期 {index} 的起块必须小于止块（[起, 止)）")
    return {
        "id": f"p{index}",
        "index": index,
        "name": f"奖励期 {index}",
        "start": start,
        "end": end,
        "reward": reward,
        # 封账状态
        "sealed": False,
        "sealed_at": None,
        "total_weight": None,
        "total_allocated": None,
        "allocations": {},
    }


def validate_period_config(
    p1_start: Any,
    p1_end: Any,
    p1_reward: Any,
    p2_end: Any,
    p2_reward: Any,
) -> List[Dict[str, Any]]:
    """构造两个相邻奖励期：P1=[s1,e1)，P2=[e1,e2)。"""
    s1 = as_int(p1_start, "第一期起块")
    e1 = as_int(p1_end, "第一期止块")
    r1 = as_int(p1_reward, "第一期奖励总额")
    e2 = as_int(p2_end, "第二期止块")
    r2 = as_int(p2_reward, "第二期奖励总额")
    if s1 >= e1:
        raise ValidationError("第一期必须满足 起块 < 止块")
    if e1 >= e2:
        raise ValidationError("第二期止块必须晚于第一期止块（两期相邻：第二期起块=第一期止块）")
    return [
        _make_period(1, s1, e1, r1),
        _make_period(2, e1, e2, r2),
    ]


def new_state(periods: List[Dict[str, Any]], head: int = 0) -> Dict[str, Any]:
    head = as_int(head, "当前块高")
    if len(periods) != 2:
        raise ValidationError("必须恰好设置两个相邻奖励期")
    p1, p2 = periods
    if p1["id"] != "p1" or p2["id"] != "p2":
        raise ValidationError("奖励期标识必须为 p1 / p2")
    if p2["start"] != p1["end"]:
        raise ValidationError("两个奖励期必须相邻：第二期起块必须等于第一期止块")
    if p1["start"] < 0 or p1["start"] >= p1["end"] or p1["end"] >= p2["end"]:
        raise ValidationError("奖励期区间不合法")
    return {
        "version": STATE_VERSION,
        "head": head,
        "periods": periods,
        # address -> 当前份额（所有事件累计后的最新余额）
        "balances": {},
        # 事件流水，seq 单调递增；事件块高在正常录入流程中非递减
        "events": [],
        # 领取记录：{period_id, address, amount, block, seq}
        "claims": [],
        "seq": 0,
    }


def build_fresh_state(
    p1_start: Any = 100,
    p1_end: Any = 200,
    p1_reward: Any = 1_000_000,
    p2_end: Any = 300,
    p2_reward: Any = 2_000_000,
) -> Dict[str, Any]:
    """空白账本：两个默认相邻奖励期，份额从零，块高 0。"""
    return new_state(validate_period_config(p1_start, p1_end, p1_reward, p2_end, p2_reward))


# ---------------------------------------------------------------------------
# 块高推进与操作录入
# ---------------------------------------------------------------------------

def advance(state: Dict[str, Any], target: Any = None, step: Any = 1) -> int:
    """向前推进块高。

    * 传 target：直接跳到 target，要求 target >= 当前块高（只能前进）。
    * 不传 target：当前块高 + step（step 为正整数）。
    """
    current = state["head"]
    if target is None or target == "":
        delta = require_positive_int(step, "推进块数")
        new_head = current + delta
    else:
        new_head = as_int(target, "目标块高")
        if new_head < current:
            raise ValidationError(
                f"块高只能向前推进：当前 {current}，不能回退到 {new_head}"
            )
    state["head"] = new_head
    return new_head


def _append_event(
    state: Dict[str, Any],
    kind: str,
    address: str,
    amount: int,
    to: Optional[str],
    note: str,
) -> Dict[str, Any]:
    state["seq"] += 1
    event = {
        "seq": state["seq"],
        "block": state["head"],
        "type": kind,
        "address": address,
        "amount": amount,
        "to": to,
        "note": note or "",
    }
    state["events"].append(event)
    return event


def apply_operation(
    state: Dict[str, Any],
    kind: str,
    address: Any,
    amount: Any,
    to: Any = None,
    note: str = "",
) -> Dict[str, Any]:
    """录入一笔存入 / 取回 / 转让，按当前块高记账。

    份额不足时抛出 InsufficientShares，且不修改 state（整笔退回）。
    """
    if kind not in ("deposit", "withdraw", "transfer"):
        raise ValidationError(f"未知操作类型：{kind!r}")
    qty = require_positive_int(amount, "数量")
    addr = normalize_address(address)
    recipient = None
    if kind == "transfer":
        recipient = normalize_address(to)
        if recipient == addr:
            raise ValidationError("转让的转出地址与转入地址不能相同")

    balances = state["balances"]
    available = balances.get(addr, 0)

    # —— 先做全部校验，任何一项失败都不动状态 ——
    if kind == "withdraw" and available < qty:
        raise InsufficientShares(
            f"地址 {addr} 份额不足，整笔取回已退回：当前份额 {available}，申请取回 {qty}"
        )
    if kind == "transfer" and available < qty:
        raise InsufficientShares(
            f"地址 {addr} 份额不足，整笔转让已退回：当前份额 {available}，申请转让 {qty}"
        )

    # —— 校验通过后才变更 ——
    if kind == "deposit":
        balances[addr] = available + qty
    elif kind == "withdraw":
        balances[addr] = available - qty  # 允许归零，保留键以便展示
    else:
        balances[addr] = available - qty
        balances[recipient] = balances.get(recipient, 0) + qty

    return _append_event(state, kind, addr, qty, recipient, note)


# ---------------------------------------------------------------------------
# 权重：事件区间法（不逐块展开）
# ---------------------------------------------------------------------------

def known_addresses(state: Dict[str, Any]) -> List[str]:
    """所有在余额表或事件流中出现过的地址，字典序去重。"""
    addrs = set(state["balances"].keys())
    for ev in state["events"]:
        addrs.add(ev["address"])
        if ev.get("to"):
            addrs.add(ev["to"])
    return sorted(addrs)


def address_end_balances(
    state: Dict[str, Any], address: str
) -> List[Tuple[int, int]]:
    """返回该地址 (事件块, 该块结束时累计余额) 的折点序列。

    同一块上的多笔事件先合并增量，因此折点块严格递增；
    序列中第 i 个余额对区块 [b_i, b_{i+1}) 的每一块结束时成立。
    """
    delta_by_block: Dict[int, int] = {}
    for ev in state["events"]:
        delta = 0
        if ev["type"] == "deposit" and ev["address"] == address:
            delta = ev["amount"]
        elif ev["type"] == "withdraw" and ev["address"] == address:
            delta = -ev["amount"]
        elif ev["type"] == "transfer":
            if ev["address"] == address:
                delta = -ev["amount"]
            elif ev.get("to") == address:
                delta = ev["amount"]
        if delta:
            delta_by_block[ev["block"]] = delta_by_block.get(ev["block"], 0) + delta

    points: List[Tuple[int, int]] = []
    balance = 0
    for block in sorted(delta_by_block):
        balance += delta_by_block[block]
        points.append((block, balance))
    return points


def compute_weights(state: Dict[str, Any], period: Dict[str, Any]) -> Dict[str, int]:
    """计算每个地址在期 [start, end) 内“每块结束份额之和”。

    对每个余额折点区间 [b_i, b_{i+1})，与奖励期区间求交，
    贡献 = 期末余额 * 相交块数。块高到 10^12 也只是几次整数乘法。
    """
    start, end = period["start"], period["end"]
    weights: Dict[str, int] = {}
    for addr in known_addresses(state):
        points = address_end_balances(state, addr)
        weight = 0
        for i, (block, balance) in enumerate(points):
            next_block = points[i + 1][0] if i + 1 < len(points) else None
            lo = max(start, block)
            hi = end if next_block is None else min(end, next_block)
            if hi > lo:
                weight += balance * (hi - lo)
        weights[addr] = weight
    return weights


# ---------------------------------------------------------------------------
# 分奖：舍尾 + 最大余数补齐
# ---------------------------------------------------------------------------

def allocate_rewards(
    reward: Any, weights: Dict[str, int]
) -> Tuple[Dict[str, int], int]:
    """按权重比例分配整数奖励。

    返回 (allocations, 实际分出总额)。allocations 对所有传入地址都有键
    （权重为 0 时为 0），键按地址字典序排列。
    """
    total_reward = as_int(reward, "奖励总额")
    allocations = {addr: 0 for addr in sorted(weights)}
    total_weight = sum(weights.values())

    if total_weight == 0 or total_reward == 0:
        return allocations, 0

    floors: Dict[str, int] = {}
    remainders: Dict[str, int] = {}
    base_total = 0
    for addr, weight in weights.items():
        quotient, remainder = divmod(total_reward * weight, total_weight)
        floors[addr] = quotient
        remainders[addr] = remainder
        allocations[addr] = quotient
        base_total += quotient

    leftover = total_reward - base_total
    # 余数从大到小；平手按地址字典序升序（靠前先补）。
    ranked = sorted(weights.keys(), key=lambda a: (-remainders[a], a))
    if leftover < 0 or leftover > len(ranked):  # 理论上不会发生，防御性检查
        raise LedgerError("分奖余数补齐数量异常，请检查权重与奖励")
    for addr in ranked[:leftover]:
        allocations[addr] += 1

    distributed = sum(allocations.values())
    if distributed != total_reward:
        raise LedgerError(f"分奖总额不平：应发 {total_reward}，实发 {distributed}")
    return allocations, distributed


# ---------------------------------------------------------------------------
# 封账与领取
# ---------------------------------------------------------------------------

def get_period(state: Dict[str, Any], period_id: str) -> Dict[str, Any]:
    for period in state["periods"]:
        if period["id"] == period_id:
            return period
    raise NotFound(f"未知奖励期：{period_id!r}（只有 p1 / p2）")


def seal_period(state: Dict[str, Any], period_id: str) -> Dict[str, Any]:
    """封账：到达止块后计算权重与分配并冻结到期间记录上。"""
    period = get_period(state, period_id)
    if period["sealed"]:
        raise AlreadySealed(f"奖励期 {period_id} 已经封账，不能重复封账")
    if state["head"] < period["end"]:
        raise StateConflict(
            f"当前块高 {state['head']} 尚未到达止块 {period['end']}，"
            f"还需推进 {period['end'] - state['head']} 块才能封账"
        )

    weights = compute_weights(state, period)
    allocations, distributed = allocate_rewards(period["reward"], weights)

    period["sealed"] = True
    period["sealed_at"] = state["head"]
    period["total_weight"] = sum(weights.values())
    period["allocations"] = allocations
    period["total_allocated"] = distributed
    return period


def claimed_map(state: Dict[str, Any], period_id: str) -> Dict[str, Dict[str, Any]]:
    return {
        claim["address"]: claim
        for claim in state["claims"]
        if claim["period_id"] == period_id
    }


def claim_reward(state: Dict[str, Any], period_id: str, address: Any) -> Dict[str, Any]:
    """某地址领取某期奖励；每地址每期仅一次。"""
    period = get_period(state, period_id)
    addr = normalize_address(address)
    if not period["sealed"]:
        raise NotSealed(f"奖励期 {period_id} 尚未封账，应领额未公布，暂不能领取")

    amount = period["allocations"].get(addr, 0)
    if amount <= 0:
        raise NothingToClaim(f"地址 {addr} 在奖励期 {period_id} 的应领额为 0，无需领取")

    for claim in state["claims"]:
        if claim["period_id"] == period_id and claim["address"] == addr:
            raise AlreadyClaimed(
                f"地址 {addr} 在奖励期 {period_id} 已经于块高 {claim['block']} 领取过，"
                f"每地址每期只付一次"
            )

    state["seq"] += 1
    record = {
        "seq": state["seq"],
        "period_id": period_id,
        "address": addr,
        "amount": amount,
        "block": state["head"],
    }
    state["claims"].append(record)
    return record


# ---------------------------------------------------------------------------
# 视图模型（供 Web/前端一次取齐）
# ---------------------------------------------------------------------------

def build_view(state: Dict[str, Any]) -> Dict[str, Any]:
    period_views: List[Dict[str, Any]] = []
    for period in state["periods"]:
        weights = compute_weights(state, period)
        total_weight = sum(weights.values())
        preview_alloc, preview_total = allocate_rewards(period["reward"], weights)
        claimed = claimed_map(state, period["id"])
        period_views.append(
            {
                "id": period["id"],
                "index": period["index"],
                "name": period["name"],
                "start": period["start"],
                "end": period["end"],
                "reward": period["reward"],
                "sealed": period["sealed"],
                "sealed_at": period["sealed_at"],
                "total_weight": total_weight,
                "weights": weights,
                "preview_alloc": preview_alloc,
                "preview_total": preview_total,
                "allocations": period["allocations"] if period["sealed"] else None,
                "total_allocated": period["total_allocated"],
                "claimed": {
                    addr: {"amount": c["amount"], "block": c["block"], "seq": c["seq"]}
                    for addr, c in claimed.items()
                },
                "can_seal": (not period["sealed"]) and state["head"] >= period["end"],
                "blocks_to_end": max(0, period["end"] - state["head"]),
            }
        )

    balances = [
        {"address": addr, "shares": state["balances"][addr]}
        for addr in sorted(state["balances"], key=lambda a: (-state["balances"][a], a))
    ]
    return {
        "head": state["head"],
        "periods": period_views,
        "balances": balances,
        "total_shares": sum(state["balances"].values()),
        "events": list(state["events"]),
        "claims": list(state["claims"]),
        "seq": state["seq"],
    }


# ---------------------------------------------------------------------------
# 合成样例
# ---------------------------------------------------------------------------

SAMPLE_CONFIG: Dict[str, int] = {
    "p1_start": 100,
    "p1_end": 200,
    "p1_reward": 1_000_000,
    "p2_end": 300,
    "p2_reward": 2_000_000,
}

# (块高, 类型, 主地址, 数量, 对手地址[转让时])
SAMPLE_SCRIPT: List[Tuple[Any, ...]] = [
    (50, "deposit", "alice", 1_000),
    (80, "deposit", "bob", 3_000),
    (100, "deposit", "carol", 2_000),       # P1 起块，当日存入计入 P1
    (120, "transfer", "alice", 300, "bob"),
    (150, "deposit", "dave", 500),
    (150, "withdraw", "carol", 500),         # 同一块两笔
    (199, "withdraw", "bob", 400),          # P1 最后一块
    (200, "transfer", "alice", 200, "carol"),  # 跨期转让：200=P1止=P2起
    (210, "deposit", "dave", 1_500),
    (240, "transfer", "bob", 600, "dave"),
    (260, "withdraw", "carol", 800),
    (299, "deposit", "alice", 100),          # P2 倒数第二块
    (300, "deposit", "erin", 777),          # 止块当天：不计入 P2，权重为 0
]


def build_sample_state() -> Dict[str, Any]:
    """构造合成样例：从零份额出发，走真实的“推进块高 + 录入操作”路径。"""
    cfg = SAMPLE_CONFIG
    state = build_fresh_state(
        cfg["p1_start"],
        cfg["p1_end"],
        cfg["p1_reward"],
        cfg["p2_end"],
        cfg["p2_reward"],
    )
    for step in SAMPLE_SCRIPT:
        block = step[0]
        advance(state, block)
        kind = step[1]
        if kind == "transfer":
            _, _, sender, qty, recipient = step
            apply_operation(state, "transfer", sender, qty, to=recipient,
                            note="合成样例")
        else:
            _, _, addr, qty = step
            apply_operation(state, kind, addr, qty, note="合成样例")
    advance(state, 300)  # 块高到达 P2 止块，两期都具备封账条件
    return state
