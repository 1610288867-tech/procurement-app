"""组合类 KnowledgeCoordinator 与组装工厂。

2026-12-02 拆分说明：类体按职责拆到五个 Mixin 文件，类名、方法、装饰器与事务边界保持不变。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from typing import Any

from app.application.coordinators.approval import ApprovalCoordinator
from app.application.coordinators.audit import AuditTrail
from app.application.coordinators.knowledge._shared import (
    logger,
)
from app.application.coordinators.knowledge.agent import AgentOpsMixin
from app.application.coordinators.knowledge.documents import DocumentsOpsMixin
from app.application.coordinators.knowledge.drafting import DraftGuidanceOpsMixin
from app.application.coordinators.knowledge.qa import QAOpsMixin
from app.application.coordinators.knowledge.sessions import SessionsOpsMixin
from app.application.coordinators.knowledge.usage import UsageOpsMixin
from app.application.coordinators.purchase import PurchaseCoordinator
from app.application.ports import (
    ChatModelPort,
    EmbeddingPort,
    ObjectStorePort,
    UnitOfWork,
)
from app.errors import BusinessError
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository


class KnowledgeCoordinator(
    AgentOpsMixin,
    DocumentsOpsMixin,
    DraftGuidanceOpsMixin,
    QAOpsMixin,
    SessionsOpsMixin,
    UsageOpsMixin,
):
    """知识库与问答协调者（M11）。

