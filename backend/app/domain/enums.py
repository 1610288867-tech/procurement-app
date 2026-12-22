"""采购主流程的枚举（M5）。

这一层是纯 Python，**不 import 任何框架**。

============================ 为什么状态与事件类型要分开两个模块 ============================
状态（`RequestStatus`）回答"这张单子现在在哪"；
事件类型（`domain/events.py`）回答"它经历过什么"。

它们看起来成对出现，但**不是一回事**：一次状态变更会写一条事件，可事件里还有
"创建草稿"这种**不改变状态**的动作（草稿建出来时本来就是 DRAFT）。
把它们混成一个枚举，早晚会出现"用事件类型当状态用"的代码——
那样事件的只追加语义就保不住了（有人会想去"修正"事件）。

============================ 字符串值即数据库列值 ============================
这些常量的**字面值会直接落进数据库列**，所以：
  - 不许改字面值（改了要一起写迁移刷历史数据）；
  - 不许在别处另写一份字符串（用常量，别写 `"DRAFT"`）。
"""

from __future__ import annotations

from enum import StrEnum


# ============================ 付款状态（M10 / 8.4，实施计划 2455-2461） ============================
class PaymentStatus(StrEnum):
    """付款单状态；字面值与数据库 CHECK、既有 API 完全一致。"""

    PENDING = "PENDING"  # 刚创建，还没付
    PAID = "PAID"  # 已执行付款
    #: 付款尝试失败（**保留痕迹，允许重新发起**）。
    #: ⚠️ 这一档与 `uq_payment_active` 的部分唯一索引是配套的：
    #: 索引的条件是 `status <> 'FAILED'`，所以失败之后还能再建付款单 ——
    #: 普通 `UNIQUE(request_id)` 会让"允许重新发起"这条规则**根本执行不了**。
    FAILED = "FAILED"
    #: 全额退款之后的付款单（M16 / 16.2）。
    #: ⚠️ **它不是"付款失败"**，也不是"没付过"：钱确实付出去了，只是又原路退回。
    #: 所以 `PAID` 的语义没有变 —— 部分退款时状态仍是 `PAID`，
    #: 只有累计退款额等于实付额才进入这一档。金额看 `refunded_fen`，不看状态。
    REFUNDED = "REFUNDED"


# 既有调用方继续用常量；这些别名不再另立词表，而是由上面的枚举派生。
PAYMENT_PENDING = PaymentStatus.PENDING.value
PAYMENT_PAID = PaymentStatus.PAID.value
PAYMENT_FAILED = PaymentStatus.FAILED.value
PAYMENT_REFUNDED = PaymentStatus.REFUNDED.value
PAYMENT_STATUSES: tuple[str, ...] = tuple(status.value for status in PaymentStatus)

# 采购申请主单状态（M5 四个 + M6 两个 + M10 履约链全部）
STATUS_DRAFT = "DRAFT"
STATUS_IN_APPROVAL = "IN_APPROVAL"
STATUS_DISCARDED = "DISCARDED"
STATUS_WITHDRAWN = "WITHDRAWN"
STATUS_SOURCING = "SOURCING"  # 审批通过，进入询价 / 定标（M6）
STATUS_REJECTED = "REJECTED"  # 任一级驳回（M6）
STATUS_AWARDED = "AWARDED"  # 已定标，等待下单（M10 / 8.1）
STATUS_ORDERED = "ORDERED"  # 已下单，等待收货（M10 / 8.2）
STATUS_RECEIVED = "RECEIVED"  # 已收货，等待发票（M10 / 8.2）
STATUS_INVOICED = "INVOICED"  # 已收到发票，等待付款（M10 / 8.3）
STATUS_PAID = "PAID"  # 已付款，等待归档（M10 / 8.4）
STATUS_CLOSED = "CLOSED"  # 已归档（终态）
STATUS_TERMINATED = "TERMINATED"  # 已终止（终态；口径⑤，2026-12-21 拍板）


