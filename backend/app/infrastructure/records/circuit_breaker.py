"""熔断状态表（P0 加固，2026-10-21）。

============================ 为什么要落到数据库里 ============================
进程内计数有两个致命场景，都**不会报错**、只会让熔断悄悄失效：

    ① 重启 —— 计数归零，恰好是"刚重启完上游还挂着"最需要熔断的时刻；
    ② 多实例 —— 每个实例只看到自己那 1/N 的失败，阈值 3 永远攒不满。

而这两种情况下外部表现完全正常（请求照发、日志照打），
只有账单和超时才看得出来。所以状态必须有一份**跨进程可见**的副本。

============================ 为什么是一张表而不是两张 ============================
一个 `key`（现在的取值是 `chat:<模型名>`）只有一行状态：
失败计数、窗口打开时刻、探针租约。三者必须**一起**原子更新，
拆表就要跨表事务，而跨表事务解决不了"两次读之间被别人改掉"的问题。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.records.base import Base


class CircuitBreakerRecord(Base):
    """某个上游（按 `key` 分片）的熔断状态。"""

    __tablename__ = "circuit_breaker_state"

    #: 分片键：`chat:<模型名>`。**不含用户/会话** —— 我们熔断的是上游，
    #: 不是"某个用户运气不好"，按用户分片只会让上游挂了还继续打。
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    #: 连续失败次数（成功一次归零）
    failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: 窗口打开的时刻；NULL = 从没打开过
    opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 探针租约到期时刻；非空且未过期 = 有一个探针正在飞
    probe_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("failures >= 0", name="ck_breaker_failures_non_negative"),
    )
