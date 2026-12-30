"""运行期组合根：**唯一**允许 import `app.database` 的地方。

============================ 这个文件在还一笔债 ============================
在此之前，`application/coordinators/` 里直接 `from app.database import SessionFactory`：

    · `purchase.py` —— 提交成功后要用**一个全新的会话**回读主单
      （条件更新不刷新会话缓存，用同一个会话会读到 DRAFT，实测踩过）
    · `knowledge.py` —— `agent_runs` 仓库的默认会话

后果是"用例层直接依赖会话工厂"（[RISKS.md](../../../RISKS.md) 第一节第 1 条）：
用例层本该只描述"我需要什么能力"，而"怎么开一个会话"是基础设施的事。
更实际的问题是**它没法被替换** —— 想换连接方式、想在测试里用另一个工厂、
想让脚本用只读账号，都得改用例层。

============================ 现在的做法 ============================
用例层改成**注入一个可调用对象**（`new_session`），签名是"调用它得到一个
异步上下文管理器"。组合根把这件能力提供出来，边界层在装配时注入。

于是依赖方向回到单向：`boundaries/` → `application/` → `domain/`，
`infrastructure/` 实现端口 —— 而 `application/` 不再认识 `app.database`。

============================ 为什么不做成"更完整的 DI 容器" ============================
这个项目只有一处需要它（回读 + 一个仓库的默认会话）。引一个 DI 框架或自己写
容器，收益是"看起来架构更纯"，代价是**每个用例的构造都多一层间接**——
而本项目最有价值的性质恰恰是"读一个协调者就知道它依赖什么"。
最小的一步能还清这笔债，就只走这一步。
"""

from __future__ import annotations

from typing import Any

from app.application.coordinators.policy_audit import PolicyAuditCoordinator
from app.database import SessionFactory
from app.domain.event_routing import (
    deviation_alert_fingerprint,
    deviation_alert_notification_id,
    route_deviation_event,
)
from app.infrastructure.repositories.approval_repo import ApprovalRepository
from app.infrastructure.repositories.catalog_repo import CatalogRepository
from app.infrastructure.repositories.clause_repo import ClauseRepository
from app.infrastructure.repositories.decision_repo import DecisionRepository
from app.infrastructure.repositories.policy_deviation_repo import (
    PolicyDeviationSnapshotRepository,
)

__all__ = ["approval_deviation_refresher", "new_session"]


def new_session() -> Any:
    """新的数据库会话（异步上下文管理器）。

    **返回 `Any` 而不是 `AsyncSession`**：这样用例层（`application/`）不必
    import SQLAlchemy 就能声明"我需要一个能开新会话的东西"。类型检查在
    边界层那一侧由真实实现兜住。
    """
    return SessionFactory()


def approval_deviation_refresher(session: Any) -> Any:
    """在组合根装配审批事件的偏差投影器；HTTP 边界之间不互相导入。"""

    coordinator = PolicyAuditCoordinator(
        clauses=ClauseRepository(session),
        catalog=CatalogRepository(session),
        approvals=ApprovalRepository(session),
        decisions=DecisionRepository(session),
        snapshots=PolicyDeviationSnapshotRepository(session),
        uow=session,
    )

    async def refresh_and_route(event: Any) -> Any:
        result = await coordinator.refresh_snapshot(event)
        if result is not None and getattr(result, "updated", False):
            record = result.record
            route = route_deviation_event(
                dict(record.payload),
                event_id=record.source_event_id,
                event_seq=int(record.source_event_seq),
            )
            if route is not None:
                from app.infrastructure.repositories.event_outbox_repo import (
                    EventOutboxRepository,
                )

                # 2A.9（2026-12-22）：通知 id 按**告警内容指纹**派生 ——
                # 告警集合不变时后续事件算出同一个 id，被 Outbox 去重压掉，
                # 不再逐事件刷屏；新缺口出现（指纹变化）才会真正打扰管理员。
                fingerprint = deviation_alert_fingerprint(dict(record.payload))
                await EventOutboxRepository(session).route(
                    route,
                    event_id=deviation_alert_notification_id(fingerprint),
                    source_event_seq=int(record.source_event_seq),
                    payload=dict(record.payload),
                    owner_id=None,
                    actor_id=None,
                )
        return result

    return refresh_and_route
