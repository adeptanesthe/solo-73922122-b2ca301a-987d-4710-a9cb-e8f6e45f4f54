"""核心台账规则测试：区间权重、最大余数分奖、封账、领取、原子退回、超大块高。"""

import pytest

from app import ledger
from app.ledger import (
    AlreadyClaimed,
    AlreadySealed,
    InsufficientShares,
    NotSealed,
    NothingToClaim,
    ValidationError,
    allocate_rewards,
    apply_operation,
    advance,
    build_sample_state,
    build_fresh_state,
    claim_reward,
    compute_weights,
    seal_period,
    validate_period_config,
    new_state,
)


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------

def make_ledger(p1=(100, 200, 1_000_000), p2_end=300, p2_reward=2_000_000, head=0):
    periods = validate_period_config(*p1, p2_end, p2_reward)
    return new_state(periods, head=head)


def op_at(state, block, kind, address, amount, to=None):
    """按“推进到 block 再录入”的真实流程造事件。"""
    advance(state, block)
    return apply_operation(state, kind, address, amount, to=to)


# ---------------------------------------------------------------------------
# 期间配置
# ---------------------------------------------------------------------------

def test_periods_must_be_adjacent_and_ordered():
    with pytest.raises(ValidationError):
        validate_period_config(100, 200, 10, 200, 20)  # p2_end == p1_end，空区间
    with pytest.raises(ValidationError):
        validate_period_config(200, 100, 10, 300, 20)  # s1 >= e1
    with pytest.raises(ValidationError):
        validate_period_config(0, 10, 10, 10, 20)      # e1 >= e2
    periods = validate_period_config(1, 10, 5, 20, 9)
    assert periods[0]["start"] == 1 and periods[0]["end"] == 10
    assert periods[1]["start"] == 10 and periods[1]["end"] == 20  # 相邻


def test_integer_inputs_reject_float_bool_negative():
    st = make_ledger()
    with pytest.raises(ValidationError):
        apply_operation(st, "deposit", "alice", 10.5)
    with pytest.raises(ValidationError):
        apply_operation(st, "deposit", "alice", True)
    with pytest.raises(ValidationError):
        apply_operation(st, "deposit", "alice", "-5")
    with pytest.raises(ValidationError):
        apply_operation(st, "deposit", "  ", "100")


# ---------------------------------------------------------------------------
# 操作与原子性
# ---------------------------------------------------------------------------

def test_deposit_withdraw_transfer_balances():
    st = make_ledger()
    apply_operation(st, "deposit", "alice", 1000)
    apply_operation(st, "deposit", "bob", 300)
    apply_operation(st, "transfer", "alice", 300, to="bob")
    apply_operation(st, "withdraw", "bob", 100)
    assert st["balances"] == {"alice": 700, "bob": 500}
    assert len(st["events"]) == 4 and st["seq"] == 4


def test_insufficient_withdraw_rolls_back_entirely():
    import copy

    st = make_ledger()
    apply_operation(st, "deposit", "alice", 100)
    snapshot = copy.deepcopy(st)
    with pytest.raises(InsufficientShares):
        apply_operation(st, "withdraw", "alice", 101)
    # 状态完全不变（整笔退回，没有部分扣减，也没有流水）
    assert st == snapshot
    assert st["balances"]["alice"] == 100
    assert len(st["events"]) == 1


def test_insufficient_transfer_rolls_back_both_sides():
    import copy

    st = make_ledger()
    apply_operation(st, "deposit", "alice", 100)
    snapshot = copy.deepcopy(st)
    with pytest.raises(InsufficientShares):
        apply_operation(st, "transfer", "alice", 101, to="carol")
    assert st == snapshot
    assert "carol" not in st["balances"]
    assert len(st["events"]) == 1


def test_transfer_to_same_address_rejected():
    st = make_ledger()
    apply_operation(st, "deposit", "alice", 10)
    with pytest.raises(ValidationError):
        apply_operation(st, "transfer", "alice", 5, to="alice")
    assert st["balances"]["alice"] == 10


def test_block_height_only_forward():
    st = make_ledger(head=50)
    assert advance(st) == 51
    assert advance(st, 100) == 100
    with pytest.raises(ValidationError):
        advance(st, 99)


# ---------------------------------------------------------------------------
# 权重区间数学（含与合成样例一致的手算值）
# ---------------------------------------------------------------------------

def test_weight_is_sum_of_end_of_block_balances():
    # 期 [10, 20)：alice 在块 10 存入 100（块10结束即持有），
    # 块 15 取回 40（块15结束余额 60）。
    st = make_ledger(p1=(10, 20, 1000), p2_end=30)
    op_at(st, 10, "deposit", "alice", 100)
    op_at(st, 15, "withdraw", "alice", 40)
    p1 = st["periods"][0]
    w = compute_weights(st, p1)
    # 块 [10,15) 共 5 块 *100 = 500；块 [15,20) 共 5 块 *60 = 300
    assert w["alice"] == 800


