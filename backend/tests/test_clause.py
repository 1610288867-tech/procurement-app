"""条款对齐纯函数的测试（A′ 第一步）：条款 ↔ 策略 ↔ 实际审批。

============================ 为什么这批必须有 ============================
`domain/clause.py` 判的是"条款要求的那一级，策略在这个金额下会不会真的出现"。
它判错**不会报错**：矩阵图会显示"条款已实现"，而审批链其实少了一级 ——
那是内控静默失效，比配错参数危险得多。

而且它有个很具体的陷阱需要钉住：**固定探针金额会跨过条款阈值**。
条款阈值取 5000.00 元（500000 分）时，`PROBE_AMOUNTS_FEN` 里没有这个点，
拿它去判会把"策略里总经理从 10 万起"报成"已实现"。所以下面有一组
专测边界的断言，用的是 `T-1 / T / T+1`。

全部是纯函数：不碰数据库、不碰模型，毫秒级。
"""

from __future__ import annotations

import pytest

from app.domain.approval_engine import PROBE_AMOUNTS_FEN
from app.domain.clause import (
    COVERAGE_GAP,
    COVERAGE_IMPLEMENTED,
    COVERAGE_UNVERIFIABLE,
    DEVIATION_EXTRA,
    DEVIATION_MATCH,
    DEVIATION_MISSING,
    MODE_EXACT,
    MODE_NONE,
    MODE_PROBE,
    PROBLEM_CONDITION_NOT_AMOUNT,
    PROBLEM_MISSING_ROLE,
    PROBLEM_NO_REQUIRED_ROLES,
    AmountBound,
    ClauseSpec,
    amount_bound,
    check_clause,
    classify_coverage,
    classify_deviation,
    clause_key_is_valid,
    probe_amounts,
)

pytestmark = pytest.mark.unit

