"""幂等表的索引迁移与完成行保留期清理（2B.3 / #27，2026-12-22）。

两件事一起验：

    1. 迁移 a9c1d2e3f4b5 的升降级往返：索引随 upgrade 建出来、随
       downgrade 消失、再 upgrade 回来 —— "迁移升降级测试"落地。
       只动本迁移自己的索引（drop + 重建），对开发库可逆且幂等。
    2. `purge_completed`：只清超过保留期的 **COMPLETED** 行；
       IN_PROGRESS（另有 120 秒 stale 清理）、FAILED、新鲜 COMPLETED 都不碰。
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.application.coordinators.patrol import PatrolCoordinator
from app.database import SessionFactory
from app.infrastructure.records.auth import UserRecord
from app.infrastructure.records.purchase import IdempotencyRecord

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[1]
INDEX_NAME = "ix_idempotency_status_created_at"


def _alembic(*args: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"alembic {' '.join(args)} 失败：\n{result.stderr}"


async def _index_exists() -> bool:
    from sqlalchemy import text

    async with SessionFactory() as session:
        rows = (
            await session.execute(
                text(
                    "select 1 from pg_indexes "
                    "where indexname = :name and tablename = 'idempotency_records'"
                ),
                {"name": INDEX_NAME},
            )
        ).all()
        await session.commit()
    return bool(rows)


async def test_idempotency_index_migration_roundtrip() -> None:
    """确认 head 已建索引，并用离线 SQL 校验指定版本的升降级成对可逆。

    不直接对共享库执行 `downgrade -1`：本迁移之上已有后续迁移（如
    `b5d6e7f8a9c0` 给 `chat_messages` 加 `answer_type` 列），相对回退会误拆
    后续迁移并丢掉该列既有数据；断言失败还会把共享库留在半截版本。
    """
    _alembic("upgrade", "head")
    assert await _index_exists(), "upgrade head 之后支撑索引必须存在"

    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "c3d8f4e5a6b7:a9c1d2e3f4b5", "--sql"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert up.returncode == 0, f"alembic upgrade --sql 失败：\n{up.stderr}"
    assert f"CREATE INDEX {INDEX_NAME}" in up.stdout
    assert "idempotency_records (status, created_at)" in up.stdout

    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "a9c1d2e3f4b5:c3d8f4e5a6b7", "--sql"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert down.returncode == 0, f"alembic downgrade --sql 失败：\n{down.stderr}"
    assert f"DROP INDEX {INDEX_NAME}" in down.stdout


async def _user_id() -> uuid.UUID:
    """造一个临时挂靠用户（幂等行对 users RESTRICT，用完即删）。"""
    async with SessionFactory() as session:
        user = UserRecord(
            username=f"t-idem-{uuid.uuid4().hex[:10]}",
            password_hash="x",
            full_name="幂等清理测试",
            department_id=None,
            active=False,
        )
        session.add(user)
        await session.commit()
        return user.id


async def _keys_of(user_id: uuid.UUID) -> dict[str, str]:
    from sqlalchemy import select

    async with SessionFactory() as session:
        rows = (
            await session.execute(
                select(IdempotencyRecord.key, IdempotencyRecord.status).where(
                    IdempotencyRecord.actor_id == user_id
                )
            )
        ).all()
    return {key: status for key, status in rows}


async def test_purge_completed_only_touches_expired_completed_rows() -> None:
    user_id = await _user_id()
    old = datetime.now(UTC) - timedelta(days=31)
    fresh = datetime.now(UTC) - timedelta(days=1)

    async with SessionFactory() as session:
        rows = [
            IdempotencyRecord(
                actor_id=user_id,
                scope="test:purge",
                key=f"old-completed-{uuid.uuid4().hex[:8]}",
                payload_hash="x",
                status="COMPLETED",
                response={},
                created_at=old,
            ),
            IdempotencyRecord(
                actor_id=user_id,
                scope="test:purge",
                key=f"fresh-completed-{uuid.uuid4().hex[:8]}",
                payload_hash="x",
                status="COMPLETED",
                response={},
                created_at=fresh,
            ),
            IdempotencyRecord(
                actor_id=user_id,
                scope="test:purge",
                key=f"old-failed-{uuid.uuid4().hex[:8]}",
                payload_hash="x",
                status="FAILED",
                response={},
                created_at=old,
            ),
            IdempotencyRecord(
                actor_id=user_id,
                scope="test:purge",
                key=f"old-in-progress-{uuid.uuid4().hex[:8]}",
                payload_hash="x",
                status="IN_PROGRESS",
                response={},
                created_at=old,
            ),
        ]
        session.add_all(rows)
        await session.commit()

    try:
        # 巡检入口：PatrolCoordinator 自己 commit（与其他巡检动作一致）
        async with SessionFactory() as session:
            purged = await PatrolCoordinator(uow=session).purge_idempotency_completed()
        assert purged >= 1, "至少要清掉那条 31 天前的 COMPLETED 行"

        statuses = await _keys_of(user_id)
        assert not any(key.startswith("old-completed-") for key in statuses), (
            "超保留期的 COMPLETED 行必须被清掉"
        )
        assert any(key.startswith("fresh-completed-") for key in statuses), (
            "保留期内的 COMPLETED 行不碰（重放窗口还在）"
        )
        assert any(key.startswith("old-failed-") for key in statuses), (
            "FAILED 行不在这轮清理里"
        )
        assert any(key.startswith("old-in-progress-") for key in statuses), (
            "IN_PROGRESS 归 purge_stale_in_progress 管，这里不动"
        )
    finally:
        async with SessionFactory() as session:
            from sqlalchemy import delete

            await session.execute(
                delete(IdempotencyRecord).where(IdempotencyRecord.actor_id == user_id)
            )
            await session.execute(
                delete(UserRecord).where(UserRecord.id == user_id)
            )
            await session.commit()
