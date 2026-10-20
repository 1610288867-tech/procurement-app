"""共享限流 / 配额的两张表（M17.5）。

为什么是**两张**表而不是一张：

    rate_limit_events   只追加的事件（登录失败、一次问答的 token 用量）。
                        并发安全靠"只插不改" —— 计数是聚合出来的，不存在丢更新。
    rate_limit_leases   "多久没来过了"这类**必须原子判定的闸门**（问答的最小间隔）。
                        用 `INSERT ... ON CONFLICT DO UPDATE ... WHERE` 做条件更新，
                        两个实例同时判定时只有一个能拿到。

时间列统一是 `timestamptz`，写入处用 `to_timestamp(:epoch)`：调用方传的是
epoch 秒（与 `time.time()` 一致），测试里"跨过一天"只要传不同的数。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.records.base import Base


class RateLimitEventRecord(Base):
    """一条限流事件。**只追加**，过期靠窗口过滤 + 机会式清理。"""

    __tablename__ = "rate_limit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    #: LOGIN_FAILURE / CHAT_TOKENS —— 用桶名把两类语义隔开，一张表也能各自计数
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)
    #: 登录失败是 username（已被 `strip().lower()` 归一），配额是 user_id
    subject: Mapped[str] = mapped_column(String(128), nullable=False)
    #: 这次事件记多少量。登录失败记 0，问答记估算/真实 token 数
    amount: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 查询形如 `where bucket=… and subject=… and occurred_at > …`，
        # 三列复合索引正好覆盖，DESC 让"取最近"也走同一棵索引
        Index(
            "ix_rate_limit_events_lookup",
            "bucket",
            "subject",
            text("occurred_at DESC"),
        ),
        CheckConstraint("amount >= 0", name="ck_rate_limit_amount_non_negative"),
    )


class RateLimitLeaseRecord(Base):
    """某个 (bucket, subject) 上一次被放行的时间。

    只用于**需要原子判定**的闸门：问答的最小间隔。多实例下同一个用户
    同时发两个请求，条件更新只会让其中一个把 `last_at` 推到 `now`。
    """

    __tablename__ = "rate_limit_leases"

    bucket: Mapped[str] = mapped_column(String(32), primary_key=True)
    subject: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
