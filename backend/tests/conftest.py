"""测试共用的 fixture。

分档纪律（见 pyproject.toml）：

    pytest -m unit          纯函数，不连数据库，毫秒级（**默认档**）
    pytest -m integration   需要 PostgreSQL 在跑
    pytest -m ""            全量

M0 阶段只有一个健康检查冒烟测试，用来证明"pytest 能跑"。
从 M2 起开始放真正的东西：test_rules.py / test_approval_engine.py /
test_state_machine.py / test_budget_concurrency.py / test_settlement_policy.py。

M3 起多了一个 `user_factory`：集成测试要一个"登录态"才能打受保护的接口，
而这个账号必须是**测试自己造的** —— 依赖 seed 数据会让测试互相干扰。
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.database import SessionFactory
from app.domain.budget_policy import resolve_budget_year
from app.domain.permissions import ROLE_ADMIN, ROLE_FINANCE, ROLE_REQUESTER
from app.infrastructure.records.agent_task import AgentTaskEventRecord, AgentTaskRecord
from app.infrastructure.records.audit import AuditLogRecord
from app.infrastructure.records.auth import UserRecord, UserRoleRecord
from app.infrastructure.records.outbox import EventDeliveryRecord, EventOutboxRecord
from app.infrastructure.records.purchase import (
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.security import hash_password
from app.infrastructure.token_quota import token_quota
from app.main import app

# 测试账号统一用这个口令。它是测试数据，不是任何真实环境的凭证。
TEST_PASSWORD = "Dev-Passw0rd!"

#: 集成测试默认配的预算额度：100 万元（分）。
#: 定得比任何一条用例的申请都大 —— 这些用例验的是审批与权限，不是预算不足；
#: 真要撞预算边界时，用例自己指定金额（见 `tests/test_api_budget.py`）。
DEFAULT_BUDGET_FEN = 100_000_000


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# 登录限流从 M17.5 起存在 PostgreSQL（`rate_limit_events`），不再需要"每个用例前清字典"：
# 每个用例的账号名都是 `t-<uuid>`，键天然隔离。**不做全局清空**也是刻意的 ——
# 全局 DELETE 会让所有单元测试都依赖数据库，而 `pytest -m unit` 必须是毫秒级、无外部依赖。


# 名字刻意不叫 TestXxx：pytest 会把它当成待收集的测试类，报 PytestCollectionWarning。
@dataclass
class Account:
    id: uuid.UUID
    username: str
    password: str
    roles: list[str] = field(default_factory=list)


UserFactory = Callable[..., Awaitable[Account]]


@pytest.fixture
async def user_factory() -> AsyncIterator[UserFactory]:
    """造一个可用账号，用例结束后连角色一起删掉。"""
    created: list[uuid.UUID] = []

    async def make(
        *,
        roles: list[str],
        department_id: uuid.UUID | None = None,
        active: bool = True,
        password: str = TEST_PASSWORD,
    ) -> Account:
        username = f"t-{uuid.uuid4().hex[:10]}"
        async with SessionFactory() as session:
            user = UserRecord(
                username=username,
                password_hash=hash_password(password),
                full_name=f"{roles[0] if roles else 'USER'} 测试账号",
                department_id=department_id,
                active=active,
            )
            session.add(user)
            await session.flush()
            for role in roles:
                session.add(UserRoleRecord(user_id=user.id, role=role))
            await session.commit()
            created.append(user.id)
            return Account(
                id=user.id, username=username, password=password, roles=list(roles)
            )

    try:
        yield make
    finally:
        async with SessionFactory() as session:
            if created:
                # 先删引用这些账号的业务数据，再删账号本身。
                # 为什么放在这里而不是各用例自己的清理器里：pytest 按相反顺序拆 fixture，
                # 而这个工厂的清理**总是最后一个跑**；只要有任何一张表引用 users.id，
                # 删账号就会撞外键，而且报错发生在 teardown 里，看不出是清理顺序的问题。
                # M5 起 purchase_requests / request_events / idempotency_records 都引用它。
                linked_outbox_ids = list(
                    (
                        await session.scalars(
                            select(EventOutboxRecord.id)
                            .join(
                                EventDeliveryRecord,
                                EventDeliveryRecord.outbox_id
                                == EventOutboxRecord.id,
                            )
                            .where(EventDeliveryRecord.recipient_id.in_(created))
                        )
                    ).all()
                )
                await session.execute(
                    delete(EventDeliveryRecord).where(
                        (EventDeliveryRecord.recipient_id.in_(created))
                        | (
                            EventDeliveryRecord.outbox_id.in_(
                                select(EventOutboxRecord.id).where(
                                    EventOutboxRecord.owner_id.in_(created)
                                )
                            )
                        )
                    )
                )
                await session.execute(
                    delete(EventOutboxRecord).where(
                        EventOutboxRecord.owner_id.in_(created)
                        | EventOutboxRecord.id.in_(linked_outbox_ids)
                    )
                )
                await session.execute(
                    delete(RequestEventRecord).where(
                        RequestEventRecord.actor_id.in_(created)
                    )
                )
                await session.execute(
                    delete(PurchaseItemRecord).where(
                        PurchaseItemRecord.request_id.in_(
                            select(PurchaseRequestRecord.id).where(
                                PurchaseRequestRecord.requester_id.in_(created)
                            )
                        )
                    )
                )
                await session.execute(
                    delete(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.requester_id.in_(created)
                    )
                )
                await session.execute(
                    delete(IdempotencyRecord).where(
                        IdempotencyRecord.actor_id.in_(created)
                    )
                )
                await session.execute(
                    delete(AgentTaskEventRecord).where(
                        AgentTaskEventRecord.task_id.in_(
                            select(AgentTaskRecord.id).where(
                                AgentTaskRecord.actor_id.in_(created)
                            )
                        )
                    )
                )
                await session.execute(
                    delete(AgentTaskRecord).where(
                        AgentTaskRecord.actor_id.in_(created)
                    )
                )
                # 审计的 actor_id 刻意不建外键（删账号不抹痕迹），所以清理测试账号时
                # 必须显式删掉它们留下的审计行；否则每跑一次测试就多一批噪声。
                await session.execute(
                    delete(AuditLogRecord).where(AuditLogRecord.actor_id.in_(created))
                )
                await session.execute(
                    delete(UserRoleRecord).where(UserRoleRecord.user_id.in_(created))
                )
                await session.execute(delete(UserRecord).where(UserRecord.id.in_(created)))
            await session.commit()


async def login_as(http: AsyncClient, account: Account) -> None:
    """让这台 client 带上该账号的 Cookie。"""
    response = await http.post(
        "/api/v1/auth/login",
        json={"username": account.username, "password": account.password},
    )
    assert response.status_code == 200, response.text


def budget_year() -> int:
    """预算按「提交时刻所在年度」认领（M7），测试造预算时用**同一个口径**。

    2026-12-22（批次 4）：改为直接调领域层的 `resolve_budget_year`
    （按组织时区 `Asia/Shanghai`）。旧写法 `datetime.now(UTC).year` 在
    每年 1 月 1 日的前 8 小时里会算出**上一年**—— 领域按北京时间已进新年，
    夹具还在造旧年的预算，于是提交一律 422「没有预算」。
    年度口径只有一处实现，两处各写一份必然在年界上翻车。
    """
    return resolve_budget_year(datetime.now(UTC))


async def create_budget(
    admin: AsyncClient,
    *,
    department_id: str,
    category_id: str,
    amount_fen: int = DEFAULT_BUDGET_FEN,
    year: int | None = None,
) -> dict:
    """给"部门 × 品类 × 年度"配一条预算。

    M7 起**提交必须有预算**：没有预算行 = 计划外 → 422（业务规则第 1 条）。
    所以凡是会走到"提交"的集成测试，都得先有这一条 ——
    这恰恰是那条口径在测试里的体现，而不是测试的累赘。
    """
    response = await admin.post(
        "/api/v1/admin/budgets",
        json={
            "department_id": department_id,
            "category_id": category_id,
            "year": year if year is not None else budget_year(),
            "amount_fen": amount_fen,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
async def admin_client(user_factory: UserFactory) -> AsyncIterator[AsyncClient]:
    """**已登录管理员**的客户端。

    M3 起 `/api/v1/admin/*` 要求 ADMIN 角色，主数据的集成测试都得用它。
    M5 起业务接口（/api/v1/requests、/api/v1/approvals）也要求登录，
    所以"随便挑一个已登录客户端"就用它。
    （`/api/v1/suppliers` 已于 2026-10-03 从公开改为要求登录；department / category 仍公开。）
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        await login_as(http, await user_factory(roles=[ROLE_ADMIN]))
        yield http


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """匿名客户端。每个用例一台独立的"浏览器"，Cookie 互不串门。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture(autouse=True)
def _reset_token_quota() -> None:
    """把问答配额调成"测试用参数"，并把 embedding 强制成**离线实现**。

    ============================ 为什么不再清空配额记录 ============================
    M17.5 起配额存在 PostgreSQL（`rate_limit_events`），不再有"进程内字典跨用例累积"。
    每个用例的账号 id 都是新造的（`user_factory`），键天然隔离，所以这里只**调参数**
    （默认 20 万 token 不可能在测试里跑满），不做任何数据库清理 ——
    全局 DELETE 会让 `pytest -m unit` 也依赖数据库，破坏"毫秒级、无外部依赖"。

    ============================ 为什么测试要用 `local` embedding ============================
    默认配置是 `llamacpp`（真模型、效果更好），但**测试不该依赖外部服务在跑**：
    那样的测试会在没准备 llama.cpp 运行时的机器上、以及 CI 里全红，
    而且每次上传文档都要等一次真实推理（实测：不设它时集成测试会因模型不可用直接 500）。

    这一层要验的是**装配与流程**（切分、入库、检索、引用校验、落库），
    不是"这个 embedding 模型好不好"—— 后者由 `scripts/knowledge_eval.py`
    用真模型在专门的评测里量（见 `docs/AI-评测baseline.md`）。

    所以这里强制成 `local`：离线、毫秒级，结论只关于代码、不关于环境。
    """
    from app.config import get_settings

    token_quota.configure(
        max_tokens_per_window=200_000, window_seconds=86_400.0, min_interval_seconds=0.0
    )
    # `get_settings` 带缓存，所以这里是"改那个缓存对象"，对后续请求立即生效；
    # 用完恢复，免得影响别的测试文件（它们可能断言默认值）。
    settings = get_settings()
    original_provider = settings.knowledge_embedding_provider
    settings.knowledge_embedding_provider = "local"
    yield
    settings.knowledge_embedding_provider = original_provider
    token_quota.configure(min_interval_seconds=0.0)


#: 非本测试套件造的、但会污染**检索类**用例的制度文档前缀。#:
#: 为什么需要这份清单：`test_api_knowledge.py` 里有几条用例断言
#: "**空库时不该有来源**"、"兜底回答不该有支撑性问题" ——
#: 它们的成立前提是"库里只有本用例上传的那份制度"。
#: 而下面这些前缀的文档是**别的工具造的**：
#:
#:     M11PAGE-   scripts\m11-知识库实测.mjs（页面实测）
#:     EVAL-      backend\scripts\knowledge_eval.py（评测集）
#:     PROBE      scripts\regression_probes.py
#:
#: `testdata_cleanup.py` 平时会清它们，但**执行顺序不保证**：
#: 实测踩到 —— 页面实测（回归第 9 步）造的 `M11PAGE-*` 文档，
#: 被第 12 步的清理删掉之前，第 2 步的 pytest 已经跑过了；
#: 而手动重跑 pytest 时它还在，于是两条用例失败。
#: **检索类测试必须自己保证起点干净，不能依赖别处恰好清过。**
POLLUTING_DOC_PREFIXES = ("M11PAGE-%", "M11TEST-%", "EVAL-%", "PROBE%")


@pytest.fixture(scope="session", autouse=True)
async def _clean_polluting_knowledge_docs() -> AsyncIterator[None]:
    """整个测试会话开始前，清掉别的工具留下的、会污染检索的制度文档。

    **只动上面那份前缀清单里的东西** —— 不碰任何手工上传的制度文档，
    也不碰任何业务数据。所以它是安全的：清掉的都是"可再生"的测试数据
    （页面实测与评测脚本每次运行都会重新造）。
    """
    from app.infrastructure.records.knowledge import (
        KnowledgeChunkRecord,
        KnowledgeDocRecord,
    )

    async with SessionFactory() as session:
        from sqlalchemy import or_

        conditions = [
            KnowledgeDocRecord.source_key.like(prefix)
            for prefix in POLLUTING_DOC_PREFIXES
        ]
        doc_ids = select(KnowledgeDocRecord.id).where(or_(*conditions))
        await session.execute(
            delete(KnowledgeChunkRecord).where(KnowledgeChunkRecord.doc_id.in_(doc_ids))
        )
        await session.execute(delete(KnowledgeDocRecord).where(or_(*conditions)))
        await session.commit()
    yield

# ---- 拒绝路径证据用例的最小世界（2026-12-02 阶段二.3；自包含，不依赖 _code）----
@pytest.fixture
async def rejection_world(user_factory, admin_client):
    suffix = uuid.uuid4().hex[:8]
    dept_response = await admin_client.post(
        '/api/v1/admin/departments',
        json={'name': f't-拒绝证据部门-{suffix}', 'code': f't-DEPT-{suffix}'},
    )
    assert dept_response.status_code in (200, 201), dept_response.text
    department_id = dept_response.json()['id']
    category_response = await admin_client.post(
        '/api/v1/admin/categories',
        json={
            'name': f't-拒绝证据品类-{suffix}',
            'code': f't-CAT-{suffix}',
            'approval_policy': {'steps': [{'order': 10, 'role': 'DEPT_MANAGER', 'when': {'gte': ['amount_fen', 0]}}]},
        },
    )
    assert category_response.status_code in (200, 201), category_response.text
    category_id = category_response.json()['id']
    budget_response = await admin_client.post(
        '/api/v1/admin/budgets',
        json={
            'department_id': department_id,
            'category_id': category_id,
            'year': datetime.now(UTC).year,
            'amount_fen': 5_000_000,
        },
    )
    assert budget_response.status_code in (200, 201), budget_response.text
    requester_account = await user_factory(roles=[ROLE_REQUESTER], department_id=uuid.UUID(department_id))
    manager_account = await user_factory(roles=['DEPT_MANAGER'], department_id=uuid.UUID(department_id))
    finance_account = await user_factory(roles=[ROLE_FINANCE], department_id=None)
    requester = AsyncClient(transport=ASGITransport(app=app), base_url='http://test')
    manager = AsyncClient(transport=ASGITransport(app=app), base_url='http://test')
    finance = AsyncClient(transport=ASGITransport(app=app), base_url='http://test')
    await login_as(requester, requester_account)
    await login_as(manager, manager_account)
    await login_as(finance, finance_account)

    async def make_user(roles, department_id=None):
        account = await user_factory(roles=roles, department_id=department_id)
        client = AsyncClient(transport=ASGITransport(app=app), base_url='http://test')
        await login_as(client, account)
        return client, account

    async def make_no_dept(roles):
        return await make_user(roles, None)

    class _RejectionWorld:
        pass

    w = _RejectionWorld()
    w.admin = admin_client
    w.requester = requester
    w.requester_account = requester_account
    w.manager = manager
    w.department_id = department_id
    w.category_id = category_id
    w.make_no_dept = make_no_dept
    w.make_user = make_user
    w.finance = finance
    w.finance_account = finance_account
    w.user_factory = user_factory
    w.admin = admin_client

    async def login(client, account):
        await login_as(client, account)
    w.login = login
    yield w

