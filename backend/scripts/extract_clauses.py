"""从制度语料里抽"金额 → 审批角色"条款候选（A′ 第三步）。

    cd backend

    # 只看会抽出什么，不写库（默认）
    .venv\\Scripts\\python.exe scripts\\extract_clauses.py

    # 只扫某一份制度
    .venv\\Scripts\\python.exe scripts\\extract_clauses.py --doc SEED-APPROVAL-AUTHORITY

    # 真的写进 clauses（**未确认**的候选，不参与核查）
    .venv\\Scripts\\python.exe scripts\\extract_clauses.py --apply

============================ 它绝对不做的事 ============================
**不自动确认。** 抽出来的每一条都是 `confirmed_at IS NULL` 的候选，
不参与覆盖矩阵、不参与偏差判定。理由不是保守，是实测：
Policy→Tests 的 slot 级相似度只有 0.24–0.39（见 docs/ai/先例与定位.md 3.①），
机器填的字段还不够准。确认这一步只能由人做，它才是一次**判断**。

============================ 为什么规则层没有 LLM ============================
抽取规则在 `domain/clause_extract.py`（纯函数、离线可测）。
本脚本只负责"取语料 → 调规则 → 落库 / 打印"，不含任何模型调用。

模型该上场的地方是"哪句是义务句"，而那一层现在由**义务词表**顶着 ——
它会有漏（跨句的、表格形的、引用其他条款的），所以脚本每次都把
**跳过的句数与原因**打出来。否则"抽到 0 条"会被误读成"制度里没有规定"。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections import Counter
from pathlib import Path

# ============================ 往终端打印,先钉住编码（`AGENTS.md` 6.0）============================
# 本脚本会用 `✓` / `⚠️` 做结果标记。Windows 上 Python 的 stdout 默认按控制台代码页编码，
# 输出被重定向到文件时（回归入口就是这么调它的）会 UnicodeEncodeError ——
# 而它恰好是"抽取是否跑通"的唯一输出。`errors="replace"` 兜住最差的终端。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.database import SessionFactory, engine  # noqa: E402
from app.domain.clause_extract import (  # noqa: E402
    ExtractedClause,
    extract_from_text,
)

# ⚠️ **外键指向的表也要在 metadata 里**（实测踩到）：只 import `ClauseRecord` 时，
# SQLAlchemy 解析不了 `clauses.confirmed_by → users.id` 与
# `clauses.source_chunk_id → knowledge_chunks.id`，抛
# `NoReferencedTableError: could not find table 'users'`。
# 报错看上去像"迁移建错了表"，实际是**脚本 import 不全**。
# （pytest 里不会复现：conftest 把整个 app 都 import 了。）
from app.infrastructure.records import auth as _auth  # noqa: E402, F401
from app.infrastructure.records.clause import ClauseRecord  # noqa: E402
from app.infrastructure.records.knowledge import (  # noqa: E402
    DOC_READY,
    KnowledgeDocRecord,
)
from app.infrastructure.repositories.clause_repo import ClauseRepository  # noqa: E402
from app.infrastructure.repositories.knowledge_repo import KnowledgeRepository  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从制度语料抽取条款候选（金额 → 审批角色）")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真的写进 clauses（未确认候选）。不给就是空跑。",
    )
    parser.add_argument(
        "--doc",
        help="只扫这一份制度（按 source_key 前缀匹配），便于单篇排查",
    )
    return parser.parse_args()


def _yuan(fen: int) -> str:
    return f"{fen // 100}.{fen % 100:02d} 元"


async def _collect_candidates(
    *, doc_prefix: str | None
) -> tuple[list[tuple[ClauseRecord, ExtractedClause]], list[tuple[str, str]], int, int]:
    """扫语料并抽出候选。返回 `(候选+所属文档, 跳过的句子, 文档数, 片数)`。"""
    candidates: list[tuple[ClauseRecord, ExtractedClause]] = []
    skipped: list[tuple[str, str]] = []
    doc_count = 0
    chunk_count = 0

    async with SessionFactory() as session:
        knowledge = KnowledgeRepository(session)
        docs = list((await session.scalars(select(KnowledgeDocRecord))).all())
        ready = [doc for doc in docs if doc.status == DOC_READY]
        if doc_prefix:
            ready = [doc for doc in ready if doc.source_key.startswith(doc_prefix)]

        for doc in ready:
            # 只扫**当前生效版本**：旧版本的条款已经被取代，再抽一遍只会造重复
            current = await knowledge.current_doc_ids()
            if doc.id not in current:
                continue
            doc_count += 1
            chunks = await knowledge.list_chunks(doc.id)
            chunk_count += len(chunks)
            # 序号在同一份制度内连续 —— 分块边界不会让同一条款拿到两个键
            index = 1
            for chunk in chunks:
                result = extract_from_text(
                    text=chunk.content, source_key=doc.source_key, start_index=index
                )
                for clause in result.clauses:
                    candidates.append((doc, clause))
                skipped.extend(result.skipped)
                index += len(result.clauses)
    return candidates, skipped, doc_count, chunk_count


async def _apply(candidates: list[tuple[ClauseRecord, ExtractedClause]]) -> tuple[int, int]:
    """把候选写进库（**不确认**）。返回 `(新增, 已存在跳过)`。"""
    created = 0
    existing = 0
    async with SessionFactory() as session:
        repo = ClauseRepository(session)
        for doc, clause in candidates:
            already = await session.scalar(
                select(ClauseRecord.id).where(ClauseRecord.clause_key == clause.clause_key)
            )
            if already is not None:
                # 幂等：同一个键不重复造版本。改了写法要人显式建新版，
                # 让"版本变更"是一个可追溯的动作，而不是重跑脚本的副作用。
                existing += 1
                continue
            await repo.create_candidate(
                clause_key=clause.clause_key,
                source_quote=clause.source_quote,
                requirement=clause.requirement,
                condition=clause.condition,
                required_roles=list(clause.required_roles),
                testable=clause.testable,
                testable_reason=clause.testable_reason,
                source_doc_id=doc.id,
                source_doc_version=doc.version,
            )
            created += 1
        await session.commit()
    return created, existing


async def _run(args: argparse.Namespace) -> int:
    candidates, skipped, doc_count, chunk_count = await _collect_candidates(
        doc_prefix=args.doc
    )

    print(f"扫描：{doc_count} 份制度 / {chunk_count} 片")
    print(f"候选：{len(candidates)} 条{'（空跑，未写库）' if not args.apply else ''}")

    for doc, clause in candidates:
        mark = "可核查" if clause.testable else "不可核查"
        roles = "/".join(clause.required_roles) or "（无）"
        # 不可核查的条款门槛是**占位值**（`{"gte": ["amount_fen", 0]}`），
        # 打成"0.00 元"会让人以为门槛真的是 0 —— 显示成 `—` 更诚实
        threshold = (
            f"{_yuan(clause.condition['gte'][1]):>12}" if clause.testable else f"{'—':>12}"
        )
        print(
            f"  {clause.clause_key:<40} {roles:<20} 门槛 {threshold}  {mark}"
            f"   ← {doc.source_key}"
        )
        if not clause.testable and clause.testable_reason:
            print(f"      ⚠️ {clause.testable_reason}")

    # 跳过的句子必须报出来：否则"抽到 0 条"会被读成"制度里没有规定"
    if skipped:
        reasons = Counter(reason.split("（")[0] for _, reason in skipped)
        print(f"跳过 {len(skipped)} 句，原因分布：")
        for reason, count in reasons.most_common():
            print(f"  {count:>3} 句 —— {reason}")

    if args.apply:
        created, existing = await _apply(candidates)
        print(f"写库：新增 {created} 条候选（未确认），已存在跳过 {existing} 条")
        if created:
            print(
                "下一步：这些条款**还不参与核查** —— 需要人工确认"
                "（`ClauseRepository.confirm`）之后才会进覆盖矩阵。"
            )
        return 0

    print("\n（空跑）加 --apply 才会写进 clauses；写入的仍是**未确认**候选。")
    return 0


def main() -> int:
    args = _parse_args()

    async def wrapped() -> int:
        try:
            return await _run(args)
        finally:
            # 连接池绑定在创建它的事件循环上，脚本结束前丢掉
            await engine.dispose()

    return asyncio.run(wrapped())


if __name__ == "__main__":
    sys.exit(main())