class RequestStatus(StrEnum):
    """主单状态。

    用 `StrEnum` 而不是普通 `Enum`：它的成员**本身就是 str**，
    直接进 SQL 参数、直接做 JSON 字段都不用再 `.value` 一次，
    少一层转换就少一处写错的机会。
    """

    DRAFT = STATUS_DRAFT
    IN_APPROVAL = STATUS_IN_APPROVAL
    DISCARDED = STATUS_DISCARDED
    WITHDRAWN = STATUS_WITHDRAWN
    SOURCING = STATUS_SOURCING
    REJECTED = STATUS_REJECTED
    AWARDED = STATUS_AWARDED
    ORDERED = STATUS_ORDERED
    RECEIVED = STATUS_RECEIVED
    INVOICED = STATUS_INVOICED
    PAID = STATUS_PAID
    CLOSED = STATUS_CLOSED
    TERMINATED = STATUS_TERMINATED  # 口径⑤：SOURCING / AWARDED 可终止并释放预留
    # ⚠️ 到此为止是全部正常态（TERMINATED 由口径⑤在 2026-12-21 加入，
    # 有真实入口：采购发起 + 财务确认）。
    # `PARTIALLY_RECEIVED` **永远不该加**：第一版只做整单收货，
    # 留一个走不到的状态会让"合法/非法转移"那批测试失去意义
    # （`domain/state_machine.py` 的文件头写了这条纪律）。


class OrderStatus(StrEnum):
    """订单状态：只允许主单履约链上两张凭证都合法的两档。"""

    ORDERED = RequestStatus.ORDERED.value
    RECEIVED = RequestStatus.RECEIVED.value


class ReceiptStatus(StrEnum):
    """收货单状态。第一版整单收货，没有走不到的 `PARTIALLY_RECEIVED`。"""

    RECEIVED = RequestStatus.RECEIVED.value


class InvoiceStatus(StrEnum):
    """发票状态：`ACTIVE` 参与匹配，`VOIDED` 只留审计痕迹。"""

    ACTIVE = "ACTIVE"
    VOIDED = "VOIDED"


class MatchIssueCode(StrEnum):
    """三单匹配问题码：前端按它决定高亮哪一列。"""

    OVER_RECEIPT = "OVER_RECEIPT"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
    SUPPLIER_MISMATCH = "SUPPLIER_MISMATCH"
    NO_ORDER = "NO_ORDER"
    NO_RECEIPT = "NO_RECEIPT"
    NO_INVOICE = "NO_INVOICE"


class QuotationStatus(StrEnum):
    """报价状态；`EXPIRED` 由有效期惰性结算，不另设定时任务。

    `SUPERSEDED`（审查添加项 5，2026-12-22）：被更正的历史行 ——
    更正报价不改动旧行，挂新行顶替它，历史报价与事件都留着。
    """

    SUBMITTED = "SUBMITTED"
    EXPIRED = "EXPIRED"
    SELECTED = "SELECTED"
    NOT_SELECTED = "NOT_SELECTED"
    SUPERSEDED = "SUPERSEDED"


class PolicyCoverageStatus(StrEnum):
    """制度覆盖结论；不可机械核查显式单列，不允许并入“已实现”。"""

    IMPLEMENTED = "IMPLEMENTED"
    UNVERIFIABLE = "UNVERIFIABLE"
    GAP = "GAP"


class DeviationKind(StrEnum):
    """审批偏差分类；`MATCH` 不进入偏差响应。"""

    MISSING = "MISSING"
    EXTRA = "EXTRA"


class DeviationLevel(StrEnum):
    """偏差展示等级：缺级告警，多级记录。"""

    ALERT = "ALERT"
    INFO = "INFO"


class AgentRunStatus(StrEnum):
    """Agent 运行状态；终态无出口，只有 INTERRUPTED 可续跑。"""

    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


class KnowledgeDocStatus(StrEnum):
    """制度文档处理状态；归档用 `active` 表达，不混入处理状态。"""

    PENDING = "PENDING"
    READY = "READY"
    FAILED = "FAILED"


class UserRole(StrEnum):
    """账号角色；权限判定按未知角色取最窄范围，响应不再开放任意字符串。"""

    REQUESTER = "REQUESTER"
    DEPT_MANAGER = "DEPT_MANAGER"
    DEPT_HEAD = "DEPT_HEAD"
    PROCUREMENT = "PROCUREMENT"
    FINANCE = "FINANCE"
    GM = "GM"
    RECEIVER = "RECEIVER"
    ADMIN = "ADMIN"