def test_event_at_start_included_event_at_end_excluded():
    st = make_ledger(p1=(100, 200, 10), p2_end=300)
    # 块 100（=起块）存入 1：P1 计入整整 100 块 -> 100
    op_at(st, 100, "deposit", "a", 1)
    # 块 200（=止块，也是 P2 起块）存入 1：P1 不计；P2 [200,300) 计 100
    op_at(st, 200, "deposit", "b", 1)
    p1, p2 = st["periods"]
    w1 = compute_weights(st, p1)
    w2 = compute_weights(st, p2)
    assert w1["a"] == 100 and w1["b"] == 0
    assert w2["a"] == 100 and w2["b"] == 100


def test_cross_period_transfer_at_boundary():
    """跨期转让：块 e1=200 的转让对 P1 不可见、对 P2 从起块可见。"""
    st = build_sample_state()
    p1, p2 = st["periods"]
    w1 = compute_weights(st, p1)
    w2 = compute_weights(st, p2)
    # 与独立手算一致
    assert w1 == {
        "alice": 76_000, "bob": 323_600, "carol": 175_000,
        "dave": 25_000, "erin": 0,
    }
    assert w2 == {
        "alice": 50_100, "bob": 254_000, "carol": 138_000,
        "dave": 221_000, "erin": 0,
    }
    # 边界转让 200：alice 在 P1 末块（199）仍是 700；carol P1 末块是 1500
    # 到 P2，alice 块 [200,299) 余额 500、carol 块 [200,260) 余额 1700
    assert w2["alice"] == 49_500 + 600
    assert w2["carol"] == 102_000 + 36_000


def test_same_block_multiple_events_use_final_end_balance():
    st = make_ledger(p1=(0, 10, 100), p2_end=20)
    op_at(st, 5, "deposit", "a", 10)
    # 同一块再存入 5 再取回 3：块 5 结束余额 12，覆盖块 [5,10) 5 块
    apply_operation(st, "deposit", "a", 5)  # head 仍为 5
    apply_operation(st, "withdraw", "a", 3)
    w = compute_weights(st, st["periods"][0])
    assert w["a"] == 12 * 5


def test_weight_before_period_start_uses_carrying_balance():
    st = make_ledger(p1=(100, 200, 10), p2_end=300)
    op_at(st, 10, "deposit", "a", 7)   # 远早于起块
    w = compute_weights(st, st["periods"][0])
    assert w["a"] == 7 * 100  # 整个期内余额都是 7


# ---------------------------------------------------------------------------
# 分奖算法
# ---------------------------------------------------------------------------

def test_allocation_exact_proportional_no_remainder():
    alloc, total = allocate_rewards(100, {"a": 1, "b": 2, "c": 3})
    # 舍尾：a=16(余4)、b=33(余2)、c=50(余0)，基础合计 99；
    # 唯一剩余单位按最大余数补给 a -> a=17。
    assert alloc == {"a": 17, "b": 33, "c": 50}
    assert total == 100
    assert sum(alloc.values()) == 100


def test_largest_remainder_and_address_tiebreak():
    # W=3, R=10：每人精确值 10/3 -> 舍尾各 3，余 1；
    # k=1，三人余数相同，按地址升序 -> a 补 1。
    alloc, total = allocate_rewards(10, {"c": 1, "a": 1, "b": 1})
    assert alloc == {"a": 4, "b": 3, "c": 3}
    assert total == 10


def test_largest_remainder_ranking():
    # W=3, R=10，权重 a=2 b=1：a 商6余2（20 mod 3=2），b 商3余1
    alloc, total = allocate_rewards(10, {"b": 1, "a": 2})
    assert alloc == {"a": 7, "b": 3}
    assert total == 10


def test_zero_total_weight_distributes_nothing():
    alloc, total = allocate_rewards(1_000_000, {"a": 0, "b": 0})
    assert alloc == {"a": 0, "b": 0} and total == 0


def test_zero_reward_all_zero_even_with_weight():
    alloc, total = allocate_rewards(0, {"a": 3, "b": 1})
    assert alloc == {"a": 0, "b": 0} and total == 0


def test_allocation_never_loses_or_creates_units():
    import random
    rng = random.Random(42)
    for _ in range(200):
        n = rng.randint(1, 8)
        weights = {f"addr{i}": rng.randint(0, 10_000) for i in range(n)}
        reward = rng.randint(0, 10**9)
        alloc, total = allocate_rewards(reward, weights)
        assert total == reward
        assert sum(alloc.values()) == reward
        for addr, w in weights.items():
            assert alloc[addr] >= 0
            # 任何地址所得不超过 按比例上取整
            if sum(weights.values()) > 0:
                assert alloc[addr] <= (reward * w + sum(weights.values()) - 1) // sum(weights.values()) + 1


# ---------------------------------------------------------------------------
# 封账 / 领取生命周期
# ---------------------------------------------------------------------------