2026-12-02 起按职责拆成五个 Mixin 文件，类名与公开/私有方法保持不变；事务边界仍只在这一个类上（AGENTS 技术纪律 2）。"""

    def __init__(
        self,
        *,
        knowledge: KnowledgeRepository,
        object_store: ObjectStorePort,
        chat_model: ChatModelPort,
        embedder: EmbeddingPort,
        uow: UnitOfWork,
        top_k: int,
        min_score: float,
        strong_score: float = 0.70,
        source_prefix: str = "",
        price_config: str = "",
        purchase: PurchaseCoordinator | None = None,
        approval: ApprovalCoordinator | None = None,
        session: AsyncSession | None = None,
        audit: AuditTrail | None = None,
    ) -> None:
        self._knowledge = knowledge
        self._store = object_store
        self._chat = chat_model
        #: 算向量的实现（本地哈希 / 真模型）。**由边界层按配置选**，这里不做判断 ——
        #: 与 `chat_model` 同一个理由：测试要注入一个"故意给错维度"的实现来验证校验，
        #: 而"选哪个实现"写死在协调者里，那条验证就只能靠真模型碰运气。
        self._embedder = embedder
        self._uow = uow
        self._top_k = top_k
        self._min_score = min_score
        #: "依据够不够硬"的第二道线（见 `_should_use_agent` 的三档判据）
        self._strong_score = strong_score
        #: 检索范围限制（来源键前缀）。**生产留空**；只有质量门禁会把它设成 `EVAL-`。
        #: 为什么需要它：门禁的分母（语料池）必须固定，否则"多灌几份制度"会被
        #: 读成"检索变差了"—— 实测踩到过 MRR 0.932 → 0.848，代码一个字没改。
        #: 见 `Settings.knowledge_source_prefix`。
        self._source_prefix = source_prefix.strip()
        #: 模型价格表配置（`model=输入价,输出价;...`），用于成本核算。
        #: **保留原始字符串**而不是解析后的字典：坏配置要在**每次真正用到时**
        #: 报一次警告（而不是启动时静默丢掉），而且改了 .env 重启即生效。
        self._price_config = price_config
        #: Agent 工具要用的两个协调者。**默认 `None` = 关掉 Agent 路径**：
        #: 没有它们时行为与加 Agent 之前**完全一致**（直接回"制度中没有找到相关规定"）。
        #: 这个默认值让"加了 Agent"这件事可以被逐层接上，而不是一次性改完所有装配点。
        self._purchase = purchase
        self._approval = approval
        #: 知识库文档审计（批次 A3 / H-002）：只有管理员写入口会注入。
        #: 上传/重试写“**受理成功**”审计（与建行 / 认领同一事务）；
        #: 停用/恢复写（它们改变“哪些制度参与检索”）。
        self._audit = audit
        #: Agent 运行记录（M12++）。**用请求那个会话** —— `agent_runs.session_id`
        #: 外键指向 `chat_sessions`，而那个会话行是 `_prepare` 在同一次请求里
        #: 刚建、还没提交的；独立会话看不到它，插入会直接外键违约（实测撞到过，
        #: 见 `_agent_run` 的说明）。
        #:
        #: ⚠️ **`session` 现在必填**（原来是 `session or SessionFactory()`）：
        #: 那个回退是为了"离线脚本没有请求会话"这一种情况，代价是**用例层
        #: 直接 import 了会话工厂**（RISKS 第一节第 1 条）。现在改成缺了就直接报错 ——
        #: 装配点只有 `build_knowledge_coordinator` 一处，它一直都会传。
        #: 宁可启动就炸，也不要留一条"悄悄自己开会话"的暗路：
        #: 那条路与外键（`agent_runs.session_id`）的要求本身就冲突，实测撞过。
        if session is None:
            raise RuntimeError(
                "KnowledgeCoordinator 需要请求会话（`session`）—— "
                "请走 build_knowledge_coordinator 装配，不要绕过它"
            )
        from app.infrastructure.repositories.agent_run_repo import AgentRunRepository

        self._run_repo = AgentRunRepository(session)




def build_knowledge_coordinator(
    session: Any,
    *,
    object_store: ObjectStorePort,
    chat_model: ChatModelPort,
    embedder: EmbeddingPort,
    top_k: int,
    min_score: float,
    strong_score: float = 0.70,
    source_prefix: str = "",
    price_config: str = "",
    purchase: PurchaseCoordinator | None = None,
    approval: ApprovalCoordinator | None = None,
    audit: AuditTrail | None = None,
) -> KnowledgeCoordinator:
    """按一次请求的会话装配知识库用例的依赖。

    与其它 `build_*_coordinator` 同一个理由：装配只写一份，边界层与测试共用。

    `chat_model` 与 `embedder` 都是**参数**而不是在这里 new 出来的：
    测试要注入"故意引用不存在编号的假模型"与"故意给错维度的假 embedder"
    来验证两条校验，而把选实现的逻辑写死在装配里，那两条验证就只能靠真模型碰运气。
    选哪一个实现由**边界层**决定（见 `boundaries/http/knowledge.py`）。
    """
    # ============================ 两个阈值的关系要在**装配处**校验 ============================
    # `min_score` 管"能不能用检索回答"，`strong_score` 管"要不要直接回答"。
    # 若 `strong_score < min_score`，三档判据就退化成"有依据就直接答" ——
    # 弱依据那条分支**永远走不到**，而它在代码里看起来还在。
    # 这种配置错误的表现是"路由莫名其妙全走制度问答"，所以宁可启动就报。
    if strong_score and strong_score < min_score:
        raise BusinessError(
            f"KNOWLEDGE_STRONG_SCORE（{strong_score}）不能小于 "
            f"KNOWLEDGE_MIN_SCORE（{min_score}）—— "
            "否则「依据不够硬时先试 Agent」那条分支永远走不到",
            status_code=500,
            code="KNOWLEDGE_THRESHOLDS_INVERTED",
        )
    if source_prefix:
        # **必须留痕**：这是"检索范围被缩窄"的配置，而它变差的方式是
        # "助手答不上来"，看起来像知识库里没这份制度。
        logger.warning(
            "检索范围被限制在 source_key 前缀 %r 之内（KNOWLEDGE_SOURCE_PREFIX）——"
            "这个前缀之外的制度**不会**被检索到。生产环境应当留空。",
            source_prefix,
        )
    return KnowledgeCoordinator(
        knowledge=KnowledgeRepository(session),
        object_store=object_store,
        chat_model=chat_model,
        embedder=embedder,
        uow=session,
        top_k=top_k,
        min_score=min_score,
        strong_score=strong_score,
        source_prefix=source_prefix,
        price_config=price_config,
        purchase=purchase,
        approval=approval,
        # 请求会话一路传下去：Agent 运行记录要用它（见 `_agent_run` 的说明）
        session=session,
        audit=audit,
    )