class ChatMessageRole(StrEnum):
    """会话历史角色；助手不能执行操作，没有 system/tool 角色。"""

    USER = "USER"
    ASSISTANT = "ASSISTANT"


class AgentStopReason(StrEnum):
    """Agent 停止原因；两个 fallback 值是实际 API 会返回的补充词表。"""

    ANSWERED = "answered"
    MAX_ROUNDS = "max_rounds"
    TIMEOUT = "timeout"
    TOO_MANY_FAILURES = "too_many_failures"
    FELL_BACK_TO_POLICY = "fell_back_to_policy"
    FELL_BACK_TO_POLICY_EMPTY = "fell_back_to_policy_empty"


#: 审批任务状态（M6）。
#: **刻意没有"还没轮到"这一档** —— 那件事由 `approval_flows.current_step_order`
#: 表达（一个概念只存一处，两份状态必然漂移）。
TASK_PENDING = "PENDING"
TASK_APPROVED = "APPROVED"
TASK_REJECTED = "REJECTED"
TASK_CANCELLED = "CANCELLED"

TASK_STATUSES: tuple[str, ...] = (
    TASK_PENDING,
    TASK_APPROVED,
    TASK_REJECTED,
    TASK_CANCELLED,
)

#: 审批流状态（M6）
FLOW_RUNNING = "RUNNING"
FLOW_APPROVED = "APPROVED"
FLOW_REJECTED = "REJECTED"
FLOW_CANCELLED = "CANCELLED"

FLOW_STATUSES: tuple[str, ...] = (FLOW_RUNNING, FLOW_APPROVED, FLOW_REJECTED, FLOW_CANCELLED)

#: 审批模式
MODE_SINGLE = "SINGLE"
MODE_ALL = "ALL"


#: 预算流水类型（M7）。三类合起来必须能还原预算的**每一次**变动：
#: `RESERVE`（提交时预留） / `RELEASE`（驳回、撤回，以及"预留 − 实付"的差额） / `SPEND`（付款结转）。
#:
#: 注意 `RELEASE` 有两种来源，这正是"差额必须显式释放"那条规则的落点：
#: 少了差额那一条，预留会永久挂在账上，而账面看不出任何异常。
TX_RESERVE = "RESERVE"
TX_RELEASE = "RELEASE"
TX_SPEND = "SPEND"
#: 退款冲正（M16 / 16.2）：**反向流水**，把已花的额度退回可用。
#: ⚠️ 与另外三类不同，它**可以重复出现**（部分退款可能有多次），
#: 所以 `budget_transactions` 的唯一约束对这一档是放开的部分索引。
TX_REFUND = "REFUND"

BUDGET_TX_KINDS: tuple[str, ...] = (TX_RESERVE, TX_RELEASE, TX_SPEND, TX_REFUND)


# 紧急程度。规则 DSL 里会用到（`{"eq": ["urgency", "URGENT"]}`），
# 所以它既是数据库列值，也是策略上下文里的取值。
URGENCY_NORMAL = "NORMAL"
URGENCY_URGENT = "URGENT"

URGENCIES: tuple[str, ...] = (URGENCY_NORMAL, URGENCY_URGENT)

DEFAULT_URGENCY = URGENCY_NORMAL


#: 附件用途（M9）。与 `docs/实施计划` 第 2 步的清单一致。
#: 它是**给人看的分类**，不参与任何校验判定 —— 上传时校验的是内容与大小，
#: 不是"这张发票该不该挂在这个环节"（那属于 M10 的履约链）。
ATTACH_QUOTATION = "QUOTATION"
ATTACH_CONTRACT = "CONTRACT"
ATTACH_INVOICE = "INVOICE"
ATTACH_RECEIPT = "RECEIPT"
ATTACH_OTHER = "OTHER"

ATTACHMENT_KINDS: tuple[str, ...] = (
    ATTACH_QUOTATION,
    ATTACH_CONTRACT,
    ATTACH_INVOICE,
    ATTACH_RECEIPT,
    ATTACH_OTHER,
)

DEFAULT_ATTACHMENT_KIND = ATTACH_OTHER
