"""审批链解析（M6）—— 整个系统的核心。

这一层是纯 Python，**不 import 任何框架**，也不碰数据库：
输入是"品类的审批策略 + 这条申请的上下文"，输出是"要走哪几级、每级谁审"。

============================ 为什么它是纯函数 ============================
"按金额动态生成审批链"是本项目最值钱的那件事，而它**天然是纯逻辑**：
没有并发、没有 IO、没有时间。做成纯函数之后：

  - 单测是毫秒级的，改一行立刻知道对错；
  - 那张《金额→审批链》对照表可以直接当参数化测试的输入（500/5000/50000/200000 → 1/2/4/5）；
  - 将来换框架、换数据库，这个文件一行不用改。

============================ 输出里为什么带 source ============================
`POLICY` 是策略里本来就有的那一级；`URGENCY` 是"加急件临时追加"的那一级。
两者的**依据不同**，事后解释"这单为什么多了一级"时要能区分：
是规则本来就这么配的，还是因为标了加急。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.rules import ALLOWED_CONTEXT_KEYS, RuleError, collect_paths, evaluate

#: 探测金额（单位：分）：0 / 1 元 / 10 元 / 100 元 / 1000 元 / 10000 元 / 100000 元。
#: 用它反推"每个步骤是否至少被触发过一次、有没有金额算出空链"。
PROBE_AMOUNTS_FEN: tuple[int, ...] = (0, 100, 1_000, 10_000, 100_000, 1_000_000, 10_000_000)

#: 加急追加级的默认 order。策略里没写 order 时用它 ——
#: 取 5 是"排在最前面"，因为加急件的第一级本来就该是加急审批人（如部门负责人）。
DEFAULT_URGENCY_ORDER = 5

#: 会签任务人数上限；超出后按 `full_name, id` 稳定排序裁剪，选择事实随审批流落库。
MAX_ALL_SIGNERS_PER_STEP = 5


@dataclass(frozen=True)
class ApprovalStep:
    """审批链上的一级。"""

    order: int
    role: str
    mode: str  # SINGLE（或签） / ALL（会签）
    source: str  # POLICY / URGENCY
    #: 这一级在落实**哪一条制度条款**（M15.3）。策略步骤里可选写 `clause_key`，
    #: 写了的会被原样带进 `approval_tasks.clause_key`，成为"实际审批 ↔ 条款"对账的锚点。
    #: 没写就是 `None`：历史单据、未绑定条款的步骤都属于这种，
    #: 偏差报告只判定**有锚点**的那部分（没锚点就无从判定，不能当成"没问题"）。
    clause_key: str | None = None
    #: 提交时命中的条款版本；阶段 1 起新锚点必须是二元 `(key, version)`。
    clause_version: int | None = None


# ============================================================ 职责分离（SoD）
#
# 这一组是 2026-10-03 补的。起因：实跑发现**申请人能批掉自己的申请**。
# 依据（原文见 docs/采购内控对照.md）：
#   - 财政部《企业内部控制应用指引第 7 号》第五条：
#     "企业除小额零星物资或服务外，不得安排同一机构办理采购业务全过程"；
#   - 上市公司制度范本的**不相容岗位**第一条：**请购与审批**必须分离；
#   - Oracle Procurement 的 **Prohibit User Self-Approval**：把提交人从审批链里 skip 掉；
#   - OWASP：最小权限、默认拒绝，客户端校验不能作为放行依据。
#
# 为什么做成"纯函数"：这个判定**错了不会报错**，只会让内控静默失效（单据照样走完）。
# 外部实现（human-review-console）也是把它做成 fail-closed 的纯函数判定。
# 只有纯函数才测得动、测得快。


def is_eligible_approver(candidate_id: Any, requester_id: Any) -> bool:
    """这个人能不能当这条申请的审批人。

    **唯一规则**：提交人不能审自己的申请（fail-closed —— 认不出就判不合格）。
    """
    return candidate_id is not None and candidate_id != requester_id


def exclude_requester(candidates: Sequence[Any], requester_id: Any) -> list[Any]:
    """把提交人从候选人里剔除，其余保持原顺序。

    与"同一角色去重"是两件不同的事：
      - 去重解决的是"同一个人在同一张链上出现两次"；
      - 这里解决的是"提交人自己就是这一级的审批人"。
    只做前者，申请人照样能批掉自己的单（M6 就是这么漏的）。
    """
    return [item for item in candidates if is_eligible_approver(item.id, requester_id)]


def _clause_key_of(step: Mapping[str, Any]) -> str | None:
    """取出步骤上声明的 `clause_key`（没有就是 `None`）。

    **只做"是不是一个非空字符串"这一层**，形状校验在保存策略时做
    （`application/coordinators/catalog.py` 会调 `clause.clause_key_is_valid`）——
    这里不做，是因为 `domain/clause.py` 已经 import 本模块，
    反向 import 会成环；而"读的时候再校验"也来不及阻止脏数据落库。
    """
    raw = step.get("clause_key")
    if isinstance(raw, str) and raw:
        return raw
    return None


def _clause_version_of(step: Mapping[str, Any]) -> int | None:
    """取出步骤声明的条款版本；显式非法值留给保存策略时的语义校验。"""
    value = step.get("clause_version")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def resolve_approval_chain(
    policy: Mapping[str, Any],
    request_context: Mapping[str, Any],
) -> list[ApprovalStep]:
    """算出这条申请要走哪几级审批。

    四步，顺序不能换：

      1. 逐条评估 `steps` 里的 `when`，为真的入链；
      2. 加急件追加 `urgency_extra_step`（如果有，且条件成立）；
      3. 走框架协议的品类**去掉采购专员那一级**（框架协议已经定好供应商与价格，
         再让采购审一次是重复劳动）；
      4. 按 `order` 排序，**同一角色只保留最靠前的一级**。

    第 4 步容易被忽略但很关键：策略里同一个角色写两次（比如部门主管在 10 和 30 各有一条），
    不去重的话同一个人会在待办里看到两条一模一样的审批。
    """
    steps: list[ApprovalStep] = []

    raw_steps = policy.get("steps")
    if isinstance(raw_steps, (list, tuple)):
        for item in raw_steps:
            if not isinstance(item, Mapping):
                continue
            when = item.get("when")
            if when is None:
                continue
            try:
                matched = evaluate(when, request_context)
            except RuleError:
                # 策略本身非法（结构错）时**不在这里炸**：保存策略时已经被
                # `validate_policy` 拦过一次；这里遇到脏数据就当"这一级不满足"，
                # 免得一条坏规则让整张单子提交不了（而且错误信息离根因很远）。
                matched = False
            if matched:
                steps.append(
                    ApprovalStep(
                        order=int(item.get("order", 0)),
                        role=str(item.get("role", "")),
                        mode=str(item.get("mode", "SINGLE")),
                        source="POLICY",
                        clause_key=_clause_key_of(item),
                        clause_version=_clause_version_of(item),
                    )
                )

    urgency = policy.get("urgency_extra_step")
    if isinstance(urgency, Mapping) and urgency.get("when") is not None:
        try:
            urgent_matched = evaluate(urgency["when"], request_context)
        except RuleError:
            urgent_matched = False
        if urgent_matched:
            steps.append(
                ApprovalStep(
                    order=int(urgency.get("order", DEFAULT_URGENCY_ORDER)),
                    role=str(urgency.get("role", "")),
                    mode=str(urgency.get("mode", "SINGLE")),
                    source="URGENCY",
                    clause_key=_clause_key_of(urgency),
                    clause_version=_clause_version_of(urgency),
                )
            )

    # 走框架协议：跳过询价环节，因此不需要采购专员审批
    if policy.get("skip_when_framework_contract") and request_context.get(
        "framework_contract"
    ):
        steps = [step for step in steps if step.role != "PROCUREMENT"]

    steps.sort(key=lambda step: step.order)

    seen: set[str] = set()
    unique: list[ApprovalStep] = []
    for step in steps:
        if not step.role or step.role in seen:
            continue
        seen.add(step.role)
        unique.append(step)
    return unique


def _amount_thresholds(node: Any) -> set[int]:
    """从 when 条件里提取 amount_fen 的数值阈值（2026-12-02 策略驱动探针）。

    认得全部比较符里的 amount_fen 数值形态，并递归 all/any/not；
    提出来的值用作探测点：阈值本身、阈值减一分、阈值加一分 ——
    只在边界上翻转生效的策略，固定金额探针永远探不到（修复前实测）。
    """
    out: set[int] = set()
    if isinstance(node, Mapping):
        for op, args in node.items():
            if op in ("all", "any") and isinstance(args, list):
                for sub in args:
                    out |= _amount_thresholds(sub)
            elif op == "not" and isinstance(args, Mapping):
                out |= _amount_thresholds(args)
            elif (
                isinstance(args, list)
                and len(args) == 2
                and args[0] == "amount_fen"
                and isinstance(args[1], int)
                and not isinstance(args[1], bool)
                and args[1] > 0
            ):
                out.add(args[1])
    elif isinstance(node, list):
        for sub in node:
            out |= _amount_thresholds(sub)
    return out


def _literals_at(node: Any, path: str) -> list[Any]:
    """收集 when 条件里对 `path` 使用的比较字面量（期望值），供探针上下文用。

    只认比较符形状（`{"eq": [path, 值]}`），递归 all/any/not；
    结构非法时返回空 —— 可达性检查对非法结构本来就会另行报错。
    """
    found: list[Any] = []
    if not isinstance(node, Mapping) or len(node) != 1:
        return found
    operator, operand = next(iter(node.items()))
    if operator in ("all", "any") and isinstance(operand, (list, tuple)):
        for sub in operand:
            found.extend(_literals_at(sub, path))
    elif operator == "not" and isinstance(operand, Mapping):
        found.extend(_literals_at(operand, path))
    elif isinstance(operand, (list, tuple)) and operand and operand[0] == path:
        found.extend(value for value in operand[1:] if value is not None)
    return found


def _probe_contexts(
    steps: Sequence[Any], urgency_step: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """可达性探针的上下文组合：覆盖白名单里**策略真正引用**的字段。

    只传 `amount_fen` 的话，合法使用 `department_id` / `category_id` /
    `requester_id` / `framework_contract` 的条件因「缺字段判 False」
    被误判成死步骤，合法策略会被 422 拒绝保存。探测值有两类：
    策略里出现过的字面量（`eq` 类条件靠它证明可达）和一个**不同的哨兵值**
    （让 `ne` / `not` 类条件也有翻真的机会）。组合数封顶，防止异常策略爆探针。
    """
    literals: dict[str, list[Any]] = {}
    candidates = [step for step in steps if isinstance(step, Mapping)]
    if urgency_step is not None:
        candidates.append(urgency_step)
    for step in candidates:
        when = step.get("when")
        if when is None:
            continue
        try:
            paths = collect_paths(when)
        except RuleError:
            continue
        for path in paths:
            root = path.split(".")[0]
            if root in ALLOWED_CONTEXT_KEYS and root not in ("amount_fen", "urgency"):
                bucket = literals.setdefault(root, [])
                for value in _literals_at(when, path):
                    if value not in bucket:
                        bucket.append(value)

    contexts: list[dict[str, Any]] = [{}]
    for root, values in literals.items():
        if root == "framework_contract":
            # 布尔开关：真假两个方向都探，不依赖策略里写了哪个
            options: list[Any] = [False, True]
        else:
            options = [*values, "00000000-0000-4000-8000-000000000000"]
        expanded: list[dict[str, Any]] = []
        for context in contexts:
            for option in options:
                expanded.append({**context, root: option})
        contexts = expanded[:64]
    return contexts


def amount_thresholds(*policies: Mapping[str, Any]) -> set[int]:
    """供策略模拟等调用方复用的公开阈值收集入口。

    只读取 `when`，不改策略；参数接受一或多份完整策略。
    """
    out: set[int] = set()
    for policy in policies:
        steps = policy.get("steps")
        if isinstance(steps, (list, tuple)):
            for step in steps:
                if isinstance(step, Mapping):
                    out |= _amount_thresholds(step.get("when"))
        urgency = policy.get("urgency_extra_step")
        if isinstance(urgency, Mapping):
            out |= _amount_thresholds(urgency.get("when"))
    return out


def check_reachability(
    policy: Mapping[str, Any], *, urgency: str | None = None
) -> list[str]:
    """第四层（最外层）校验：策略驱动的金额探针反推策略是否处处可达。

    查出四类问题，都是不会报错、只会算错的那种：

      1. 重复角色：同一角色在链上出现两次 —— 求解时按角色去重，
         后面的级别静默不生效，等于审批层级静默降低；
      2. 空审批链：某个金额区间算出来一级都没有 = 无人审批直接通过；
      3. 死步骤：某一级在任何探测金额下都不会被触发；
      4. 加急级永远不生效：urgency_extra_step 的条件在加急件上都不成立。

    探测金额 2026-12-02 起从策略生成：固定金额之外，对每个 amount_fen
    阈值 T 额外探 T-1 / T / T+1（边界前、边界点、边界后）——
    只在边界上翻转的策略，固定金额永远探不到（修复前实测）。

    urgency 传进来时额外探一次加急上下文。返回问题列表（空 = 通过）。
    """
    problems: list[str] = []

    steps: Sequence[Any] = policy.get("steps") or ()

    # ---- 重复角色（2026-12-02 新增）----
    roles: dict[str, list[Any]] = {}
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        role = step.get("role")
        if role:
            roles.setdefault(str(role), []).append(step.get("order"))
    for role, orders in roles.items():
        if len(orders) > 1:
            shown = "、".join(str(o) for o in orders)
            problems.append(
                f"角色 {role} 在 order={shown} 重复出现（同一角色多级会被按角色去重，后面的级别静默不生效）"
            )

    # ---- 探测金额：固定 + 每个阈值的边界三点 ----
    thresholds: set[int] = set()
    for step in steps:
        if isinstance(step, Mapping):
            thresholds |= _amount_thresholds(step.get("when"))
    urgency_step = policy.get("urgency_extra_step")
    if isinstance(urgency_step, Mapping):
        thresholds |= _amount_thresholds(urgency_step.get("when"))
    probes = sorted(
        {1, *PROBE_AMOUNTS_FEN, *(v for t in thresholds for v in (t - 1, t, t + 1) if v >= 0)}
    )

    triggered: set[int] = set()
    urgency_candidate = (
        urgency_step if isinstance(urgency_step, Mapping) else None
    )
    for context in _probe_contexts(steps, urgency_candidate):
        for amount in probes:
            try:
                chain = resolve_approval_chain(policy, {**context, "amount_fen": amount})
            except RuleError as exc:
                problems.append(f"金额 {amount} 分评估失败：{exc}")
                continue
            if not chain:
                problems.append(
                    f"金额 {amount} 分（{amount / 100:.2f} 元）算出的审批链为空（无人审批）"
                )
            triggered |= {step.order for step in chain}

    for step in steps:
        if not isinstance(step, Mapping):
            continue
        order = step.get("order")
        if order is not None and int(order) not in triggered:
            problems.append(
                f"order={order} 在任何探测金额下都不会被触发（这一级配了但永远不生效）"
            )

    # 加急追加级：只在加急上下文里探一次，否则会被误判成死步骤
    if isinstance(urgency_step, Mapping) and urgency is not None:
        try:
            urgent_chain = resolve_approval_chain(
                policy, {"amount_fen": PROBE_AMOUNTS_FEN[-1], "urgency": urgency}
            )
        except RuleError:
            urgent_chain = []
        if not any(step.order == int(urgency_step.get("order", DEFAULT_URGENCY_ORDER)) for step in urgent_chain):
            problems.append(
                "urgency_extra_step 在加急件上也不会被触发（这一级配了但永远不生效）"
            )

    return problems