def test_seal_requires_reaching_end_block():
    st = make_ledger()  # head=0, p1 end=200
    apply_operation(st, "deposit", "alice", 100)
    with pytest.raises(NotSealed):
        claim_reward(st, "p1", "alice")
    with pytest.raises(ledger.StateConflict):
        seal_period(st, "p1")
    advance(st, 199)
    with pytest.raises(ledger.StateConflict):
        seal_period(st, "p1")
    advance(st, 200)  # 到达止块即可
    p = seal_period(st, "p1")
    assert p["sealed"] is True and p["sealed_at"] == 200
    assert p["allocations"]["alice"] == p["reward"]  # 只有她有权重


def test_seal_is_one_shot_and_claim_once_per_address_period():
    st = build_sample_state()  # head=300，两期都可封
    seal_period(st, "p1")
    with pytest.raises(AlreadySealed):
        seal_period(st, "p1")

    # alice P1 应领 126751（样例实际分配）
    rec = claim_reward(st, "p1", "alice")
    assert rec["amount"] == st["periods"][0]["allocations"]["alice"] == 126_751
    with pytest.raises(AlreadyClaimed):
        claim_reward(st, "p1", "alice")
    # 其他地址仍可领
    rec_bob = claim_reward(st, "p1", "bob")
    assert rec_bob["amount"] == 539_693
    # erin P1 权重 0 -> 无可领
    with pytest.raises(NothingToClaim):
        claim_reward(st, "p1", "erin")
    # P2 是独立的一期，alice 还可以再领一次
    seal_period(st, "p2")
    rec2 = claim_reward(st, "p2", "alice")
    assert rec2["amount"] == 151_108
    assert len([c for c in st["claims"] if c["address"] == "alice"]) == 2


def test_seal_p1_does_not_block_p2_operations():
    """封账 P1（head=200）后，P2 核算期间仍可存取转让，且影响 P2 权重。"""
    st = make_ledger()
    op_at(st, 100, "deposit", "alice", 100)
    advance(st, 200)
    seal_period(st, "p1")  # P1 锁定：alice 权重 100*100=10000
    # 下一期进行中：在块 200 转让
    apply_operation(st, "transfer", "alice", 40, to="bob")  # head=200
    advance(st, 250)
    apply_operation(st, "deposit", "bob", 10)
    advance(st, 300)
    seal_period(st, "p2")
    w2 = compute_weights(st, st["periods"][1])
    # alice: 块[200,300) 余额 60 -> 6000
    # bob: 块[200,250) 余额40 -> 2000；块[250,300) 余额50 -> 2500 => 4500
    assert w2["alice"] == 6000
    assert w2["bob"] == 4500
    # P1 快照不受后续事件影响
    assert st["periods"][0]["allocations"]["alice"] == 1_000_000


def test_zero_weight_period_seals_without_distribution():
    st = make_ledger()
    advance(st, 300)
    p = seal_period(st, "p1")
    assert p["total_weight"] == 0
    assert p["total_allocated"] == 0
    assert all(v == 0 for v in p["allocations"].values())
    with pytest.raises(NothingToClaim):
        claim_reward(st, "p1", "nobody")


def test_unknown_period_404():
    st = make_ledger()
    with pytest.raises(ledger.NotFound):
        seal_period(st, "p3")


# ---------------------------------------------------------------------------
# 超大块高：不逐块展开
# ---------------------------------------------------------------------------

def test_block_height_1e12_interval_math():
    huge = 10**12
    periods = validate_period_config(0, huge, 10, huge + 100, 100)
    st = new_state(periods, head=0)
    # 块 0 分别存入 1 / 2，整个 [0, 1e12) 余额不变
    op_at(st, 0, "deposit", "alice", 1)
    op_at(st, 0, "deposit", "bob", 2)
    p1 = st["periods"][0]
    w = compute_weights(st, p1)
    assert w["alice"] == huge
    assert w["bob"] == 2 * huge
    alloc, total = allocate_rewards(10, w)
    assert alloc == {"alice": 3, "bob": 7}  # 余数 1e12 vs 2e12，bob 补
    assert total == 10
    # 封账在 1e12 块高瞬间完成
    advance(st, huge)
    p = seal_period(st, "p1")
    assert p["sealed"] and p["total_weight"] == 3 * huge


def test_sample_state_is_fully_settleable_and_consistent():
    st = build_sample_state()
    view = ledger.build_view(st)
    assert view["head"] == 300 and len(view["events"]) == 13
    for p in st["periods"]:
        sealed = seal_period(st, p["id"])
        assert sealed["total_allocated"] == p["reward"]
        for addr, amount in sealed["allocations"].items():
            if amount > 0:
                claim_reward(st, p["id"], addr)
    # 每期 4 个正额地址（erin 权重为 0），两期共 8 笔领取
    assert len(st["claims"]) == 8
    assert len({(c["period_id"], c["address"]) for c in st["claims"]}) == 8
