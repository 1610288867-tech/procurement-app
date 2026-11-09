"""被拒尝试留痕（M14）。

`denied_attempts` 只记一件事：**有人试图做他被允许范围之外的事**。
它和 `request_events` / `audit_logs` 是三种不同的东西，不要混：

| 表 | 记什么 | 什么时候写 |
| --- | --- | --- |
| `request_events` | 申请**状态怎么变的** | 业务成功推进时 |
| `audit_logs` | 业务动作的**操作员与载荷** | 业务动作成功时 |
| `denied_attempts`（本表） | 业务动作**被拒**时 | 403 抛出时 |

=========================== 三个不肯让步的设计 ============================
**1. 只记 403，不记 404 —— 这是有意的。**
   本项目把"不在可见范围内"统一返回 404（不告诉对方这东西存在）。
   如果 404 也留痕，那么"我把 id 打错一位"和"有人在试探别人的单"
   在表里长得一模一样，噪声会淹掉信号；而 403 的语义是明确的
   "**这东西你看见了，但你不许动**"，正好是需要记录的那一类。

**2. `actor_id` 故意不建外键。**
   留痕的意义在于**事后还能查**。如果 `ON DELETE CASCADE`，
   删掉账号就把他的越权痕迹一起删了；如果 `ON DELETE SET NULL`，
   痕迹还在但不知道是谁。所以这里存裸 UUID + 当时的角色快照
   （`actor_role`），接受"可能指向一个已不存在的账号"这个代价。

**3. 写入用独立事务（见 `infrastructure/audit_sink.py`）。**
   拒绝发生时，业务事务通常正在回滚。留痕若跟着它回滚，
   等于"越权被拒的那一刻什么都没留下"—— 这正是 M14 要修的问题。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.records.base import Base


class DeniedAttemptRecord(Base):
    """一条被拒尝试。**只追加**：没有任何更新或删除的入口。"""

    __tablename__ = "denied_attempts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 与访问日志、错误体里的 request_id 一致，靠这 12 个字符能把三方对上
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 未登录就撞到 401 不算被拒（那是"先去登录"），所以这里可能为空
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    actor_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    # exc.code（目前恒为 FORBIDDEN）+ exc.message（中文原因），
    # 后者是排障时唯一能一眼看懂"他到底想干什么"的字段
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")


class AuditLogRecord(Base):
    """成功的管理动作留痕（批次 A2）。

    ============================ 它和另外两张表的分工 ============================
    `request_events` 记"某张申请怎么变的"，`denied_attempts` 记"谁被拒了"，
    本表只记**管理员对配置/主数据的成功修改**：预算、审批策略、供应商、
    品类、部门、账号。三张表各回答一个问题，不互相替代。

    ============================ 三条硬约束 ============================
    1. **只追加**：代码里没有 update / delete 入口；发现写错只能再写一条修正记录。
    2. **`actor_id` 不建外键**：删账号不该抹掉"他当时改过什么"。
    3. **`before` / `after` 由调用方给**：本表只负责存，不负责推导。
       调用方必须传**白名单字段**，尤其不能把口令/令牌写进来。
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_time", "occurred_at"),
        Index("ix_audit_logs_actor_time", "actor_id", "occurred_at"),
        Index("ix_audit_logs_action_time", "action", "occurred_at"),
        Index("ix_audit_logs_target", "target_type", "target_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: 与访问日志/错误体一致，靠这 12 个字符把三方对上
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    actor_role: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: 动作词表（如 `BUDGET_UPDATE`）。不设 CHECK：新动作随批次增加，
    #: 而"忘了改 CHECK"的代价是把一次真实修改变成 500。
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    #: 目标标识：UUID 或业务编码。用字符串是为了同时容纳两者。
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
