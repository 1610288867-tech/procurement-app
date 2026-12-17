"""回收已软删除且超过明确保留期的附件物理文件。

默认 dry-run。`--execute` 才会删除磁盘文件；数据库记录保留为审计事实，
WAL 归档不进本脚本，必须先核对备份/PITR 窗口。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, ".")

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--retention-days",
        type=int,
        required=True,
        help="软删除后保留天数；必须明确输入，不设隐式默认",
    )
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="默认只 dry-run；加上后才删除已候选的磁盘文件",
    )
    return parser.parse_args()


async def _run(retention_days: int, limit: int, execute: bool) -> int:
    from app.config import get_settings
    from app.database import SessionFactory
    from app.infrastructure.object_store import LocalObjectStore
    from app.infrastructure.repositories.attachment_repo import AttachmentRepository

    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    settings = get_settings()
    store = LocalObjectStore(Path(settings.upload_dir))

    async with SessionFactory() as session:
        repo = AttachmentRepository(session)
        keys = await repo.expired_soft_deleted_keys(deleted_before=cutoff, limit=limit)

    deleted = 0
    reclaimed_bytes = 0
    missing = 0
    for key in keys:
        path = store.path_for(key)
        if not path.exists():
            missing += 1
            print(f"MISSING\t{key}")
            continue
        size = path.stat().st_size
        if execute:
            if not store.delete(key):
                print(f"FAILED\t{key}")
                continue
            deleted += 1
            reclaimed_bytes += size
            print(f"DELETED\t{key}\t{size}")
        else:
            print(f"CANDIDATE\t{key}\t{size}")

    mode = "EXECUTE" if execute else "DRY-RUN"
    print(
        f"mode={mode} cutoff={cutoff.isoformat()} candidates={len(keys)} "
        f"deleted={deleted} missing={missing} reclaimed_bytes={reclaimed_bytes}"
    )
    return 0


def main() -> int:
    args = _parse_args()
    if args.retention_days < 1:
        raise SystemExit("--retention-days 必须大于 0")
    return asyncio.run(_run(args.retention_days, args.limit, args.execute))


if __name__ == "__main__":
    raise SystemExit(main())
