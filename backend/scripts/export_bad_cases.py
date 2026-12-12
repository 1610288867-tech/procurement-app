"""导出 H-008 坏例池为**评测草稿**。

导出是只读动作；输出文件是草稿，必须人工审核后才能进入正式评测集。
不自动训练、不改 Prompt、不改 AI 门禁。

用法（backend 目录）：
    .\\.venv\\Scripts\\python.exe scripts\\export_bad_cases.py --out ..\\docs\\bad-cases-draft.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, ".")

from sqlalchemy import text

from app.database import SessionFactory

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


QUERY = text(
    """
    select
      f.id as feedback_id,
      m.id as message_id,
      s.id as session_id,
      s.title as session_title,
      q.content as question,
      m.content as answer,
      m.sources,
      f.rating,
      f.comment,
      m.used_model,
      f.updated_at
    from chat_feedback f
    join chat_messages m on m.id = f.message_id
    join chat_sessions s on s.id = m.session_id
    left join chat_messages q
      on q.session_id = m.session_id
     and q.seq = m.seq - 1
     and q.role = 'USER'
    where f.rating = -1
    order by f.updated_at desc
    limit :limit
    """
)


def row_to_draft(row: Any) -> dict[str, Any]:
    return {
        "draft_version": 1,
        "exported_at": datetime.now(UTC).isoformat(),
        "feedback_id": str(row.feedback_id),
        "message_id": str(row.message_id),
        "session_id": str(row.session_id),
        "session_title": row.session_title,
        "question": row.question,
        "answer": row.answer,
        "sources": row.sources or [],
        "rating": int(row.rating),
        "comment": row.comment,
        "used_model": bool(row.used_model),
        "review_status": "DRAFT",
    }


async def export_bad_cases(out: Path, limit: int) -> int:
    async with SessionFactory() as session:
        rows = (await session.execute(QUERY, {"limit": limit})).all()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(
                json.dumps(row_to_draft(row), ensure_ascii=False, sort_keys=True)
                + "\n"
            )
    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 AI 坏例池评测草稿")
    parser.add_argument(
        "--out",
        required=True,
        help="输出 JSONL 文件；父目录必须已存在或可创建",
    )
    parser.add_argument("--limit", type=int, default=100, help="最多导出条数")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit 必须大于 0")
    count = asyncio.run(export_bad_cases(Path(args.out), args.limit))
    print(f"已导出 {count} 条评测草稿：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
