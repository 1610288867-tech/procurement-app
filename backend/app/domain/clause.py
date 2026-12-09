"""条款对齐的纯函数层（A′ 的第一步）：条款 ↔ 审批策略 ↔ 实际审批轨迹。

============================ 这一层解决什么 ============================
制度里写着"采购金额超过五十万元需总经理审批"，而某个品类的
`approval_policy` 可能**根本没有总经理这一级** —— 系统不会报任何错，
申请照样按更低的层级批完。这不是配错了参数，是**两套事实从来没有被比对过**：

    制度是给人读的文本（进了 RAG 只能"被引用"）；
    策略是给机器跑的 JSON（只有结构校验，没有"依据"概念）。

本模块做三件纯计算的事，全部**不碰数据库、不碰模型**：

    ① 从条款的受限条件里取出金额阈值（`amount_bound`）
    ② 判定"条款要求的角色，策略在这个金额下会不会真的出现"（`check_clause`）
    ③ 判定"实际走过的审批链"与"条款要求的角色集"差在哪（`classify_deviation`）

============================ 为什么必须是纯函数 ============================
这三件事**错了不会报错**：判定漏了，矩阵图就显示"条款已实现"，
而实际上审批链少了一级。与 `approval_engine` 里 SoD 那条判定同一个理由 ——
只有纯函数才测得动、测得快，才能在提交前把每一种边界造出来。

============================ 与 `PROBE_AMOUNTS_FEN` 的关系 ============================
`approval_engine.check_reachability` 用固定的 7 个探测金额查"策略自身是否处处可达"。
那个口径够用是因为它只关心"有没有一级永远不生效"。

这里不够：条款的阈值可能是 **5000.00 元**（500000 分），而固定探针是
0/100/1000/10000/100000/1000000/10000000 分 —— 恰好**跨过**它。
拿固定探针判"条款有没有被实现"，会把"策略里总经理这一级从 100 万起"
这种真实缺口报成"已实现"。

所以这里改成**临界点探测**：在每个阈值附近取 `T-1 / T / T+1` 三个金额。
受限条件的阈值只会出现在有限几个点，链的成员也只在这些点变化，
所以临界点探测对 `gte` / `gt` 形状是**穷尽**的（不是抽样）。

取不到阈值时（条件是 `eq` / `in` / 混合的 `all`）退回固定探针，
并把 `mode` 标成 `PROBE` —— 结论仍然有用，但**明确它比 EXACT 弱**。

============================ 一条不能踩的线：条件只能引用 `amount_fen` ============================
`check_clause` 给条件的求值上下文只有 `{"amount_fen": ...}`（因为审批链的解析
也只吃这个上下文）。于是若条款条件引用了别的字段，例如
`{"eq": ["urgency", "URGENT"]}`，`evaluate` 会按既定语义**返回 False**（缺字段一律不满足）——

    结果是"这条条款在每一个探测金额上都不适用" → **一个问题都不报** → 看起来通过。

那是最坏的一种静默：条款明明要求"紧急件必须有总经理"，系统却说"已实现"。
所以这类条件**不参与核查**，直接给 `CONDITION_NOT_AMOUNT` 说明查不了。
宁可不判，也不能判成通过。

============================ 上下文也不只一种 ============================
策略可以声明 `skip_when_framework_contract`：走框架协议的采购会**跳过采购专员那一级**。
只按"普通采购"探一次，"条款要求采购专员"就会被判成已实现 —— 又是假通过。

所以判据取**交集**：`context_variants(policy)` 给出要探的上下文，每个上下文里都必须出现。
代价是判定变严（这类品类会开始报缺级），但那**是真实缺口**。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.domain.approval_engine import (
    PROBE_AMOUNTS_FEN,
    ApprovalStep,
    resolve_approval_chain,
)
from app.domain.enums import DeviationKind, PolicyCoverageStatus
from app.domain.rules import RuleError, collect_paths, evaluate

#: 探测口径。
#: `EXACT` = 用条款自己的阈值做了临界点探测（对 `gte`/`gt` 是穷尽的）；
#: `PROBE` = 只剩固定探针（**结论弱**，但比不查好）；
#: `NONE`  = 压根没查（不可机械核查 / 策略读不出来）。
#:
#: **为什么要分成三档而不是"查了/没查"**：`EXACT` 与 `PROBE` 都可能返回"没问题"，
#: 但前者是"穷尽过临界点"，后者是"只探了 7 个点"。把它们合并成同一个"通过"，
#: 界面就会把弱结论显示成强结论。
MODE_EXACT = "EXACT"
MODE_PROBE = "PROBE"
MODE_NONE = "NONE"

#: 条款要求的某个角色，在"条款适用的金额"下**不会出现**在策略的审批链里。
PROBLEM_MISSING_ROLE = "MISSING_ROLE"
#: 条款没有声明任何审批角色 —— 它不可机械核查（**不等于**没问题）。
PROBLEM_NO_REQUIRED_ROLES = "NO_REQUIRED_ROLES"
#: 条款的条件引用了 `amount_fen` 以外的字段 —— **查不了**。
#: 见 `check_clause` 里那段"为什么不能拿金额上下文硬套"。
PROBLEM_CONDITION_NOT_AMOUNT = "CONDITION_NOT_AMOUNT"
#: 策略本身读不出来（结构坏了）。正常流程里保存策略时已被拦，这里只防御。
PROBLEM_POLICY_UNREADABLE = "POLICY_UNREADABLE"

#: 实际审批链与条款要求一致。
DEVIATION_MATCH = "MATCH"
#: **缺级**：条款要求的角色没走（真偏差，要告警）。
DEVIATION_MISSING = DeviationKind.MISSING.value
#: **多级**：走了条款没要求的角色（通常是加了内控，**只记录不告警**）。
DEVIATION_EXTRA = DeviationKind.EXTRA.value

#: 覆盖矩阵的三类结论（M15.1）。**三类必须分开**，因为"没差出问题"有两种完全不同的含义：
#: 一种是"真的落到了策略上"，另一种是"这条条款压根没法机械核查"。
#: 把后者并进前者，覆盖矩阵就会把"查不了"报成"已实现" —— 这正是 A′ 最怕的那种静默。
COVERAGE_IMPLEMENTED = PolicyCoverageStatus.IMPLEMENTED.value
COVERAGE_UNVERIFIABLE = PolicyCoverageStatus.UNVERIFIABLE.value
COVERAGE_GAP = PolicyCoverageStatus.GAP.value

#: `clause_key` 的允许形状：大写字母数字分段，用 `-` 连接（如 `EMERGENCY-PURCHASE-3.2`）。
#:
#: 为什么要有形状约束：它是"一个 ID 贯穿四环节"里的那个 ID ——
#: 要出现在回答引用、策略步骤、审批任务、偏差报告里。形状松散的话，
#: 同一条款迟早会以 `emergency_3.2` / `Emergency-3-2` / `紧急采购3.2` 三种写法并存，
#: 而**归因错误不会报错**，只会让偏差报告把三处算成三条不同的规定。
_CLAUSE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+(?:\.[0-9]+)?)*$")

#: 条款标识的长度上限。与 `categories.code` 的 64 保持一致，便于人类抄写。
MAX_CLAUSE_KEY_LENGTH = 64


@dataclass(frozen=True)
class AmountBound:
    """条件里的**金额下界**。

    `inclusive=False` 对应 `gt`（严格大于）：临界点是 `N+1` 而不是 `N`。
    """

    fen: int
    inclusive: bool

    def as_lowest_matching(self) -> int:
        """这条下界上**最小的满足金额**（单位：分）。

        `gte N` → `N`；`gt N` → `N+1`。负金额没有业务意义，夹到 0。
        """
        return max(0, self.fen if self.inclusive else self.fen + 1)


@dataclass(frozen=True)
class ClauseSpec:
    """一条条款的**领域形状**（纯数据，与数据库表一一对应但不是那张表）。

    字段的依据见 `docs/ai/先例与定位.md` 4.4 节：`requirement` / `required_roles` /
    `condition` / `evidence` / `testable` 借自 Policy→Tests 的 DSL 骨架，
    而 `condition` **刻意复用** `approval_policy.when` 那套受限表达式 ——
    两套表达式语言就是两套校验器，漂移是必然的。
    """

    #: 对外的**稳定标识**（`EMERGENCY-PURCHASE-3.2`）。四个环节用的都是它。
    clause_key: str
    #: 历史核查必须匹配的版本；0 表示没有版本证据，不得当现行版用。
    version: int = 0
    #: 条款要求哪些角色参与审批。空 = 不可机械核查。
    required_roles: tuple[str, ...] = ()
    #: 适用条件，形状与 `approval_policy.steps[].when` **完全一致**。
    condition: Mapping[str, Any] = field(default_factory=dict)
    #: 自然语言要求（给人读、给回答引用）。
    requirement: str = ""
    #: 例外（自然语言，第一版不参与判定）。
    exceptions: tuple[str, ...] = ()
    #: 需要留存的证据（如"比价单"）。
    evidence: tuple[str, ...] = ()
    #: 人确认过才生效。**未确认的条款不参与任何核查**（见先例与定位 3.①：
    #: 机器抽的条款字段级质量只有 0.24–0.39，不能当真相）。
    confirmed: bool = False


@dataclass(frozen=True)
class ClauseProblem:
    """一条"条款 vs 策略"的问题。`kind` 是给程序判分支用的，`detail` 是给人看的。"""

    kind: str
    detail: str


@dataclass(frozen=True)
class ClauseCheck:
    """一条条款对一个品类策略的核查结论。"""

    clause_key: str
    mode: str
    #: 实际探测过的金额（分）。**必须报出来**：结论的可信度就是由它决定的 ——
    #: 只探了 3 个点却断言"处处已实现"，与探过全部临界点是两回事。
    probed_fen: tuple[int, ...]
    problems: tuple[ClauseProblem, ...] = ()

    @property
    def ok(self) -> bool:
        """没有问题是"没查出问题"，**不是**"条款已在生产中被遵守"。"""
        return not self.problems


@dataclass(frozen=True)
class Deviation:
    """实际审批链与条款要求的差集。"""

    kind: str
    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoverageGap:
    """**一条策略**没落实某条款的地方（覆盖矩阵里"缺口"的最小单位）。

    为什么按策略（品类）拆而不是只给一句"有缺口"：用户看到缺口后第一句要问的
    就是"哪个品类的策略漏了"，答案必须已经在数据里，不能靠再点一次。
    """

    #: 品类编码（`categories.code`）。空串 = 库里还没有任何策略可比对。
    policy_code: str
    detail: str


@dataclass(frozen=True)
class CoverageItem:
    """一条条款在全部现行策略上的覆盖结论（对应接口里的一行）。"""

    clause_key: str
    mode: str
    status: str
    #: `UNVERIFIABLE` 时必须给出**为什么查不了**（`PROBLEM_*` 的 detail 原文）。
    reason: str | None = None
    #: 实际探测过的金额（分）。结论强弱由它决定，必须原样报出来。
    probed_fen: tuple[int, ...] = ()
    #: `GAP` 时逐策略列出缺口。
    gaps: tuple[CoverageGap, ...] = ()

    @property
    def ok(self) -> bool:
        """只有 `IMPLEMENTED` 才算"落到了策略上"；`UNVERIFIABLE` **不算**。"""
        return self.status == COVERAGE_IMPLEMENTED


# ------------------------------------------------------------------ ① 阈值取出


def amount_bound(condition: Any) -> AmountBound | None:
    """从受限条件里取出金额下界；取不到返回 `None`。

    只认这三种形状（其余一律 `None`，由调用方退到 `PROBE`）：

        {"gte": ["amount_fen", N]}            → N 闭区间
        {"gt":  ["amount_fen", N]}            → N+1 起
        {"all": [<上面两种之一>, ...]}         → 取其中最大的下界
                                                （`all` 要求全部成立，所以最紧的那条说了算）

    刻意**不**处理 `any`：它的适用区间是并集，不是一个下界，
    硬套成"最低金额"会把"≥100 万 或 紧急件"错算成"≥100 万"。

    ⚠️ 返回非 None **只说明"金额这一维有下界"**，不说明整个条件可判定：
    `{"all": [{"gte": ["amount_fen", 100]}, {"eq": ["urgency", "URGENT"]}]}`
    也会返回 100 分的下界，而它真正的适用面还受 `urgency` 约束。
    要判"整条条件能不能核查"，用 `check_clause` —— 它会先要求条件**只**引用 `amount_fen`。
    """
    if not isinstance(condition, Mapping) or len(condition) != 1:
        return None
    operator, operand = next(iter(condition.items()))

    if operator == "all":
        if not isinstance(operand, (list, tuple)) or not operand:
            return None
        bounds = [amount_bound(item) for item in operand]
        present = [item for item in bounds if item is not None]
        if not present:
            return None
        # 取"最小满足金额"最大的那一条：它同时满足所有下界
        return max(present, key=lambda item: item.as_lowest_matching())

    if operator not in {"gte", "gt"}:
        return None
    if not isinstance(operand, (list, tuple)) or len(operand) < 2:
        return None
    path, value = operand[0], operand[1]
    if path != "amount_fen":
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return AmountBound(fen=value, inclusive=(operator == "gte"))


def probe_amounts(*bounds: AmountBound) -> tuple[int, ...]:
    """临界点探测金额：每个下界取 `T-1 / T / T+1`，去重排序。

    为什么是这三个点而不是固定探针：受限条件里链的成员**只在阈值处变化**，
    所以 `T-1`（刚好不满足）、`T`（刚好满足）、`T+1`（满足之后）覆盖了
    "跨过这个阈值"的全部情形。对 `gte`/`gt` 这是**穷尽**，不是抽样。
    """
    points: set[int] = set()
    for bound in bounds:
        base = bound.fen
        points.add(max(0, base - 1))
        points.add(max(0, base))
        points.add(max(0, base + 1))
    return tuple(sorted(points))


# ------------------------------------------------------------------ ② 条款 vs 策略


def context_variants(
    policy: Mapping[str, Any],
) -> tuple[tuple[str, dict[str, Any]], ...]:
    """核查要探的**上下文**，以及给提示用的标签。`(标签, 额外上下文)`。

    ============================ 为什么不止一种上下文 ============================
    `resolve_approval_chain` 在 `skip_when_framework_contract` 为真、
    且上下文里有 `framework_contract=True` 时**去掉采购专员那一级**
    （框架协议已经有定好的供应商与价格，再让采购审一次是重复劳动）。

    只探"普通采购"的话，"条款要求采购专员必须审批"会在一个声明了该开关的品类上
    被判成**已实现** —— 而走框架协议的采购实际上会跳过它。那是**假通过**，
    方向偏宽松，最不容易被发现。

    所以判据取**交集**：两种情形下都必须出现。代价是判定变严 ——
    这类品类的这类条款会开始报缺级。**那是真实存在的缺口，不是误报**：
    条款说"必须采购专员审"，而有一类采购真的不经过他。

    为什么**不**探加急上下文：`urgency_extra_step` 只在加急时**追加**一级，
    正常采购永远是"链更短"的那一侧。角色在更短的那侧都必须在 ——
    所以在普通上下文里要求它出现，已经是更严的方向。探加急只会放宽判定。

    只在策略**真的声明了**那个开关时才探第二种：没声明时两种上下文的链一模一样，
    多探一次只会让提示里冒出"（框架协议）"这种让人怀疑自己看错的噪声。
    """
    if not policy.get("skip_when_framework_contract"):
        return (("", {}),)
    return (("", {}), ("（框架协议）", {"framework_contract": True}))


def check_clause(policy: Mapping[str, Any], clause: ClauseSpec) -> ClauseCheck:
    """判定"这条条款要求的角色，这个品类的策略会不会真的让它们审批"。

    ============================ 判据只认"算出来的链" ============================
    不看策略 JSON 里有没有写 `role: GM`，而是**真的调 `resolve_approval_chain`**
    算出"这个金额下会走哪几级"。两者会分开：一个 `order=30` 的总经理级如果
    `when` 是 `{"gte": ["amount_fen", 10000000]}`，它在 5000 元时**不在链里**，
    而 JSON 里明明写着总经理 —— 那正是这条检查要抓的东西。

    复用 `resolve_approval_chain` 而不是自己遍历 `steps`：审批链还含
    加急追加级、框架协议跳过采购、同角色去重三件事，任何一处重写都会与真实行为漂移。
    """
    problems: list[ClauseProblem] = []
    if not clause.required_roles:
        problems.append(
            ClauseProblem(
                kind=PROBLEM_NO_REQUIRED_ROLES,
                detail=(
                    f"条款 {clause.clause_key} 没有声明任何审批角色 —— "
                    "它无法被机械核查（这**不等于**它没问题）"
                ),
            )
        )
        return ClauseCheck(
            clause_key=clause.clause_key,
            mode=MODE_NONE,
            probed_fen=(),
            problems=tuple(problems),
        )

    # ---- 条件只能引用 amount_fen，否则查不了（见模块说明最后一段）----
    try:
        paths = collect_paths(clause.condition)
    except RuleError as exc:
        problems.append(
            ClauseProblem(
                kind=PROBLEM_POLICY_UNREADABLE,
                detail=f"条款 {clause.clause_key} 的条件结构不合法：{exc}",
            )
        )
        return ClauseCheck(
            clause_key=clause.clause_key,
            mode=MODE_NONE,
            probed_fen=(),
            problems=tuple(problems),
        )
    foreign = sorted({path for path in paths if path != "amount_fen"})
    if foreign:
        problems.append(
            ClauseProblem(
                kind=PROBLEM_CONDITION_NOT_AMOUNT,
                detail=(
                    f"条款 {clause.clause_key} 的条件引用了 {foreign}，"
                    "而审批链只能用金额上下文解析 —— 这条条款的适用面**查不了**。"
                    "（若拿金额硬套，条件会恒为不满足，看起来像'已实现'。）"
                ),
            )
        )
        return ClauseCheck(
            clause_key=clause.clause_key,
            mode=MODE_NONE,
            probed_fen=(),
            problems=tuple(problems),
        )

    bound = amount_bound(clause.condition)
    if bound is not None:
        mode = MODE_EXACT
        amounts = probe_amounts(bound)
    else:
        mode = MODE_PROBE
        amounts = tuple(PROBE_AMOUNTS_FEN)

    missing: dict[str, list[str]] = {}
    chains: dict[str, str] = {}
    variants = context_variants(policy)
    for amount in amounts:
        # 只在**条款适用的金额**上判：条款说的是 ≥100 万，就不能拿 5000 元去要求它
        try:
            applies = evaluate(clause.condition, {"amount_fen": amount})
        except RuleError as exc:
            problems.append(
                ClauseProblem(
                    kind=PROBLEM_POLICY_UNREADABLE,
                    detail=f"条款 {clause.clause_key} 的条件无法求值：{exc}",
                )
            )
            return ClauseCheck(
                clause_key=clause.clause_key,
                mode=mode,
                probed_fen=amounts,
                problems=tuple(problems),
            )
        if not applies:
            continue
        #: 同一金额下**已经判过缺**的角色。框架协议那只是同一件事的另一种情形，
        #: 同一个缺口报两遍会让提示变成噪音 —— 而人被噪音教过之后就不再看了。
        flagged_here: set[str] = set()
        for label, extra in variants:
            try:
                chain = resolve_approval_chain(policy, {"amount_fen": amount, **extra})
            except RuleError as exc:
                problems.append(
                    ClauseProblem(
                        kind=PROBLEM_POLICY_UNREADABLE,
                        detail=f"金额 {_yuan(amount)}{label}下策略读不出来：{exc}",
                    )
                )
                continue
            roles = {step.role for step in chain}
            rendered = " → ".join(step.role for step in chain) or "空"
            for role in clause.required_roles:
                if role in roles or role in flagged_here:
                    continue
                flagged_here.add(role)
                missing.setdefault(role, []).append(f"{_yuan(amount)}{label}")
                chains.setdefault(role, rendered)

    for role, where in missing.items():
        listed = "、".join(where[:3])
        more = f" 等 {len(where)} 处" if len(where) > 3 else ""
        problems.append(
            ClauseProblem(
                kind=PROBLEM_MISSING_ROLE,
                detail=(
                    f"条款 {clause.clause_key} 要求 {role} 参与审批，"
                    f"但在 {listed}{more} 下策略算出的链是 "
                    f"[{chains.get(role, '空')}]，没有 {role}"
                ),
            )
        )

    return ClauseCheck(
        clause_key=clause.clause_key,
        mode=mode,
        probed_fen=amounts,
        problems=tuple(problems),
    )


# ------------------------------------------------------------------ ③ 偏差分类


def classify_deviation(
    required_roles: Sequence[str], actual_roles: Sequence[str]
) -> Deviation:
    """把"条款要求"与"实际走过的角色"的差集分成 缺级 / 多级 / 一致。

    ============================ 为什么两者要分开 ============================
    缺级是**内控失效**（该审的人没审），必须告警。
    多级通常是**加了内控**（例如老板要求超 5 万都给他看一眼），那是对的，
    告警只会让人把告警关掉。所以两者共用一个字段、但 `kind` 不同，
    调用方按 `kind` 决定要不要喊。

    **缺级优先**：既有缺级又有多级时判 `MISSING` —— 缺的那一级是风险，
    多的那一级只是冗余，把两者混成一个"不一致"会掩盖风险。

    只比**角色集合**、不比顺序：第一版不判"本级顺序对不对"，
    那需要真实单据的时序，属于下一步（偏差报告）。
    """
    required = {role for role in required_roles if role}
    actual = {role for role in actual_roles if role}
    missing = tuple(sorted(required - actual))
    extra = tuple(sorted(actual - required))
    if missing:
        return Deviation(kind=DEVIATION_MISSING, missing=missing, extra=extra)
    if extra:
        return Deviation(kind=DEVIATION_EXTRA, extra=extra)
    return Deviation(kind=DEVIATION_MATCH)


# ------------------------------------------------------------------ ④ 覆盖矩阵


def classify_coverage(
    clause: ClauseSpec,
    policies: Sequence[tuple[str, Mapping[str, Any]]],
) -> CoverageItem:
    """把"一条条款 × 全部现行策略"归到三类之一：已实现 / 不可核查 / 缺口。

    `policies` 是 `(品类编码, 策略原件)` 的序列。**空序列不算已实现**：
    库里连一条策略都没有时，"没查出缺口"只是因为没得比 —— 那是最容易被读成
    "制度都落到位了"的时刻，所以单列成 `UNVERIFIABLE` 并写明原因。

    判定复用 `check_clause`（同一条款在同一策略上的语义不另起一套），这里只做
    **多策略汇总**：任一策略有缺级 → `GAP`；`mode == NONE` → `UNVERIFIABLE`
    （不可核查与策略无关，只看条款本身，所以遇到第一个就够）。
    """
    if not policies:
        return CoverageItem(
            clause_key=clause.clause_key,
            mode=MODE_NONE,
            status=COVERAGE_UNVERIFIABLE,
            reason="库里还没有任何品类的审批策略可比对 —— 这不等于制度已经落到位",
        )

    gaps: list[CoverageGap] = []
    probed: set[int] = set()
    for code, policy in policies:
        check = check_clause(policy, clause)
        probed.update(check.probed_fen)
        if check.mode == MODE_NONE:
            # 不可机械核查只取决于条款自身（无 required_roles / 条件引用非金额字段），
            # 与拿哪条策略去比无关，遇到第一个就可以定论。
            return CoverageItem(
                clause_key=clause.clause_key,
                mode=check.mode,
                status=COVERAGE_UNVERIFIABLE,
                reason=(
                    "；".join(problem.detail for problem in check.problems)
                    or "这条条款没有可机械核查的要求"
                ),
                probed_fen=tuple(sorted(probed)),
            )
        if not check.ok:
            gaps.append(
                CoverageGap(
                    policy_code=code,
                    detail="；".join(problem.detail for problem in check.problems),
                )
            )

    return CoverageItem(
        clause_key=clause.clause_key,
        mode=check.mode,
        status=COVERAGE_GAP if gaps else COVERAGE_IMPLEMENTED,
        probed_fen=tuple(sorted(probed)),
        gaps=tuple(gaps),
    )


# ------------------------------------------------------------------ 小工具


def clause_key_is_valid(key: Any) -> bool:
    """`clause_key` 的形状是否合法（见 `_CLAUSE_KEY_RE` 的说明）。

    保存条款时**必须**校验：它是四个环节共用的标识，形状一松，
    同一条规定就会以几种写法并存，而偏差报告会把它们算成不同的规定。
    """
    if not isinstance(key, str) or not key:
        return False
    if len(key) > MAX_CLAUSE_KEY_LENGTH:
        return False
    return bool(_CLAUSE_KEY_RE.match(key))


def roles_of(chain: Sequence[ApprovalStep]) -> tuple[str, ...]:
    """审批链 → 角色序列（保持顺序）。"""
    return tuple(step.role for step in chain)


def _yuan(fen: int) -> str:
    """分 → 元的展示串（写进给人看的提示里）。

    与 `application/tools.py` 的 `_yuan` 同一个理由：整数分直接给人看，
    很容易被读成"12 万元"（错 10 倍）。领域层不 import 应用层，所以各留一份 ——
    两边都是"只做一种格式化"，不构成规则重复。
    """
    sign = "-" if fen < 0 else ""
    cents = abs(fen)
    return f"{sign}{cents // 100}.{cents % 100:02d} 元"


__all__ = [
    "COVERAGE_GAP",
    "COVERAGE_IMPLEMENTED",
    "COVERAGE_UNVERIFIABLE",
    "DEVIATION_EXTRA",
    "DEVIATION_MATCH",
    "DEVIATION_MISSING",
    "MAX_CLAUSE_KEY_LENGTH",
    "MODE_EXACT",
    "MODE_NONE",
    "MODE_PROBE",
    "PROBLEM_CONDITION_NOT_AMOUNT",
    "PROBLEM_MISSING_ROLE",
    "PROBLEM_NO_REQUIRED_ROLES",
    "PROBLEM_POLICY_UNREADABLE",
    "AmountBound",
    "ClauseCheck",
    "ClauseProblem",
    "ClauseSpec",
    "CoverageGap",
    "CoverageItem",
    "Deviation",
    "amount_bound",
    "check_clause",
    "clause_key_is_valid",
    "classify_coverage",
    "classify_deviation",
    "context_variants",
    "probe_amounts",
    "roles_of",
]