#: 一个"四档金额"的典型策略（与 `docs/金额-审批链对照表.md` 同形）：
#:   0 元起 部门主管 → 1000 元起 部门负责人 → 1 万元起 采购专员 → 10 万元起 总经理
AMOUNT_POLICY = {
    "steps": [
        {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        {"order": 20, "role": "DEPT_HEAD", "mode": "SINGLE", "when": {"gte": ["amount_fen", 100_000]}},
        {"order": 30, "role": "PROCUREMENT", "mode": "SINGLE", "when": {"gte": ["amount_fen", 1_000_000]}},
        {"order": 40, "role": "GM", "mode": "SINGLE", "when": {"gte": ["amount_fen", 10_000_000]}},
    ],
    "skip_when_framework_contract": False,
}


def clause(*, threshold: int = 0, roles: tuple[str, ...] = ("GM",), key: str = "C-1") -> ClauseSpec:
    return ClauseSpec(
        clause_key=key,
        required_roles=roles,
        condition={"gte": ["amount_fen", threshold]},
        confirmed=True,
    )


# ------------------------------------------------------------------ ① 阈值取出


def test_amount_bound_reads_gte_and_gt() -> None:
    """`gte` 是闭区间（N 就满足），`gt` 要 N+1 才满足 —— 差这 1 分就是差一级审批。"""
    gte = amount_bound({"gte": ["amount_fen", 500_000]})
    assert gte == AmountBound(fen=500_000, inclusive=True)
    assert gte is not None and gte.as_lowest_matching() == 500_000

    gt = amount_bound({"gt": ["amount_fen", 500_000]})
    assert gt is not None and gt.as_lowest_matching() == 500_001


def test_amount_bound_takes_the_tightest_lower_bound_in_all() -> None:
    """`all` 要求全部成立，所以**最紧**的那条下界说了算。"""
    bound = amount_bound(
        {"all": [{"gte": ["amount_fen", 100_000]}, {"gte": ["amount_fen", 500_000]}]}
    )
    assert bound is not None and bound.as_lowest_matching() == 500_000


def test_amount_bound_refuses_shapes_it_cannot_analyse() -> None:
    """取不到阈值时返回 None（调用方退到固定探针），**不猜**。

    `any` 尤其不能猜：它的适用区间是并集，"≥100 万 **或** 紧急件"不是
    "≥100 万"，硬套成一个下界会漏掉紧急件那一条。
    """
    assert amount_bound({"any": [{"gte": ["amount_fen", 1]}, {"eq": ["urgency", "URGENT"]}]}) is None
    assert amount_bound({"eq": ["urgency", "URGENT"]}) is None
    assert amount_bound({"gte": ["amount", 100]}) is None  # 路径写错（漏 _fen）
    assert amount_bound({"gte": ["amount_fen", True]}) is None  # bool 不是金额
    assert amount_bound({}) is None
    assert amount_bound(None) is None


def test_probe_amounts_cover_both_sides_of_a_threshold() -> None:
    """临界点三个：刚好不满足 / 刚好满足 / 满足之后。"""
    assert probe_amounts(AmountBound(fen=500_000, inclusive=True)) == (
        499_999,
        500_000,
        500_001,
    )
    # 0 元阈值不能探成负数
    assert probe_amounts(AmountBound(fen=0, inclusive=True)) == (0, 1)


# ------------------------------------------------------------------ ② 条款 vs 策略


def test_clause_is_satisfied_when_the_role_really_appears() -> None:
    """条款要求 ≥10 万需总经理，而策略的总经理级正好从 10 万起 → 通过。"""
    result = check_clause(AMOUNT_POLICY, clause(threshold=10_000_000))
    assert result.ok, result.problems
    assert result.mode == MODE_EXACT
    assert result.probed_fen == (9_999_999, 10_000_000, 10_000_001)


def test_missing_role_is_caught_even_though_the_role_is_written_in_the_policy() -> None:
    """**本条是这批测试的重点。**

    条款说"≥5000 元需总经理"，而策略里**确实写了** `role: GM` ——
    只是它的门槛是 10 万元。光看 JSON 会得出"配了"，只有真的算一遍审批链
    才知道 5000 元时那一级不在链里。

    顺带钉住"固定探针会漏"这件事：`PROBE_AMOUNTS_FEN` 里没有 500000 分这个点，
    所以必须用条款自己的阈值做临界点探测。
    """
    result = check_clause(AMOUNT_POLICY, clause(threshold=500_000, key="GM-5K"))
    assert not result.ok
    kinds = [problem.kind for problem in result.problems]
    assert kinds == [PROBLEM_MISSING_ROLE]
    detail = result.problems[0].detail
    assert "GM" in detail
    assert "5000.00 元" in detail  # 说清是哪个金额下缺的
    assert "DEPT_MANAGER" in detail  # 也说清实际算出来的是什么链
    assert 500_000 in result.probed_fen


def test_clause_below_the_policy_threshold_is_not_a_false_alarm() -> None:
    """条款门槛**低于**策略门槛时才是缺口；门槛高于策略门槛是"更严"，不该报。

    这里条款说"≥20 万需总经理"，策略从 10 万起就有总经理 → 20 万时当然也在。
    """
    result = check_clause(AMOUNT_POLICY, clause(threshold=20_000_000, key="GM-200K"))
    assert result.ok, result.problems


def test_role_required_at_zero_appears_at_every_amount() -> None:
    """0 元门槛的条款在临界点上会被探到（`T-1` 被夹到 0）。"""
    result = check_clause(AMOUNT_POLICY, clause(threshold=0, roles=("DEPT_MANAGER",)))
    assert result.ok, result.problems
    assert result.probed_fen == (0, 1)


def test_condition_referencing_another_field_is_refused_not_passed() -> None:
    """条件引用了 `amount_fen` 以外的字段 → **明确查不了**，不能算通过。

    ============================ 这条是本批第二重要的断言 ============================
    求值上下文只有 `{"amount_fen": ...}`，而 `evaluate` 的语义是"缺字段一律不满足"。
    于是 `{"eq": ["urgency", "URGENT"]}` 在**每一个**探测金额上都不适用 →
    一个"缺级"都不会报 → 看起来通过。

    那是最坏的静默：条款说"紧急件必须有总经理"，系统却显示"已实现"。
    所以这里必须 `CONDITION_NOT_AMOUNT` + `MODE_NONE`（没查），而不是 `ok=True`。
    """
    urgent_clause = ClauseSpec(
        clause_key="URGENT-1",
        required_roles=("GM",),
        condition={"eq": ["urgency", "URGENT"]},
        confirmed=True,
    )
    result = check_clause(AMOUNT_POLICY, urgent_clause)
    assert not result.ok
    assert result.mode == MODE_NONE
    assert result.probed_fen == ()
    assert result.problems[0].kind == PROBLEM_CONDITION_NOT_AMOUNT
    assert "urgency" in result.problems[0].detail


def test_amount_only_condition_without_a_bound_falls_back_to_probe() -> None:
    """条件只引用金额、但形状取不出下界（这里是 `in`）→ 退到固定探针，`mode=PROBE`。"""
    odd_clause = ClauseSpec(
        clause_key="ODD-1",
        required_roles=("GM",),
        condition={"in": ["amount_fen", [100, 200]]},
        confirmed=True,
    )
    result = check_clause(AMOUNT_POLICY, odd_clause)
    assert result.mode == MODE_PROBE
    assert result.probed_fen == tuple(PROBE_AMOUNTS_FEN)
    # 100 分在条件内，而那时的链里没有总经理 → 确实缺
    assert not result.ok
    assert result.problems[0].kind == PROBLEM_MISSING_ROLE


def test_clause_without_required_roles_is_not_checkable_not_ok() -> None:
    """没有角色要求的条款**不可机械核查**，不能被算成"已实现"。

    这是 `docs/ai/先例与定位.md` 第三节②的直接落点：约四成条款不可机械检验，
    把它们算成"已实现"会让矩阵图自我欺骗。
    """
    result = check_clause(AMOUNT_POLICY, clause(roles=()))
    assert not result.ok
    assert result.mode == MODE_NONE
    assert result.problems[0].kind == PROBLEM_NO_REQUIRED_ROLES
    assert "不等于" in result.problems[0].detail
    assert result.probed_fen == ()


def test_clause_check_uses_the_real_chain_not_the_json() -> None:
    """策略里加一级"加急追加级"后，条款要求的角色会因为**真链**出现而通过。

    只遍历 `steps` 的实现会漏掉 `urgency_extra_step`（它不在 `steps` 里），
    从而报一个假缺口 —— 这条断言把"必须复用 `resolve_approval_chain`"钉住。
    """
    policy = {
        "steps": [
            {"order": 10, "role": "DEPT_MANAGER", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
        ],
        "urgency_extra_step": {
            "order": 5,
            "role": "DEPT_HEAD",
            "mode": "SINGLE",
            "when": {"gte": ["amount_fen", 0]},
        },
        "skip_when_framework_contract": False,
    }
    result = check_clause(policy, clause(threshold=0, roles=("DEPT_HEAD",)))
    assert result.ok, result.problems


def test_framework_contract_skipping_a_required_level_is_now_caught() -> None:
    """声明了 `skip_when_framework_contract` 时，条款要求的采购专员会被判**缺级**。

    ============================ 这条曾经是个假通过 ============================
    修之前 `check_clause` 只传金额上下文，算出的链**总是含采购专员**，
    于是"条款要求采购专员必须审批"被判成已实现 —— 而走框架协议的采购会跳过它。

    现在两种上下文都探、取**交集**：普通采购有、框架协议没有 → 判缺级。
    这是**变严**，也是它该有的方向：条款说"必须采购专员审"，而有一类采购真的不经过他。

    提示里必须带"（框架协议）"：否则管理员照着提示去普通采购里找，
    会看到采购专员明明在链里 —— 那种提示等于没给线索。
    """
    policy = {**AMOUNT_POLICY, "skip_when_framework_contract": True}
    result = check_clause(policy, clause(threshold=20_000_000, roles=("PROCUREMENT",)))
    assert not result.ok
    assert result.problems[0].kind == PROBLEM_MISSING_ROLE
    assert "框架协议" in result.problems[0].detail
    # 对照：不依赖被跳过那一级的条款仍然通过（否则就是把整类品类判死）
    assert check_clause(policy, clause(threshold=20_000_000, roles=("GM",))).ok


def test_policy_without_the_framework_flag_only_probes_one_context() -> None:
    """没有那个开关时只探一种上下文 —— 否则提示里会冒出让人困惑的"（框架协议）"。"""
    passing = check_clause(AMOUNT_POLICY, clause(threshold=20_000_000, roles=("PROCUREMENT",)))
    assert passing.ok, passing.problems  # AMOUNT_POLICY 的 skip_when_framework_contract 是 False

    failing = check_clause(AMOUNT_POLICY, clause(threshold=500_000, key="GM-5K"))
    assert "框架协议" not in failing.problems[0].detail


# ------------------------------------------------------------------ ③ 偏差分类


def test_deviation_missing_is_a_failure() -> None:
    result = classify_deviation(("GM", "FINANCE"), ("GM",))
    assert result.kind == DEVIATION_MISSING
    assert result.missing == ("FINANCE",)
    assert result.extra == ()


def test_deviation_extra_is_only_recorded() -> None:
    """多走一级通常是加了内控（可能是对的）→ 单独一类，不混进"缺级"。"""
    result = classify_deviation(("GM",), ("GM", "DEPT_HEAD"))
    assert result.kind == DEVIATION_EXTRA
    assert result.extra == ("DEPT_HEAD",)
    assert result.missing == ()


def test_deviation_missing_wins_when_both_happen() -> None:
    """既有缺级又有多级时判缺级 —— 缺的那一级是风险，多的那级只是冗余。"""
    result = classify_deviation(("GM", "FINANCE"), ("GM", "DEPT_HEAD"))
    assert result.kind == DEVIATION_MISSING
    assert result.missing == ("FINANCE",)
    assert result.extra == ("DEPT_HEAD",)


def test_deviation_matches_ignoring_order_and_duplicates() -> None:
    """只比角色集合：顺序与重复不参与判定（第一版不判本级顺序）。"""
    assert classify_deviation(("GM", "FINANCE"), ("FINANCE", "GM")).kind == DEVIATION_MATCH
    assert classify_deviation(("GM",), ("GM", "GM")).kind == DEVIATION_MATCH
    assert classify_deviation((), ()).kind == DEVIATION_MATCH


# ------------------------------------------------------------------ ④ 标识形状


def test_clause_key_accepts_the_intended_shape() -> None:
    assert clause_key_is_valid("EMERGENCY-PURCHASE-3.2")
    assert clause_key_is_valid("APPROVAL-1")
    assert clause_key_is_valid("A")


def test_clause_key_rejects_shapes_that_would_split_one_clause_into_many() -> None:
    """形状一松，同一条规定会以几种写法并存，而偏差报告会算成不同的规定。"""
    assert not clause_key_is_valid("emergency-purchase-3.2")  # 小写
    assert not clause_key_is_valid("EMERGENCY_PURCHASE")  # 下划线
    assert not clause_key_is_valid("紧急采购-3.2")  # 中文
    assert not clause_key_is_valid("-LEADING")
    assert not clause_key_is_valid("")
    assert not clause_key_is_valid(None)
    assert not clause_key_is_valid("A" * 65)  # 超长


# ------------------------------------------------------------------ ⑤ 覆盖分类

#: 只在 0 元就有 GM 的策略 —— 用来制造"某品类满足、某品类不满足"
GM_ONLY_POLICY = {
    "steps": [
        {"order": 10, "role": "GM", "mode": "SINGLE", "when": {"gte": ["amount_fen", 0]}},
    ],
    "skip_when_framework_contract": False,
}


def test_coverage_without_any_policy_is_unverifiable_not_ok() -> None:
    """库里一条策略都没有时"没查出缺口"只说明没得比 —— 它是最容易被读成"都落到位了"的时刻。"""
    item = classify_coverage(clause(roles=("DEPT_MANAGER",)), [])
    assert item.status == COVERAGE_UNVERIFIABLE
    assert item.reason and "还没有任何品类" in item.reason
    assert not item.ok


def test_coverage_for_a_clause_without_roles_is_unverifiable() -> None:
    item = classify_coverage(clause(roles=()), [("CAT-A", AMOUNT_POLICY)])
    assert item.status == COVERAGE_UNVERIFIABLE
    # 原因来自 `PROBLEM_NO_REQUIRED_ROLES` 的 detail（中文句子，不锚字符串常量）
    assert item.reason, "不可机械核查必须给出原因"
    assert not item.ok


def test_coverage_implemented_when_every_probed_amount_has_the_role() -> None:
    """DEPT_MANAGER 在 0 元起就出现 → 每个探测金额上都成立。"""
    item = classify_coverage(
        clause(threshold=0, roles=("DEPT_MANAGER",)), [("CAT-A", AMOUNT_POLICY)]
    )
    assert item.status == COVERAGE_IMPLEMENTED
    assert item.ok
    assert not item.gaps
    assert item.probed_fen, "结论强弱取决于探过哪些金额，不能不报"


def test_coverage_gap_names_the_policy_and_the_missing_role() -> None:
    """缺口必须指到具体品类与缺失的角色 —— 用户下一句要问的就是"哪个品类漏了"。"""
    item = classify_coverage(clause(threshold=0, roles=("GM",)), [("CAT-A", AMOUNT_POLICY)])
    assert item.status == COVERAGE_GAP
    assert [gap.policy_code for gap in item.gaps] == ["CAT-A"]
    assert "GM" in item.gaps[0].detail
    assert not item.ok


def test_one_non_compliant_policy_makes_the_whole_clause_a_gap() -> None:
    """只要有一个品类的策略走短链，这条规定就没有"落到策略上"（少一个品类就是少一道审批）。"""
    item = classify_coverage(
        clause(threshold=0, roles=("GM",)),
        [("CAT-A", AMOUNT_POLICY), ("CAT-B", GM_ONLY_POLICY)],
    )
    assert item.status == COVERAGE_GAP
    assert [gap.policy_code for gap in item.gaps] == ["CAT-A"]


def test_unverifiable_wins_over_gap() -> None:
    """"查不了"与"查出来缺"是两件事：前者不能计入缺口，否则缺口数会虚高。"""
    item = classify_coverage(clause(roles=()), [("CAT-A", AMOUNT_POLICY)])
    assert item.status == COVERAGE_UNVERIFIABLE
