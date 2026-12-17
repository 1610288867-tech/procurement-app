"""知识库检索与生成评测运行器（M11 增强）。

它回答一个问题：**这套 RAG 到底好不好，好在哪、差在哪。**

============================ 为什么必须分层测 ============================
RAG 出问题时最难回答的是"**到底是检索没找到，还是模型没答对**"：

    该找的资料没进上下文        → 检索问题（改切分 / 换 embedding / 调阈值）
    资料进了上下文但答案还是错的  → 生成问题（改 prompt / 换模型）

只看"最终回答对不对"永远分不开这两者。所以本脚本出**两层指标**：

    检索层：Recall@K / Precision@K / MRR / 命中率   （`domain/retrieval_metrics.py`）
    生成层：引用完整性 + 引用支撑率（Faithfulness 近似）（`domain/citation_support.py`）

============================ 定位标记法（本评测集的关键设计）============================
用例文件里给每一节制度埋了 `[[cN]]` 标记，运行时把标记**映射成真实的 chunk id**。
好处：**改了切分参数（size / overlap）也不用改评测集** ——
而写死 chunk 编号的评测集，在改一次切分之后就整份失效了。

============================ 用法 ============================
    cd backend
    .venv\\Scripts\\python.exe scripts\\knowledge_eval.py                    # 跑全量
    .venv\\Scripts\\python.exe scripts\\knowledge_eval.py --category unanswerable
    .venv\\Scripts\\python.exe scripts\\knowledge_eval.py --save baseline.json
    .venv\\Scripts\\python.exe scripts\\knowledge_eval.py --compare baseline.json

⚠️ **本脚本会往数据库写测试数据，跑完自清理**（用 `EVAL-` 前缀的 source_key
与临时账号，退出前删干净）。它**不依赖外部服务**（用 ASGI 直连应用）。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import uuid
from pathlib import Path
from typing import Any

# ============================ 输出必须是 UTF-8（否则本脚本会崩）============================
# 报告里用了 `✓`（U+2713）、`✗`（U+2717）、`⚠️`（U+26A0 U+FE0F）作为可读标记，
# 而 Windows 上 Python 的 stdout **默认按控制台代码页编码**。
# 在 `chcp 936`（GBK）的终端里，这五个字符一个都编不出来 ——
# 报错是 `UnicodeEncodeError: 'gbk' codec can't encode character '\u2713'`，
# **在跑完所有用例之后、打印报告时**抛，于是看起来像"评测失败"，
# 其实评测已经跑完了（实测踩到：退出码 1，但库里数据都对）。
#
# 修法选"把 stdout 设成 UTF-8"而不是"把 ✓ 换成 ASCII"：
# 后者会丢掉报告的可读性，而且这个脚本是要**给人看**的。
# `errors="replace"` 兜底：万一某台机器的控制台连 UTF-8 都显示不了，
# 也只会显示成问号，**不会再抛异常打断报告**。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        # 极少数环境不支持（已重定向到不支持 reconfigure 的对象）—— 忽略即可，
        # 那种情况下本来也不会走到这个编码问题。
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, ".")

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionFactory  # noqa: E402
from app.domain.citation_support import (  # noqa: E402
    KIND_DISTANT,
    KIND_NEGATION,
    KIND_NUMBER,
)
from app.domain.grounded_answer import NO_GROUNDING_ANSWER  # noqa: E402
from app.domain.permissions import ROLE_ADMIN  # noqa: E402
from app.domain.prompts import (  # noqa: E402
    select_prompt,
    set_prompt_version_override,
)
from app.domain.retrieval_metrics import (  # noqa: E402
    mean_reciprocal_rank,
    ndcg_at_k,
    recall_at_k,
    summarize_retrieval,
    top1_accuracy,
)
from app.infrastructure.records.audit import AuditLogRecord  # noqa: E402
from app.infrastructure.records.auth import UserRecord, UserRoleRecord  # noqa: E402
from app.infrastructure.records.knowledge import (  # noqa: E402
    ChatMessageRecord,
    ChatSessionRecord,
    KnowledgeChunkRecord,
    KnowledgeDocRecord,
)
from app.infrastructure.security import hash_password  # noqa: E402
from app.infrastructure.token_quota import token_quota  # noqa: E402
from app.main import app  # noqa: E402

CASES_FILE = Path(__file__).parent / "eval" / "knowledge_eval_cases.json"
PASSWORD = "Dev-Passw0rd!"
#: 本脚本造的数据一律带这个前缀，清理时按它认（与集成测试的 M11TEST- 区分开）。
SOURCE_PREFIX = "EVAL-"
USERNAME_PREFIX = "eval-"
#: 相关性的收益等级（NDCG 用）：命中期望片段记"完全相关"。
#: 只给 3 与 0 两档是因为评测集里没有标"部分相关" —— **不猜没标的东西**。
GAIN_FULL = 3

#: **旧 47 条**的分类。阶段 7 之后新增 identifier 与复杂分桶，它们刻意更难；
#: 门禁的 MRR 继续只看这一组，否则"评测集变难"会被误读成"检索退化"。
LEGACY_CATEGORIES = ("fact", "condition", "cross_version", "colloquial", "unanswerable")

#: 阶段 7 之后补的复杂分桶。它们是**能力测试**，不是新的硬门槛：
#: 先报告，等真实问句里积累够样本、确认稳定后再决定要不要进门禁。
COMPLEX_CATEGORIES = (
    "multi_hop",
    "comparison",
    "aggregation",
    "no_identifier",
    "follow_up",
    "long_doc",
)

#: 报告里的固定顺序（先看新分桶，再看旧口径）。
REPORT_CATEGORIES = ("identifier", *COMPLEX_CATEGORIES, *LEGACY_CATEGORIES)


# ---------------------------------------------------------------- 数据准备


async def purge_previous_evals() -> int:
    """跑之前先清掉**上一次评测留下的** `EVAL-` 文档。

    ============================ 为什么要先清（这是一个实测踩到的坑）============================
    第一次跑评测时，库里残留着更早一次手工运行留下的 `EVAL-` 制度文档。
    结果是：定位标记 `[[c2]]` 在**两份文档**里都能找到，
    `resolve_markers` 把标记映射到了其中一份的片段，而检索命中的是另一份 ——
    指标看起来很正常（Recall 1.000 / 段内排名 0.977），**但那是污染后的数字**。
    等回归入口里的清理脚本把它们删掉之后，真实的 MRR 只有 0.879。

    **教训**：评测脚本必须**自己保证起点干净**，而不是依赖别处恰好清过。
    否则"同一份代码两次跑出不同数字"，而且差得不多、很难发现。
    """
    async with SessionFactory() as session:
        doc_ids = select(KnowledgeDocRecord.id).where(
            KnowledgeDocRecord.source_key.like("EVAL%")
        )
        count = len(list((await session.scalars(doc_ids)).all()))
        # H-002：上传/重试现在会写 `audit_logs`。测试语料的审计行必须与文档一起清，
        # 否则每跑一次门禁就往审计页加十几条噪声（审计只追加，不会自己消失）。
        # 判据与文档清理一致：`source_key` 以 `EVAL` 开头。
        await session.execute(
            delete(AuditLogRecord).where(
                AuditLogRecord.after["source_key"].astext.like("EVAL%")
            )
        )
        if count:
            await session.execute(
                delete(KnowledgeChunkRecord).where(
                    KnowledgeChunkRecord.doc_id.in_(doc_ids)
                )
            )
            await session.execute(
                delete(KnowledgeDocRecord).where(
                    KnowledgeDocRecord.source_key.like("EVAL%")
                )
            )
        await session.commit()
        return count


async def create_admin() -> tuple[uuid.UUID, str]:
    """造一个临时管理员账号（上传制度、提问都用它）。"""
    username = f"{USERNAME_PREFIX}{uuid.uuid4().hex[:8]}"
    async with SessionFactory() as session:
        user = UserRecord(
            username=username,
            password_hash=hash_password(PASSWORD),
            full_name="Eval 评测账号",
            department_id=None,
            active=True,
        )
        session.add(user)
        await session.flush()
        session.add(UserRoleRecord(user_id=user.id, role=ROLE_ADMIN))
        await session.commit()
        return user.id, username


async def purge(user_id: uuid.UUID) -> None:
    """清掉本脚本造的一切（**顺序由外键决定，不能调**）。"""
    async with SessionFactory() as session:
        doc_ids = select(KnowledgeDocRecord.id).where(
            KnowledgeDocRecord.source_key.like("EVAL%")
        )
        session_ids = select(ChatSessionRecord.id).where(
            ChatSessionRecord.user_id == user_id
        )
        await session.execute(
            delete(ChatMessageRecord).where(ChatMessageRecord.session_id.in_(session_ids))
        )
        await session.execute(
            delete(ChatSessionRecord).where(ChatSessionRecord.user_id == user_id)
        )
        await session.execute(
            delete(AuditLogRecord).where(
                AuditLogRecord.after["source_key"].astext.like("EVAL%")
            )
        )
        await session.execute(
            delete(KnowledgeChunkRecord).where(KnowledgeChunkRecord.doc_id.in_(doc_ids))
        )
        await session.execute(
            delete(KnowledgeDocRecord).where(
                KnowledgeDocRecord.source_key.like("EVAL%")
            )
        )
        await session.execute(
            delete(UserRoleRecord).where(UserRoleRecord.user_id == user_id)
        )
        await session.execute(delete(UserRecord).where(UserRecord.id == user_id))
        await session.commit()


async def upload_documents(client: AsyncClient, documents: list[dict[str, Any]]) -> None:
    """把评测用的制度文档传进知识库。"""
    for doc in documents:
        data: dict[str, str] = {
            "source_key": doc["source_key"],
            "title": doc["title"],
            "version": str(doc["version"]),
        }
        if doc.get("effective_from"):
            data["effective_from"] = doc["effective_from"]
        response = await client.post(
            "/api/v1/admin/knowledge-docs",
            data=data,
            files={"file": (f"{doc['source_key']}-v{doc['version']}.txt", doc["text"].encode(), "text/plain")},
        )
        if response.status_code != 201:
            raise SystemExit(
                f"上传失败（{doc['source_key']} v{doc['version']}）："
                f"{response.status_code} {response.text[:200]}"
            )


async def resolve_markers() -> dict[str, list[str]]:
    """把制度文本里的 `[[cN]]` 标记映射成**所有**包含它的 chunk id。

    做法：查所有评测文档的片段，按标记出现的位置认领。
    **标记会留在片段内容里**（切分不会把它切掉，因为它是纯文本），
    所以这一步是确定性的 —— 不依赖 chunk 编号，只依赖标记本身。

    ⚠️ **一个 marker 可能出现在多片里**：`CHUNK_OVERLAP=100`，长制度切分时
    相邻片会重叠；标记落在重叠区就会同时出现在两片。阶段 9 之前这里用
    `setdefault` 只记第一片，于是“另一片含同一标记却被判错”——LD-06 就是
    这样被误判的。现在返回列表，评测的相关集合取并集。
    """
    mapping: dict[str, list[str]] = {}
    async with SessionFactory() as session:
        doc_ids = list(
            (
                await session.scalars(
                    select(KnowledgeDocRecord.id).where(
                        KnowledgeDocRecord.source_key.like("EVAL%")
                    )
                )
            ).all()
        )
        chunks = list(
            (
                await session.scalars(
                    select(KnowledgeChunkRecord)
                    .where(KnowledgeChunkRecord.doc_id.in_(doc_ids))
                    .order_by(KnowledgeChunkRecord.chunk_no)
                )
            ).all()
        )
    for chunk in chunks:
        content = chunk.content
        cursor = 0
        while True:
            start = content.find("[[", cursor)
            if start < 0:
                break
            end = content.find("]]", start)
            if end < 0:
                break
            marker = content[start + 2 : end]
            # 同一片里重复出现只记一次；跨片则都要记（重叠区）。
            ids = mapping.setdefault(marker, [])
            chunk_id = str(chunk.id)
            if chunk_id not in ids:
                ids.append(chunk_id)
            cursor = end + 2
    return mapping


# ---------------------------------------------------------------- 单例评测

#: 被限流时最多重试几次、每次等多久。
#:
#: 评测是**批处理**：113 条连发会撞上 0.35s 的最小提问间隔（见 `token_quota`）。
#: 本脚本在登录后把**最小间隔**关掉（token 上限不动），所以正常情况下不应再有 429；
#: 这里保留重试是**兜底**：如果批处理策略被改回去、或换成远程服务，
#: 仍然“像真客户端那样”等一拍再试，并把次数打进报告（否则“评测变慢”没人知道原因）。
_RATE_LIMIT_RETRIES = 3
_RATE_LIMIT_WAIT_SECONDS = 0.45
#: 这一次评测里被限流（429）拦下的次数，按用例 id 记
_rate_limited_attempts: list[str] = []


async def _ask(
    client: AsyncClient,
    *,
    question: str,
    case_id: str,
    session_id: str | None,
) -> tuple[Any, dict[str, Any] | None, str | None]:
    """发一次提问（带 429 重试），返回 `(response, body, session_id)`。

    `body` 为 `None` 表示这次失败；调用方负责把错误写进结果。
    """
    payload: dict[str, Any] = {"question": question}
    if session_id is not None:
        payload["session_id"] = session_id
    response = None
    for attempt in range(_RATE_LIMIT_RETRIES + 1):
        response = await client.post("/api/v1/chat", json=payload)
        if response.status_code != 429:
            break
        if attempt < _RATE_LIMIT_RETRIES:
            _rate_limited_attempts.append(case_id)
            await asyncio.sleep(_RATE_LIMIT_WAIT_SECONDS)
    if response is None or response.status_code != 200:
        return response, None, session_id
    body = response.json()
    return response, body, body.get("session_id")


async def evaluate_case(
    client: AsyncClient,
    case: dict[str, Any],
    markers: dict[str, str],
    *,
    session_id: str | None = None,
) -> dict[str, Any]:
    """跑一条用例，返回它的原始结果（指标在汇总阶段算）。

    `setup` 是**多轮用例的前置轮**：先用同一个会话问一遍（不计分），
    再问 `question` 并只对最后一轮计分。没有 `setup` 时就是单轮。
    """
    question = case["question"]

    # 多轮：前置轮只为建立会话与上下文；它们的回答不参与指标。
    for setup_question in case.get("setup") or []:
        _, setup_body, session_id = await _ask(
            client, question=setup_question, case_id=case["id"], session_id=session_id
        )
        if setup_body is None:
            return {
                "id": case["id"],
                "ok": False,
                "error": f"前置轮失败：{setup_question[:40]}",
            }

    response, body, session_id = await _ask(
        client, question=question, case_id=case["id"], session_id=session_id
    )
    if body is None:
        status = "无响应" if response is None else response.status_code
        text = "" if response is None else response.text[:200]
        return {"id": case["id"], "ok": False, "error": f"{status} {text}"}

    # 检索层要的是**片段主键**：出参里的 `chunk_id` 就是它（见 `Source.chunk_id`）。
    # 用主键而不是 `chunk_no` 判命中 —— 后者会随切分参数变化，评测集会因此失效。
    retrieved_ids = [source.get("chunk_id") or "" for source in body["sources"]]

    # 关键事实命中：`must_contain` 里的词必须都出现在回答里。
    # 这是"答案对不对"的**粗粒度**替代口径，只报告、不进硬门槛 ——
    # 中文同义改写会让它误伤，不适合当唯一判据；但比"只看引用"多一层。
    required_facts = case.get("must_contain") or []
    missing_facts = [fact for fact in required_facts if fact not in body["answer"]]
    # **只在真的调用对话模型时才算"答案对不对"**：本地抽取式兜底只是把原文摘出来，
    # 不是对问题的回答（它可能只摘到片段开头几行）。把它算成"答错"会冤枉检索层；
    # 把它算成"答对"更糟。默认配置下这一项是 n/a，想看它必须加 `--use-chat-model`。
    answer_ok = (
        (not missing_facts) if (required_facts and body["used_model"]) else None
    )

    return {
        "id": case["id"],
        "category": case["category"],
        "difficulty": case["difficulty"],
        # 无答案问题分两类（见评测集里的 `refusal_kind`）：
        # - `offtopic`：问的东西制度里完全没有（年假、年会）——阈值就该拦住；
        # - `near_miss`：字面高度相关、但条文里没有那一档（"一亿元要董事会批吗"）——
        #   这是**已知无解**的一类：检索分很高，光靠阈值拦不住，要 Agent 层做"答前核对"。
        # 分成两类是因为它们的门槛不一样：混在一起算，加几条难例就能让门禁变红/变绿。
        "refusal_kind": case.get("refusal_kind"),
        "ok": True,
        "question": question,
        "answer": body["answer"],
        "used_model": body["used_model"],
        "reason": body["reason"],
        "top_score": body["top_score"],
        "retrieved": retrieved_ids,
        "session_id": session_id,
        "citation_problems": body["citation_problems"],
        "support_problems": body["support_problems"],
        "support_rate": body["support_rate"],
        "is_refusal": body["answer"].lstrip().startswith(NO_GROUNDING_ANSWER),
        "must_contain": required_facts,
        "missing_facts": missing_facts,
        "answer_ok": answer_ok,
    }


# ---------------------------------------------------------------- 汇总与报告


def summarize(
    results: list[dict[str, Any]], k: int, *, pool_k: int | None = None
) -> dict[str, Any]:
    """把逐条结果汇总成两层指标。

    ============================ 两个容易算错的地方 ============================
    ① **无答案问题的 Recall 是"不适用"而不是 0** ——
       `summarize_retrieval` 会剔除它们并报出剔除条数；
    ② **生成层指标只对"确实调了模型"的用例算** ——
       拒答（未调用模型）时没有引用句，`support_rate` 本来就是 `None`。
       把拒答算进支撑率会**系统性拉低**它，而拒答恰恰是正确行为。
    """
    ok = [row for row in results if row.get("ok")]
    scored = [row for row in ok if row["category"] != "unanswerable"]

    retrieval_pairs = [(row["retrieved"], row["relevant"]) for row in scored]
    retrieval = summarize_retrieval(retrieval_pairs, k=k, pool_k=pool_k)
    # `identifier` 是阶段 7.1 新增的一类：问句里带条款号 / 制度编号 / 精确数字。
    # 单独报它，而不是混进平均值 —— 重排要证明的正是这一类排序变好
    # （混合检索已经让整体 Recall 到顶，混在一起看不出差异）。
    identifier_pairs = [
        (row["retrieved"], row["relevant"])
        for row in scored
        if row["category"] == "identifier"
    ]
    retrieval["identifier"] = {
        "cases_scored": len(identifier_pairs),
        "mrr": mean_reciprocal_rank(identifier_pairs, k=k),
        "top1_accuracy": top1_accuracy(identifier_pairs),
        "recall": mean_or_none(
            [recall_at_k(retrieved, relevant, k) for retrieved, relevant in identifier_pairs]
        ),
    }
    # **门禁口径与新增分桶分开**：`identifier` 与复杂分桶都是刻意加难的，
    # 它们拉低全量 MRR 是预期内的。现有的 `mrr >= 0.90` 是在**旧 47 条**上标定的；
    # 把新分桶混进同一个分母，门禁量的就变成"我们往评测集里塞了多少难例"，
    # 而不是"检索有没有退化"。所以门禁继续看 `legacy`，新分桶单独报。
    legacy_pairs = [
        (row["retrieved"], row["relevant"])
        for row in scored
        if row["category"] in LEGACY_CATEGORIES
    ]
    retrieval["legacy"] = summarize_retrieval(legacy_pairs, k=k, pool_k=pool_k)

    complex_pairs = [
        (row["retrieved"], row["relevant"])
        for row in scored
        if row["category"] in COMPLEX_CATEGORIES
    ]
    retrieval["complex"] = summarize_retrieval(complex_pairs, k=k, pool_k=pool_k)
    retrieval["complex"]["categories"] = list(COMPLEX_CATEGORIES)

    # 每个分类单独一份（报告与保存的 JSON 共用）。"不适用"照旧保留为 None。
    buckets: dict[str, dict[str, Any]] = {}
    for category in REPORT_CATEGORIES:
        rows = [row for row in scored if row["category"] == category]
        if not rows:
            continue
        pairs = [(row["retrieved"], row["relevant"]) for row in rows]
        fact_rows = [row for row in rows if row.get("answer_ok") is not None]
        buckets[category] = {
            "cases_scored": len(rows),
            "recall": mean_or_none(
                [recall_at_k(row["retrieved"], row["relevant"], k) for row in rows]
            ),
            "top1_accuracy": top1_accuracy(pairs),
            "mrr": mean_reciprocal_rank(pairs, k=k),
            "answer_fact_rate": (
                sum(1 for row in fact_rows if row["answer_ok"]) / len(fact_rows)
                if fact_rows
                else None
            ),
        }
    retrieval["buckets"] = buckets

    ndcgs: list[float] = []
    for row in scored:
        gains = {chunk: GAIN_FULL for chunk in row["relevant"]}
        if gains:
            value = ndcg_at_k(row["retrieved"], gains, k)
            if value is not None:
                ndcgs.append(value)

    # 生成层：只在"有引用句"的回答上算支撑率（拒答与整段无引用都不适用）
    support_rates = [
        row["support_rate"] for row in ok if row.get("support_rate") is not None
    ]
    support_counts = {kind: 0 for kind in (KIND_NUMBER, KIND_NEGATION, KIND_DISTANT)}
    for row in ok:
        for problem in row.get("support_problems") or []:
            if problem["kind"] in support_counts:
                support_counts[problem["kind"]] += 1

    integrity_failures = sum(1 for row in ok if row["citation_problems"])

    # 拒答相关的几条
    unanswerable = [row for row in ok if row["category"] == "unanswerable"]
    refusal_correct = sum(1 for row in unanswerable if row["is_refusal"])
    over_refusal = sum(1 for row in scored if row["is_refusal"])

    # **按类分开算**：`offtopic` 是阈值该管住的；`near_miss` 是阈值管不住的
    # （字面高度相关、条文却没有那一档）。混成一个分母，加几条 near_miss
    # 就能把门禁拖红，而这并不是回归 —— 这是评测集变难了。
    def _refusal_rate(kind: str) -> str:
        subset = [row for row in unanswerable if row["refusal_kind"] == kind]
        if not subset:
            return "n/a"
        return f"{sum(1 for row in subset if row['is_refusal'])}/{len(subset)}"

    refusal_offtopic = _refusal_rate("offtopic")
    refusal_near_miss = _refusal_rate("near_miss")

    # ---- 「检索成功但没能回答」的比例（**最容易漏掉的一个指标**）----
    # 只测检索的话会看到"Recall@5 = 1.000"（要的那一片确实被检索到了），
    # 但用户实际拿到的是"制度中没有找到相关规定" —— 因为**阈值判定**把它拦了。
    # 这两个数字同时摆在报告里，才能看清"问题出在检索还是出在阈值"。
    retrieval_won = [
        row for row in scored if set(row["retrieved"][:k]) & set(row["relevant"])
    ]
    grounded = [row for row in retrieval_won if not row["is_refusal"]]

    # 关键事实命中：只对带 `must_contain` 的用例算；拒答算未命中（answer 里没有词）。
    fact_rows = [row for row in ok if row.get("answer_ok") is not None]
    answer_fact_rate = (
        sum(1 for row in fact_rows if row["answer_ok"]) / len(fact_rows)
        if fact_rows
        else None
    )

    return {
        "cases_total": len(results),
        "cases_ok": len(ok),
        "cases_failed": len(results) - len(ok),
        "retrieval": {**retrieval, "ndcg": (sum(ndcgs) / len(ndcgs)) if ndcgs else None},
        "generation": {
            "support_rate_mean": (
                sum(support_rates) / len(support_rates) if support_rates else None
            ),
            "support_rate_scored": len(support_rates),
            "support_problem_counts": support_counts,
            "citation_integrity_failures": integrity_failures,
            "refusal_on_unanswerable": (
                f"{refusal_correct}/{len(unanswerable)}" if unanswerable else "n/a"
            ),
            "refusal_offtopic": refusal_offtopic,
            "refusal_near_miss": refusal_near_miss,
            "over_refusal_on_answerable": over_refusal,
            # 「该找到的找到了，且真的回答了」——**用户体感上的成功率**
            "grounded_rate": (
                len(grounded) / len(retrieval_won) if retrieval_won else None
            ),
            "grounded_scored": len(retrieval_won),
            # 关键事实命中率：**粗粒度答案正确性**，只报告、不进门禁。
            "answer_fact_rate": answer_fact_rate,
            "answer_fact_scored": len(fact_rows),
        },
    }


def print_report(summary: dict[str, Any], results: list[dict[str, Any]], k: int) -> None:
    """打印一张人看得懂的报告（含**分桶**，因为平均值会掩盖"某一类特别差"）。"""
    print()
    print("=" * 74)
    print(f"知识库评测报告（Recall@{k}）")
    # **必须写明是哪个向量空间算的**：哈希与真模型的数字不可比，
    # 一份不注明 embedding 的报告拿去做对比就是错的。
    print(f"embedding：{summary.get('embedding_model', '(未记录)')}")
    print(f"prompt：{summary.get('prompt_version', 'v1')}")
    print("=" * 74)
    retrieval = summary["retrieval"]
    generation = summary["generation"]
    print(f"用例：{summary['cases_ok']}/{summary['cases_total']} 跑通"
          + (f"，{summary['cases_failed']} 条失败" if summary["cases_failed"] else ""))
    print()
    print("【检索层】")
    print(f"  Recall@{k}      : {fmt(retrieval['recall'])}"
          f"   （{retrieval['cases_scored']} 条计入，{retrieval['recall_skipped']} 条不适用）")
    print(f"  Precision@{k}   : {fmt(retrieval['precision'])}")
    print(f"  命中率          : {fmt(retrieval['hit_rate'])}")
    print(f"  Top-1 准确率    : {fmt(retrieval['top1_accuracy'])}")
    print(f"  MRR（全量）     : {fmt(retrieval['mrr'])}")
    print(f"  MRR（旧 47 条，门禁口径）: {fmt(retrieval['legacy']['mrr'])}"
          f"   （{retrieval['legacy']['cases_scored']} 条计入）")
    print(f"  NDCG@{k}        : {fmt(retrieval['ndcg'])}")
    if retrieval.get("recall_pool") is not None:
        print(f"  Recall@{retrieval['pool_k']}（候选池）: {fmt(retrieval['recall_pool'])}"
              f"   —— 目标片段在不在重排候选池里")
    identifier = retrieval.get("identifier") or {}
    if identifier.get("cases_scored"):
        print(f"  identifier 类   : Top-1 {fmt(identifier['top1_accuracy'])}"
              f" / MRR {fmt(identifier['mrr'])}"
              f" / Recall@{k} {fmt(identifier['recall'])}"
              f"   （{identifier['cases_scored']} 条）")
    complex_ = retrieval.get("complex") or {}
    if complex_.get("cases_scored"):
        print(f"  复杂分桶合计   : Top-1 {fmt(complex_['top1_accuracy'])}"
              f" / MRR {fmt(complex_['mrr'])}"
              f" / Recall@{k} {fmt(complex_['recall'])}"
              f"   （{complex_['cases_scored']} 条；多跳/比较/聚合/无标识/多轮/长文档）")
    print()
    print("【生成层】")
    print(f"  引用支撑率均值  : {fmt(generation['support_rate_mean'])}"
          f"   （{generation['support_rate_scored']} 条计入；拒答与整段无引用不计入）")
    print(f"  引用完整性问题  : {generation['citation_integrity_failures']} 条")
    counts = generation["support_problem_counts"]
    print(f"  支撑性问题      : 数字不支撑 {counts[KIND_NUMBER]} / "
          f"否定翻转 {counts[KIND_NEGATION]} / 引用错位 {counts[KIND_DISTANT]}")
    print(f"  无答案问题的拒答: {generation['refusal_on_unanswerable']}"
          f"   （有答案问题误拒答 {generation['over_refusal_on_answerable']} 条）")
    print(f"    ├ 完全无关（门禁看的）: {generation['refusal_offtopic']}")
    print(f"    └ 近义但无档（只报）  : {generation['refusal_near_miss']}"
          f"   —— 阈值拦不住，要 Agent 层核对条文")
    print(f"  **实际回答成功率**: {fmt(generation['grounded_rate'])}"
          f"   （{generation['grounded_scored']} 条检索成功的问题里，真的给出了回答的比例）")
    if generation.get("answer_fact_scored"):
        print(f"  关键事实命中率  : {fmt(generation['answer_fact_rate'])}"
              f"   （{generation['answer_fact_scored']} 条带 must_contain 的用例；"
              f"粗粒度答案检查，只报告）")
    else:
        print("  关键事实命中率  : n/a（本地抽取式兜底不算答案；要看它请加 --use-chat-model）")
    if generation["over_refusal_on_answerable"]:
        print("     ⚠️ 检索到了却拒答 —— 多半是**阈值与 embedding 不匹配**：")
        print("        本地哈希 embedding 对口语化问法只能给出很低的相似度，")
        print("        于是阈值把它拦下了。换真 embedding（bge-m3）后这一项应当明显改善。")
    print()
    print("【分桶：按问题类型】")
    print(
        f"  {'类型':<14}{'条数':>5}{'Recall':>8}{'Top-1':>8}{'MRR':>8}{'事实':>8}{'支撑率':>8}"
    )
    for category in REPORT_CATEGORIES:
        rows = [row for row in results if row.get("ok") and row["category"] == category]
        if not rows:
            continue
        support = mean_or_none(
            [row["support_rate"] for row in rows if row.get("support_rate") is not None]
        )
        if category == "unanswerable":
            print(
                f"  {category:<14}{len(rows):>5}{'n/a':>8}{'n/a':>8}{'n/a':>8}{'n/a':>8}"
                f"{fmt(support):>8}"
            )
            continue
        bucket = (retrieval.get("buckets") or {}).get(category, {})
        print(
            f"  {category:<14}{len(rows):>5}{fmt(bucket.get('recall')):>8}"
            f"{fmt(bucket.get('top1_accuracy')):>8}{fmt(bucket.get('mrr')):>8}"
            f"{fmt(bucket.get('answer_fact_rate')):>8}{fmt(support):>8}"
        )
    print()
    misses = [
        row for row in results
        if row.get("ok") and row["relevant"] and not (set(row["retrieved"][:k]) & set(row["relevant"]))
    ]
    if misses:
        print(f"【未命中 {len(misses)} 条】（这些是改检索的第一批目标）")
        for row in misses:
            print(f"  {row['id']:<6} [{row['category']:<13}] {row['question']}")
            print(f"         期望 {row['relevant']}  实得 {row['retrieved'][:k]}"
                  f"  最高分 {fmt(row['top_score'])}")
    print("=" * 74)


def fmt(value: Any) -> str:
    """把指标格式化成固定宽度（`None` 打 `n/a`，与 0 区分开）。"""
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def mean_or_none(values: list[Any]) -> float | None:
    real = [value for value in values if value is not None]
    return (sum(real) / len(real)) if real else None


# ---------------------------------------------------------------- 主流程


async def run(args: argparse.Namespace) -> int:
    if args.quiet:
        # 关掉应用与 httpx 的 INFO 日志。**必须在 import app 之后、发第一个请求之前**做，
        # 而且只降这两个 logger 的级别（不动 root）——
        # 这样"脚本自己的 print 报告"照旧出来，而每请求一行的访问日志被摘掉。
        import logging

        logging.getLogger("procurement").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)

    # ---- 选 embedding 实现（命令行优先于 .env）----
    # 为什么用命令行而不是只读 .env：**对比实验要在同一次运行里改这一项**，
    # 改 .env 文件再跑容易忘、也说不清"这份报告是哪套配置出的"。
    # 而"这份数字是哪个向量空间算的"必须写在报告里（见 `embedding_model`）。
    settings = get_settings()
    # 阶段 11：Prompt A/B。覆盖只影响本进程；生产默认仍由 prompts.py 的
    # DEFAULT_PROMPT_VERSIONS 决定（当前 v1）。
    if args.prompt_version and not args.use_chat_model:
        print(
            "⚠️ --prompt-version 只对真实对话模型生效；当前未加 --use-chat-model，"
            "本地抽取式兜底不会使用 Prompt，结果不可用于 A/B。"
        )
    if args.prompt_version:
        set_prompt_version_override(args.prompt_version)
    if args.embedding:
        provider = args.embedding
        settings.knowledge_embedding_provider = provider
    else:
        provider = settings.knowledge_embedding_provider
    if args.embedding_model:
        settings.knowledge_embedding_model = args.embedding_model
    if args.min_score is not None:
        settings.knowledge_min_score = args.min_score
    if args.top_k is not None:
        # 只用于"候选池审计"（阶段 7.1）：让接口一次返回 20 条，
        # 才能量 Recall@20。默认不改生产 top_k。
        settings.knowledge_top_k = args.top_k
    # ============================ 门禁的分母必须固定 ============================
    # 把检索范围**缩到本脚本自己灌的 `EVAL-` 语料**上。
    # 不这么做的话，指标会被"库里有几份制度"左右：**实测踩到**过，
    # 把种子制度写细一点（同一话题拆成更多片）就让 MRR 从 0.932 掉到 0.848、
    # Recall@5 丢 1 条 —— 代码一个字没改，检索也没变差，
    # 只是"最近 5 条"里多了几片同主题的种子文档。
    # 评测要量的是"检索 + 提示 + 校验"这条链路的**质量**，
    # 不是"库里有多少内容"，所以分母只算自己这笔账。
    settings.knowledge_source_prefix = SOURCE_PREFIX

    # 注意：**不需要**在这里补 embedding 的服务地址 —— 它有自己的配置项
    # `KNOWLEDGE_EMBEDDING_BASE_URL`，且默认就指向本机 Ollama。
    # （早先这里补过 `knowledge_llm_base_url`，那是 embedding 与对话模型
    #   共用地址时的遗留；现在两者解耦了，那行是死代码。）
    #
    # ============================ 对话模型：默认**与 .env 隔离** ============================
    # **实测踩到（2026-10-14）**：`backend/.env` 配上对话模型之后，这份评测的
    # 拒答率从 3/5 掉到 2/5、引用支撑率从 1.000 掉到 0.895、MRR 从 0.932 变成 0.955 ——
    # 门禁直接红。原因不是检索变差了，而是**评测的行为被本机配置改变了**：
    # 对话模型一配上，Agent 路径就开了（`supports_tools=True`），
    # 于是那些"制度里没有答案"的问题被拿去**查业务数据**，不再回
    # `NO_GROUNDING_ANSWER`，`refusal_rate` 这个指标量的东西就变了。
    #
    # 这是**不可接受的**：评测数字必须只反映"检索 + 提示 + 校验"这条链路，
    # 否则换个机器、换个已装模型，同一份 Golden QA 就得出另一套数字，
    # 既不可复现、也不能横向比较 —— 而门槛是按它定的。
    #
    # 所以默认把三项**清空**（`_chat_model()` 判据是"三项都非空才用远端"），
    # 稳定走 `LocalExtractiveChat`：离线、确定性、只依赖检索。
    # 想看"接上真模型之后是什么样"，显式加 `--use-chat-model`。
    if args.use_chat_model:
        chat_model_note = settings.knowledge_llm_model or "(已配置)"
    else:
        chat_model_note = "local-extractive（离线兜底，已忽略 .env 的对话模型配置）"
        settings.knowledge_llm_provider = "openai"
        settings.knowledge_llm_base_url = None
        settings.knowledge_llm_api_key = None
        settings.knowledge_llm_model = None
    print(f"对话模型：{chat_model_note}")

    # `get_settings` 带缓存，上面改的是那个缓存对象本身；
    # 但边界层每次请求都会再调一次 `get_settings()`，拿到的就是同一个对象 ——
    # 所以改动生效，不需要清缓存。
    print(f"embedding：provider={provider}", end="")
    if provider in {"ollama", "llamacpp"}:
        print(f"  model={settings.knowledge_embedding_model}")
    else:
        print()

    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = data["cases"]
    if args.category:
        cases = [case for case in cases if case["category"] == args.category]
    if args.id:
        cases = [case for case in cases if case["id"] in args.id]
    if not cases:
        print("没有匹配的用例（检查 --category / --id）")
        return 1

    user_id, username = await create_admin()
    transport = ASGITransport(app=app)
    try:
        # **先清上一次的残留**：否则标记会映射到旧文档的片段，指标被污染
        # （实测踩到：污染的 MRR 0.977 vs 真实的 0.879）。见 `purge_previous_evals`。
        stale = await purge_previous_evals()
        if stale:
            print(f"清掉上一次评测残留的 {stale} 份制度文档")

        async with AsyncClient(transport=transport, base_url="http://eval") as client:
            login = await client.post(
                "/api/v1/auth/login", json={"username": username, "password": PASSWORD}
            )
            if login.status_code != 200:
                print(f"登录失败：{login.status_code} {login.text[:200]}")
                return 1

            # 评测是**批处理客户端**：113 条用例连发，最小提问间隔（0.35s）
            # 会让几乎每条都先吃一个 429、再等 0.45s 重试 —— 实测 114 次/轮，
            # 白花 ~50 秒，报告还会被“被限流”刷屏。
            # 这里只关**最小间隔**，**token 上限（成本护栏）不动**；
            # 限流本身仍由集成测试与真实服务守着（`token_quota` 的 429 用例）。
            token_quota.configure(min_interval_seconds=0.0)
            print("评测批次：已关闭最小提问间隔（0.35s）；token 上限不变")

            await upload_documents(client, data["documents"])
            marker_to_chunk = await resolve_markers()
            print(f"制度已入库；解析出 {len(marker_to_chunk)} 个定位标记")

            results: list[dict[str, Any]] = []
            for case in cases:
                # 分桶可以有自己的语料池：长文档用 `EVALX-`，与旧 47/identifier 的
                # `EVAL-` 池隔离。否则"加两篇长制度"会改变旧题的候选池，
                # 把"语料变难"误算成"检索退化"（实测旧 MRR 0.943 → 0.904）。
                settings.knowledge_source_prefix = case.get("source_prefix", SOURCE_PREFIX)
                row = await evaluate_case(client, case, marker_to_chunk)
                if row.get("ok"):
                    relevant: list[str] = []
                    for marker in case.get("markers", []):
                        for chunk_id in marker_to_chunk.get(marker, []):
                            if chunk_id not in relevant:
                                relevant.append(chunk_id)
                    row["relevant"] = relevant
                    missing = [m for m in case.get("markers", []) if m not in marker_to_chunk]
                    if missing:
                        print(f"⚠️ 用例 {case['id']} 的标记没解析到：{missing}")
                results.append(row)
                mark = "✓" if row.get("ok") else "✗"
                print(f"  {mark} {row['id']:<6} {case['question'][:34]}")

            # 只有真的取了 ≥20 条，Recall@20 才是它字面上的意思；
            # 否则（默认 top_k=5）不报这一项，免得把 Recall@5 当成 Recall@20。
            pool_k = args.top_k if args.top_k and args.top_k >= 20 else None
            summary = summarize(results, k=args.k, pool_k=pool_k)
            summary["embedding_model"] = embedding_model_of(results)
            summary["prompt_version"] = select_prompt("grounded_answer").version
            print_report(summary, results, args.k)

            if args.save:
                Path(args.save).write_text(
                    json.dumps(
                        {"summary": summary, "results": results},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                print(f"结果已存：{args.save}")

            if args.compare:
                compare_with_baseline(Path(args.compare), summary)

            if args.gate:
                failures = check_gates(summary)
                print()
                if failures:
                    print("【质量门禁】未通过：")
                    for failure in failures:
                        print(f"  ✗ {failure}")
                    print("  门槛定义见 knowledge_eval.py 的 GATES（含『为什么定这么松』的说明）")
                    return 1
                print("【质量门禁】通过：" + "，".join(
                    f"{name} ≥ {threshold:.2f}" for name, threshold in GATES.items()
                ))
                if _rate_limited_attempts:
                    # **把它打出来**：不说的话，"评测偶尔变慢 / 条数变少"
                    # 就没人知道是接口限流造成的。
                    print(
                        f"  （本次有 {len(_rate_limited_attempts)} 次被接口限流 429 拦下、"
                        f"已等一拍重试：{_rate_limited_attempts[:5]}）"
                    )

            return 0 if summary["cases_failed"] == 0 else 1
    finally:
        await purge(user_id)
        from app.infrastructure.llamacpp_runtime import shutdown_llamacpp_runtime

        await shutdown_llamacpp_runtime()


def embedding_model_of(results: list[dict[str, Any]]) -> str:
    """报告里要写明"这份数字是哪个向量空间算的" —— 否则换模型后无法对比。

    取的是**已配置的实现**的名字（不是硬编码的哈希名）：
    这份报告是"哈希 vs 真模型"对比的证据，写错名字就白跑了。
    """
    # 局部 import：`_embedder` 只在报告阶段用一次，放模块顶部会让
    # "脚本依赖边界层私有函数"这件事看起来像常态（它其实是个例外）。
    from app.boundaries.http.knowledge import _embedder

    return _embedder().name


def compare_with_baseline(path: Path, summary: dict[str, Any]) -> None:
    """与基线对比，**下降就报出来**（这是评测进 CI 的意义）。

    只比"越大越好"的几个指标；`None`（不适用）不参与比较 ——
    把不适用当成 0 会造出假的"下降"。
    """
    if not path.exists():
        print(f"⚠️ 找不到基线：{path}（跳过对比）")
        return
    baseline = json.loads(path.read_text(encoding="utf-8"))["summary"]
    pairs = [
        ("Recall", baseline["retrieval"]["recall"], summary["retrieval"]["recall"]),
        ("MRR", baseline["retrieval"]["mrr"], summary["retrieval"]["mrr"]),
        ("NDCG", baseline["retrieval"]["ndcg"], summary["retrieval"]["ndcg"]),
        (
            "支撑率",
            baseline["generation"]["support_rate_mean"],
            summary["generation"]["support_rate_mean"],
        ),
    ]
    # 阶段 7.1 新增的两项。旧基线没有它们时跳过（`.get` 而不是下标，
    # 否则拿一份 2026-10 的基线做对比会直接 KeyError）。
    old_top1 = baseline["retrieval"].get("top1_accuracy")
    new_top1 = summary["retrieval"].get("top1_accuracy")
    if old_top1 is not None or new_top1 is not None:
        pairs.append(("Top-1", old_top1, new_top1))
    old_identifier = (baseline["retrieval"].get("identifier") or {}).get("mrr")
    new_identifier = (summary["retrieval"].get("identifier") or {}).get("mrr")
    if old_identifier is not None or new_identifier is not None:
        pairs.append(("identifier MRR", old_identifier, new_identifier))
    # 阶段 7 之后补的复杂分桶：旧基线没有这一组时跳过。
    old_complex = (baseline["retrieval"].get("complex") or {}).get("mrr")
    new_complex = (summary["retrieval"].get("complex") or {}).get("mrr")
    if old_complex is not None or new_complex is not None:
        pairs.append(("复杂分桶 MRR", old_complex, new_complex))
    print()
    print("【与基线对比】")
    for name, old, new in pairs:
        if old is None or new is None:
            print(f"  {name:<8} 基线 {fmt(old)} → 现在 {fmt(new)}   （一方不适用，跳过比较）")
            continue
        delta = new - old
        flag = "↓ 下降" if delta < -0.005 else ("↑ 提升" if delta > 0.005 else "持平")
        print(f"  {name:<8} 基线 {fmt(old)} → 现在 {fmt(new)}   {delta:+.3f}  {flag}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="知识库检索与生成评测")
    parser.add_argument("--k", type=int, default=5, help="@K 的 K（默认 5）")
    parser.add_argument(
        "--top-k",
        type=int,
        help="覆盖本次运行的 `KNOWLEDGE_TOP_K`（接口一次返回多少条来源）。"
        "阶段 7.1 的候选池审计用 `--top-k 20` 量 Recall@20；默认不覆盖（5）。",
    )
    parser.add_argument(
        "--category",
        help="只跑某一类（identifier / multi_hop / comparison / aggregation / "
        "no_identifier / follow_up / long_doc / fact / condition / cross_version / "
        "colloquial / unanswerable）",
    )
    parser.add_argument("--id", nargs="*", help="只跑指定用例 id")
    parser.add_argument("--save", help="把结果存成 JSON（可作为下次的基线）")
    parser.add_argument("--compare", help="与基线 JSON 对比，下降就报出来")
    parser.add_argument(
        "--gate",
        action="store_true",
        help="质量门禁模式：任一硬门槛不达标就返回非 0（供回归入口调用）",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="关掉应用 INFO 日志（只留报告）。**回归入口会用这个** —— "
        "否则每请求一行日志会把报告淹掉，失败时看不到真实指标",
    )
    parser.add_argument(
        "--prompt-version",
        choices=["v1", "v2"],
        help="Prompt A/B：用哪一版 system prompt（默认生产默认 v1）。"
        "只在 --use-chat-model 时才有意义；V2 未证明更好前不要改默认",
    )
    parser.add_argument(
        "--embedding",
        choices=["local", "ollama", "llamacpp"],
        help="用哪套 embedding 跑这次评测（默认读 .env 里的 KNOWLEDGE_EMBEDDING_PROVIDER）。"
        "**对比实验要用它**：同一次运行里改这一项，报告里会写明是哪套算的数字",
    )
    parser.add_argument(
        "--embedding-model",
        help="`--embedding ollama` 时用哪个模型（默认读 .env）",
    )
    parser.add_argument(
        "--use-chat-model",
        action="store_true",
        help="**接上 .env 里配的对话模型**再跑（默认不接，固定走离线的抽取式兜底）。"
        "默认不接的理由：配了对话模型就会打开 Agent 路径，"
        '那些"制度里没有答案"的问题会被拿去查业务数据、不再回拒答，'
        "于是 refusal_rate 这个指标量的东西就变了 —— 数字随机器配置变，不可复现也不可比较。"
        "想看真模型下的表现时显式加它，报告里会写明用的是哪个模型",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        help="覆盖『要不要回答』的相似度阈值（默认读 .env）。**标定阈值要用它**："
        "换 embedding 之后分数分布整体变了，阈值必须重新量、不能照旧",
    )
    return parser.parse_args()


# ================================================================ 质量门禁

#: **硬门槛**。低于它就返回非 0，让回归入口红。
#:
#: ============================ 阈值怎么定的（不是拍的）============================
#: 依据是**实测值**，默认配置（真 embedding `quentinz/bge-small-zh-v1.5` + `min_score=0.50`）：
#:
#:     Recall@5 = 1.000   MRR = 0.932 ~ 0.955   NDCG@5 = 0.950 ~ 0.966
#:     实际回答成功率 = 1.000            拒答率 = 3/5
#:
#: ⚠️ **MRR/NDCG 给的是区间，不是单点** —— 这个区间是被实测纠正出来的：
#: 我先量到 0.932 并连跑三次都一致，就把"0.932 是稳定值"写进了注释；
#: 几天后再量变成 0.955（也连跑三次一致）。**两次都是稳定的，但不同**，
#: 说明单点观测会跟着**语料状态**变（评测会清掉自己的残留，但库里还有别的文档）。
#: 所以记录成区间才诚实，也才解释得清为什么门槛要留余量。
#:
#: 门槛取"实测下沿再往下留一段"，而不是等于实测值 ——
#: 等于实测值的话**任何无关改动都会让门禁红**，人就会开始忽略它，
#: 而门禁的价值在于"抓真问题"、不在于"永远绿"。
#:
#: ⚠️ **同一个坑我踩了两次，都记在这里**：
#:  ① 第一版把 MRR 门槛写成 0.90，依据是**被污染的那次 baseline（0.977）**——
#:     当时（哈希）真实值是 0.879，于是门禁一上线就红；
#:  ② 接真 embedding 之后我把门槛提到 0.95，依据是我当时看到的 **MRR 1.000** ——
#:     后来连跑三次才发现不是 1.000，门禁又红了。
#:
#: **两次都是"拿一个没核实的数字去定阈值"**。所以现在的规矩是：
#: 定/改门槛之前，**先连跑三次确认它稳定**，再用它定；**并记区间而不是单点**。
#:
#: ⚠️ `grounded_rate` 与 `refusal_rate` 是在真 embedding 下量出来的。
#: 换回 `--embedding local` 时它们会掉到 0.864 / 0.60（**已知的**哈希局限，不是回归），
#: 那时这两个门槛要一起放宽 —— 见 `docs/AI-评测baseline.md` 的两套数字对比。
GATES: dict[str, float] = {
    "recall": 0.95,        # 该找到的片段有没有进 top-k（实测 1.000）
    "mrr": 0.90,           # **旧 47 条**的第一个正确结果排得够不够前（实测 0.943）。
                           # 20 条 identifier 是阶段 7.1 刻意加难的分桶，单独报、不混进这道门禁 ——
                           # 否则门禁量的是"评测集里塞了多少难例"，不是"检索有没有退化"。
    "grounded_rate": 0.95,  # 检索成功的问题里，真的给出回答的比例（实测 1.000）
    # 无答案问题被正确拒答的比例。**只量 `offtopic` 那一类**（制度里完全没有的东西）——
    # 实测 3/4 = 0.750（U-02 因为分数 0.51 被答了出去）。门槛设在 0.60，留一条余量。
    #
    # 为什么不把 `near_miss` 也算进来：那类是"字面高度相关、条文却没有那一档"
    # （U-05…U-09，实测 0/5）。它的分数本来就在 0.66–0.72 —— 阈值拦不住，
    # 需要"答之前先核对条文里有没有这一档"，那是 Agent 层的活，不是检索阈值能解的。
    # 混进同一个分母只会让门禁随"评测集里塞了几条难例"变红变绿：
    # 加 4 条 near_miss 就从 0.600 掉到 0.333，而系统一处没改。
    # `near_miss` 的数字仍然照报（`refusal_near_miss`），只是**不作为门禁**。
    "refusal_rate": 0.60,
    # 阶段 8：追问的检索 query 改写后，`follow_up` 的 Top-1。
    # 改写前实测 0.200；改写后 10 条全中（1.000）。门槛留 0.70 的余量：
    # 它量的是“上下文有没有接上”，不是要求每个追问都排第一。
    "follow_up_top1": 0.70,
    # 阶段 9：长文档的片段级 Top-1。修完“marker 可跨重叠片”的口径、
    # 补到 11 条后实测 0.909；门槛留 0.70 的余量，避免单条样本把门禁拖红。
    "long_doc_top1": 0.70,
}


def check_gates(summary: dict[str, Any]) -> list[str]:
    """逐项比硬门槛，返回未达标项（空 = 通过）。"""
    retrieval = summary["retrieval"]
    generation = summary["generation"]
    actual: dict[str, float | None] = {
        "recall": retrieval["recall"],
        # 门禁的 MRR 只看**旧 47 条**（`legacy`）。新增的 identifier 分桶
        # 是刻意加难的，混进来会把"评测集变难"误判成"检索退化"；它的门槛
        # 等阶段 7.2 建立基线后再单独定（见 PROGRESS 阶段 7）。
        "mrr": (retrieval.get("legacy") or retrieval)["mrr"],
        "grounded_rate": generation["grounded_rate"],
        "refusal_rate": parse_fraction(generation["refusal_offtopic"]),
        "follow_up_top1": (
            (retrieval.get("buckets") or {}).get("follow_up") or {}
        ).get("top1_accuracy"),
        "long_doc_top1": (
            (retrieval.get("buckets") or {}).get("long_doc") or {}
        ).get("top1_accuracy"),
    }
    failures: list[str] = []
    for name, threshold in GATES.items():
        value = actual[name]
        if value is None:
            # ⚠️ `None` 是"不适用"，**不能当成 0**（那会造出假的失败）。
            # 但它也确实是"这份报告看不出来" —— 所以要单独报出来，不能静默放过。
            failures.append(f"{name} 无法判定（指标不适用）—— 门禁失效，请检查评测集")
            continue
        if value < threshold:
            failures.append(f"{name} = {value:.3f} < 门槛 {threshold:.2f}")
    return failures


def parse_fraction(text: str) -> float | None:
    """把 `"3/5"` 解析成 `0.6`；解析不了返回 `None`（不适用）。"""
    if "/" not in text:
        return None
    left, _, right = text.partition("/")
    try:
        total = int(right)
        return (int(left) / total) if total else None
    except ValueError:
        return None


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
