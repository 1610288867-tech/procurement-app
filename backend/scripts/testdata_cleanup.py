"""统一的**测试数据清理**入口 —— 浏览器自检与页面实测共用这一个脚本。

    cd backend

    # 只清页面实测（scripts/m6-页面实测.mjs）造的数据
    .venv\\Scripts\\python.exe scripts\\testdata_cleanup.py

    # 连浏览器自检（scripts/浏览器自检.mjs）造的一起清（推荐：两个都跑过之后用这个）
    .venv\\Scripts\\python.exe scripts\\testdata_cleanup.py --scope all

    # 只看会删什么，不真删
    .venv\\Scripts\\python.exe scripts\\testdata_cleanup.py --scope all --dry-run

============================ 为什么需要它 ============================
采购申请、品类、部门、账号都**没有删除端点** —— 这是刻意的：

  - `discard` 是把状态置为终态，**不是删除**；
  - 删数据属于运维动作，不该是一个业务接口（否则一个拿到令牌的人就能抹掉台账）。

而两个浏览器脚本**必须造数据**（不造就验不了"界面真的建出了东西""审批链真的画出来了"）。
所以清理单独做成脚本，**判据写死、可以复核、可以空跑**。

============================ 判据（明确前缀，不做模糊匹配）============================
| 对象 | 判据 |
| --- | --- |
| 条目 | `title` 以 `M6 页面实测` 开头（页面实测） |
| 品类 | `code` 以 `TCAT-PAGE-`（页面实测）/ `SELFCHECK-`（浏览器自检）/ `TCAT-`（集成测试兜底）开头 |
| 部门 | `code` 以 `TDEP-`（测试工厂）/ `TAGT-`（`test_api_knowledge.py` 的"Agent 确认用例部门"）开头 |
| 账号 | `username` 以 `t-` 开头（测试工厂用的前缀） |
| 会话 / 消息 / **Agent 运行** | 按"上面这些**要删的账号**"反查（含演示 admin，见 `DEMO_ADMIN_USERNAME`） |
| 预算流水 | 不按前缀认：按"上面这些**要删的预算**"反查（M7 起预算行不能带着流水被删） |

**保留**：种子数据（`CAT-OFFICE` / `CAT-IT` / `ADM` / `PUR` / `FIN` / …）、
手工数据、以及任何不符合上述前缀的记录。

============================ 它清不掉什么（已知边界）============================
**用种子品类建的申请清不掉**，而且这是刻意的：

  - 申请是按"品类前缀"或"标题前缀 `M6 页面实测`"选的；
  - 手工/演示建的申请通常用**种子品类**（`CAT-OFFICE` 等），标题也不是测试前缀，
    所以它**不在删除范围内** —— 这是**保护**，不是遗漏。

想清掉这类数据只有两条路：① 在界面上用「丢弃」（那是状态终态，不是删除）；
② 明确指定 id 删（属于运维动作，别写进自动化脚本）。

删完会**回查并打印残留条数**，非 0 时退出码为 1（便于接进流水线）。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from pathlib import Path

# ============================ 往终端打印,先钉住编码（`AGENTS.md` 6.0）============================
# 本脚本会用 `✅` / `❌` 做结果标记,而 Windows 上 Python 的 stdout 默认按控制台代码页编码。
# 输出被**重定向到文件**时（回归入口就是这么调它的）会直接 `UnicodeEncodeError`,
# 而那一步恰好是"清理是否干净"的唯一输出 —— 崩在这里看起来像"清理失败"。
# `errors="replace"` 兜住最差的终端：显示成问号,但**不中断**。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, ".")

from sqlalchemy import String, and_, cast, delete, func, or_, select, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionFactory, engine  # noqa: E402
from app.infrastructure.object_store import LocalObjectStore  # noqa: E402
from app.infrastructure.records.agent_run import AgentRunRecord  # noqa: E402
from app.infrastructure.records.agent_task import (  # noqa: E402
    AgentTaskEventRecord,
    AgentTaskRecord,
)
from app.infrastructure.records.approval import (  # noqa: E402
    ApprovalFlowRecord,
    ApprovalTaskRecord,
)
from app.infrastructure.records.attachment import AttachmentRecord  # noqa: E402
from app.infrastructure.records.audit import (  # noqa: E402
    AuditLogRecord,
    DeniedAttemptRecord,
)
from app.infrastructure.records.auth import UserRecord  # noqa: E402
from app.infrastructure.records.catalog import (  # noqa: E402
    BudgetRecord,
    BudgetTransactionRecord,
    DepartmentRecord,
    PurchaseCategoryRecord,
    SupplierRecord,
)
from app.infrastructure.records.clause import ClauseRecord  # noqa: E402
from app.infrastructure.records.fulfillment import PurchaseOrderRecord  # noqa: E402
from app.infrastructure.records.invoice import InvoiceRecord  # noqa: E402
from app.infrastructure.records.knowledge import (  # noqa: E402
    ChatFeedbackRecord,
    ChatMessageRecord,
    ChatSessionRecord,
    KnowledgeChunkRecord,
    KnowledgeDocRecord,
)
from app.infrastructure.records.outbox import (  # noqa: E402
    EventDeliveryRecord,
    EventOutboxRecord,
)
from app.infrastructure.records.purchase import (  # noqa: E402
    IdempotencyRecord,
    PurchaseItemRecord,
    PurchaseRequestRecord,
    RequestEventRecord,
)
from app.infrastructure.records.sourcing import (  # noqa: E402
    QuotationRecord,
)

#: 页面实测（m6-页面实测.mjs）造的数据
PAGE_TITLE_PREFIX = "M6 页面实测%"
PAGE_CATEGORY_PREFIX = "TCAT-PAGE-%"

#: 浏览器自检（浏览器自检.mjs）造的数据
SELFCHECK_CATEGORY_PREFIX = "SELFCHECK-%"
SELFCHECK_TITLE_PREFIX = "SELFCHECK-%"

#: M11 页面实测（m11-知识库实测.mjs）与集成测试造的制度文档。
#: **按 `source_key` 前缀认**，不按标题：标题是人写的（可能重名），
#: 而 `source_key` 是脚本自己拼的唯一标识。
KNOWLEDGE_SOURCE_PREFIXES = ("M11PAGE-%", "M11TEST-%", "PROBE%")

#: 集成测试的兜底前缀（正常情况下测试自己会清，这里防漏）
TEST_CATEGORY_PREFIX = "TCAT-%"
#: 部门有两个来源，**两个都要认**：
#:   · `TDEP-` 测试工厂（`tests/conftest.py` 之类）；
#:   · `TAGT-` `tests/test_api_knowledge.py` 造的"Agent 确认用例部门"。
#: 只认前者的话后者会一直攒着（实测攒到 33 个，部门下拉框里全是噪声），
#: 而且它们**每次跑集成测试都会新造一个**。
TEST_DEPARTMENT_PREFIXES = ("TDEP-%", "TAGT-%")
TEST_USERNAME_PREFIX = "t-%"

#: 2026-12-14 用户确认的历史测试主数据口径。这些都是显式前缀；
#: `CAT-` / `DEMO-` / `ADM-*` / `FIN` / `PUR` 等种子演示对象不会命中。
HISTORICAL_CATEGORY_PREFIXES = ("t-CAT-", "PERFCAT-")
HISTORICAL_DEPARTMENT_PREFIXES = (
    "t-DEPT-",
    "t-DEPT2-",
    "PERF-",
    "t-OWN-",
)

#: 旧窄口径测试供应商：2026-12-12 验收记录中的 8 个
#: （7 个同行 + 1 个中标）。`SP-*` 绩效供应商是新宽口径，只列名复核，不清。
NARROW_SUPPLIER_CODE_PREFIX = "PEER-"
NARROW_SUPPLIER_NAME_MARKER = "中标供应商"

#: 42 张试点申请是历史验收证据，本轮用户明确要求保留。
PILOT_REQUEST_TITLE_PREFIX = "试点写操作验证-测试数据%"

#: `chat_feedback` 迁移的 NOT VALID 外键；清完孤立行后立即完成校验。
CHAT_FEEDBACK_CONSTRAINTS = (
    "fk_chat_feedback_message_id_chat_messages",
    "fk_chat_feedback_user_id_users",
)

#: **演示用的系统管理员账号名**。
#:
#: 为什么要单列它：脚本与集成测试大量用 `admin` 提问（M11 的问答要一个登录账号），
#: 于是会话与消息挂在 admin 名下积起来（实测跑几轮攒了 14 个）。
#: 它既不是 `t-%` 测试账号、也没法按 `source_key` 前缀认 ——
#: 所以这里**按账号名清**：演示库里 admin 的聊天记录一定是测试/演示留下的，
#: 而真要有"管理员在用"的场合，这个清理脚本本来就不该在那台机器上跑。
#: 只清**聊天**（会话 / 消息），不动 admin 账号与它建的其它数据。
DEMO_ADMIN_USERNAME = "admin"


def is_historical_test_category(code: str, _name: str | None = None) -> bool:
    """只认用户确认的历史品类前缀；种子/演示编码全部不命中。"""
    return code.startswith(HISTORICAL_CATEGORY_PREFIXES)


def is_historical_test_department(code: str, _name: str | None = None) -> bool:
    """只认历史测试部门前缀；`ADM/DEMO/FIN/PUR` 等种子演示对象不命中。"""
    return code.startswith(HISTORICAL_DEPARTMENT_PREFIXES)


def is_old_narrow_test_supplier(code: str, name: str | None = None) -> bool:
    """旧窄口径 = `PEER-*` 同行 + 名称里带完整“中标供应商”的测试行。"""
    return code.startswith(NARROW_SUPPLIER_CODE_PREFIX) or (
        NARROW_SUPPLIER_NAME_MARKER in (name or "")
    )


async def _historical_category_residual(
    session: AsyncSession, protected_category_ids: set[object]
) -> int:
    """回查历史品类残留；为保留试点而保护的品类不算失败。"""
    statement = select(func.count()).select_from(PurchaseCategoryRecord).where(
        or_(
            *[
                PurchaseCategoryRecord.code.like(f"{prefix}%")
                for prefix in HISTORICAL_CATEGORY_PREFIXES
            ]
        )
    )
    if protected_category_ids:
        statement = statement.where(
            PurchaseCategoryRecord.id.not_in(list(protected_category_ids))
        )
    return int((await session.execute(statement)).scalar_one())


async def _registered_keys(session: AsyncSession) -> set[str]:
    """库里所有**在册**的 `storage_key`：附件 + 知识库文档。

    两组都要算，因为它们**共用同一个 `uploads/` 根目录**：

      · 附件（M9）：软删除的也要算"在册"—— 附件是审计证据，删除只是打标记，
        磁盘上那份必须留着，否则"当时到底附了什么"就真查不出来了；
      · 制度文档原文（M11）：`knowledge_docs.storage_key`。漏了它
        就会把制度原文当成孤儿文件删掉（库里有行、文件没了）。
    """
    attachment_rows = await session.scalars(select(AttachmentRecord.storage_key))
    doc_rows = await session.scalars(select(KnowledgeDocRecord.storage_key))
    return {key for key in (*attachment_rows.all(), *doc_rows.all()) if key}


def _list_orphan_files(registered: set[str]) -> list[Path]:
    """磁盘上**没有数据库记录指向**的附件文件（M9）。

    判据是"库里有没有这条键"，不是文件名前缀 —— 磁盘上的名字是 UUID，
    本来就认不出测试数据（见 `infrastructure/object_store.py` 的说明）。

    ⚠️ `registered` 必须**同时包含附件与知识库文档的 `storage_key`**：
    两者落在同一个 `uploads/` 根目录下（M11 沿用 M9 的对象存储）。
    只登记附件的话，**制度文档的原文会被当成孤儿文件删掉** ——
    而 `knowledge_docs` 那一行还在，表现为"库里说有这份制度、文件却没了"，
    等到要重新切分或人工核对时才发现（子代理实测撞到过这个组合）。
    """
    root = Path(get_settings().upload_dir)
    if not root.exists():
        return []
    orphans: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        # 真实路径是 `<父目录>/<32 位键><后缀>`，storage_key 是 `<前两位>/<全长键>`
        key = f"{path.parent.name}{path.name}"
        if path.parent.name and key not in registered:
            orphans.append(path)
    return orphans


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="清理浏览器自检 / 页面实测留下的测试数据",
    )
    parser.add_argument(
        "--scope",
        choices=["page", "all"],
        default="page",
        help="page = 只清页面实测（默认）；all = 连浏览器自检与集成测试残留一起清",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出会删什么，不真删",
    )
    parser.add_argument(
        "--knowledge-prefix",
        metavar="PFX",
        help=(
            "**只**删 source_key 以 PFX 开头的制度文档（含片段与落盘原文），不动别的。"
            "给 `m11-知识库实测.mjs` 这种'只清自己那批'的场景用；"
            "不给就是常规的全量/页面清理。"
        ),
    )
    return parser.parse_args()


async def _cleanup_knowledge_prefix(prefix: str, dry_run: bool) -> int:
    """只清 `source_key` 以 `prefix` 开头的制度文档。

    ============================ 为什么需要这个窄口径 ============================
    `scripts\\m11-知识库实测.mjs` 每跑一次上传一份 `M11PAGE-*` 制度。它**没有删除接口**
    （制度是追加版本、删除属于运维动作），所以只能靠清理脚本收尾。
    而一旦它自己**失败**，后面的第 14 步全量清理不会跑 —— 那份文档就留在库里，
    下一轮检索的排序被它影响（实测：答案引用的是上一轮那份，相似度 0.67）。

    用全量 `--scope all` 也能清掉，但它会连浏览器自检的残留、测试账号的会话一起删。
    单独跑这个实测脚本时那是**越界**的（"我只想清自己的东西"）。
    所以这里给一个只认一个前缀的入口。
    """
    async with SessionFactory() as session:
        pattern = f"{prefix}%"
        rows = (
            await session.scalars(
                select(KnowledgeDocRecord).where(KnowledgeDocRecord.source_key.like(pattern))
            )
        ).all()
        doc_ids = [row.id for row in rows]
        keys = [row.storage_key for row in rows if row.storage_key]
        print(f"前缀={prefix}{'（空跑）' if dry_run else ''}  匹配到制度文档 {len(doc_ids)} 份")
        for row in rows:
            print(f"    {row.source_key} v{row.version} {row.status}")
        if dry_run:
            return 0

        counts: dict[str, int] = {}
        # H-002：上传/重试审计的目标是文档 UUID、没有 code 可认，按快照里的
        # `source_key` 认同一前缀。放在 `doc_ids` 判空**之前**：文档可能已经被
        # 上一步删掉，而审计行还在（审计只追加，不会自己消失）。
        counts["审计"] = (
            await session.execute(
                delete(AuditLogRecord).where(
                    AuditLogRecord.after["source_key"].astext.like(pattern)
                )
            )
        ).rowcount or 0
        if doc_ids:
            counts["片段"] = (
                await session.execute(
                    delete(KnowledgeChunkRecord).where(
                        KnowledgeChunkRecord.doc_id.in_(doc_ids)
                    )
                )
            ).rowcount or 0
            counts["文档"] = (
                await session.execute(
                    delete(KnowledgeDocRecord).where(KnowledgeDocRecord.id.in_(doc_ids))
                )
            ).rowcount or 0
        # 引用这些片段的条款不会被挡住：`clauses.source_chunk_id` 是 SET NULL
        await session.commit()
        print(
            f"  已删除：{{'片段': {counts.get('片段', 0)}, "
            f"'文档': {counts.get('文档', 0)}, '审计': {counts['审计']}}}"
        )

        removed = 0
        # 落盘原文交给**对象存储的 `delete()`**，不在脚本里重算路径。
        # ⚠️ 这里踩过一次：我按 `key[:2]/key[2:]` 拼路径，而真实约定是
        # `<hex前两位>/<完整32位hex><后缀>` —— 于是一个文件都没删掉，却打印
        # "已删除落盘原文：0 个"，看起来像"本来就没有"。映射只该有一处。
        store = LocalObjectStore(Path(get_settings().upload_dir))
        for key in keys:
            try:
                removed += 1 if store.delete(key) else 0
            except (ValueError, OSError):
                # key 形状不合法或文件已不在：都不该让清理中断
                continue
        print(f"  已删除落盘原文：{removed} 个")
        return 0


async def _cleanup_test_audit(session: AsyncSession, *, dry_run: bool) -> int:
    """清掉"目标明显是测试数据"的审计行。

    审计是**只追加**的，正常业务不该删。这里删的只是测试/自检造出来的动作：
    品类 `TCAT-` / `SELFCHECK-`、部门 `TDEP-`、供应商 `TSUP-`、账号 `t-`。
    演示数据 `DEMO-` 与真实管理动作一条不动。
    """
    filters = [
        AuditLogRecord.after["code"].astext.like("TCAT-%"),
        AuditLogRecord.after["code"].astext.like("SELFCHECK-%"),
        AuditLogRecord.after["code"].astext.like("TDEP-%"),
        AuditLogRecord.after["code"].astext.like("TSUP-%"),
        AuditLogRecord.after["code"].astext.like("t-CAT-%"),
        AuditLogRecord.after["code"].astext.like("PERFCAT-%"),
        AuditLogRecord.after["code"].astext.like("t-DEPT-%"),
        AuditLogRecord.after["code"].astext.like("t-DEPT2-%"),
        AuditLogRecord.after["code"].astext.like("PERF-%"),
        AuditLogRecord.after["code"].astext.like("t-OWN-%"),
        AuditLogRecord.after["code"].astext.like("PEER-%"),
        AuditLogRecord.after["name"].astext.like("%中标供应商%"),
        AuditLogRecord.after["username"].astext.like("t-%"),
        # H-002：知识库上传/重试审计的目标是文档 UUID、没有 code 可认，
        # 用快照里的 `source_key` 认测试语料（与 `KNOWLEDGE_SOURCE_PREFIXES` 同一口径）。
        # `EVAL%` 池由 `knowledge_eval.py` 自己清，不在这里重复。
        *[
            AuditLogRecord.after["source_key"].astext.like(prefix)
            for prefix in KNOWLEDGE_SOURCE_PREFIXES
        ],
        # 预算审计的 target 是 UUID，没有 code 可认；用"目标预算已不存在"判孤儿。
        # 演示预算还在 → 它的审计保留。
        (
            (AuditLogRecord.target_type == "budget")
            & AuditLogRecord.target_id.not_in(
                select(cast(BudgetRecord.id, String))
            )
        ),
    ]
    count = int(
        (
            await session.scalars(
                select(func.count()).select_from(AuditLogRecord).where(or_(*filters))
            )
        ).one()
    )
    if count and not dry_run:
        await session.execute(delete(AuditLogRecord).where(or_(*filters)))
    return count


async def _run(scope: str, dry_run: bool, knowledge_prefix: str | None = None) -> int:
    if knowledge_prefix:
        return await _cleanup_knowledge_prefix(knowledge_prefix, dry_run)

    category_prefixes = [PAGE_CATEGORY_PREFIX]
    if scope == "all":
        category_prefixes += [SELFCHECK_CATEGORY_PREFIX, TEST_CATEGORY_PREFIX]
    historical_patterns = scope == "all"

    async with SessionFactory() as session:
        # ---- 选定要删的对象 ----
        category_rows = (
            await session.execute(
                select(PurchaseCategoryRecord.id, PurchaseCategoryRecord.code)
                .where(
                    or_(
                        *[
                            PurchaseCategoryRecord.code.like(prefix)
                            for prefix in category_prefixes
                        ]
                    )
                )
            )
        ).all()
        if historical_patterns:
            extra_categories = (
                await session.execute(
                    select(PurchaseCategoryRecord.id, PurchaseCategoryRecord.code)
                )
            ).all()
            category_rows.extend(
                row
                for row in extra_categories
                if is_historical_test_category(str(row.code))
                and not any(row.id == existing.id for existing in category_rows)
            )
        category_ids = [row.id for row in category_rows]

        department_rows = (
            list(
                (
                    await session.execute(
                        select(DepartmentRecord.id, DepartmentRecord.code).where(
                            or_(
                                *[
                                    DepartmentRecord.code.like(prefix)
                                    for prefix in TEST_DEPARTMENT_PREFIXES
                                ]
                            )
                        )
                    )
                ).all()
            )
            if scope == "all"
            else []
        )
        if historical_patterns:
            extra_departments = (
                await session.execute(select(DepartmentRecord.id, DepartmentRecord.code))
            ).all()
            department_rows.extend(
                row
                for row in extra_departments
                if is_historical_test_department(str(row.code))
                and not any(row.id == existing.id for existing in department_rows)
            )
        department_ids = [row.id for row in department_rows]

        supplier_rows = (
            list(
                (
                    await session.execute(
                        select(SupplierRecord.id, SupplierRecord.code, SupplierRecord.name)
                    )
                ).all()
            )
            if historical_patterns
            else []
        )
        supplier_ids = [
            row.id
            for row in supplier_rows
            if is_old_narrow_test_supplier(str(row.code), row.name)
        ]
        username_pattern = TEST_USERNAME_PREFIX if scope == "all" else "t-never-match-%"

        request_ids = list(
            (
                await session.scalars(
                    select(PurchaseRequestRecord.id).where(
                        or_(
                            PurchaseRequestRecord.title.like(PAGE_TITLE_PREFIX),
                            PurchaseRequestRecord.title.like(SELFCHECK_TITLE_PREFIX),
                            and_(
                                PurchaseRequestRecord.category_id.in_(
                                    category_ids or [None]
                                ),
                                ~PurchaseRequestRecord.title.like(
                                    PILOT_REQUEST_TITLE_PREFIX
                                ),
                            ),
                        )
                    )
                )
            ).all()
        )
        user_ids = list(
            (
                await session.scalars(
                    select(UserRecord.id).where(UserRecord.username.like(username_pattern))
                )
            ).all()
        )
        # 会话 / Agent 运行的清理范围 = 测试账号 ∪ 演示 admin。
        # 后者见 `DEMO_ADMIN_USERNAME` 的说明：脚本与集成测试都用 admin 提问，
        # 不按账号名清的话它们会一直攒着（实测几轮攒了 14 个）。
        #
        # ⚠️ 这一段**必须放在汇总行之前**：空跑时要能把"会删多少次运行"报出来，
        # 否则"删了但没报"的清理是没法核对的。
        chat_user_ids = list(
            (
                await session.scalars(
                    select(UserRecord.id).where(
                        or_(
                            UserRecord.id.in_(user_ids or [None]),
                            UserRecord.username == DEMO_ADMIN_USERNAME,
                        )
                    )
                )
            ).all()
        )
        # Agent 运行记录（M12++）的判据：**归属账号**或**挂在那批会话上**，两者取并集。
        # 只按会话反查会漏掉"会话已删、运行还挂着 actor"的残行（那正是删账号时
        # 被 `agent_runs.actor_id` 的 RESTRICT 挡住的原因，实测撞到过）。
        agent_run_filter = or_(
            AgentRunRecord.actor_id.in_(user_ids or [None]),
            AgentRunRecord.session_id.in_(
                select(ChatSessionRecord.id).where(
                    ChatSessionRecord.user_id.in_(chat_user_ids or [None])
                )
            ),
        )
        agent_run_count = (
            await session.execute(
                select(func.count()).select_from(AgentRunRecord).where(agent_run_filter)
            )
        ).scalar_one()
        # 知识库文档（M11）：**在这里查**（而不是在后面删的那一段里），
        # 因为它要出现在下面的汇总行里，而空跑分支也会用到这个数 ——
        # 差值一多就会变成"删了但没报"，那种清理是没法核对的。
        knowledge_doc_ids = list(
            (
                await session.scalars(
                    select(KnowledgeDocRecord.id).where(
                        or_(
                            *[
                                KnowledgeDocRecord.source_key.like(pattern)
                                for pattern in KNOWLEDGE_SOURCE_PREFIXES
                            ]
                        )
                    )
                )
            ).all()
        )
        # 试点申请永远优先保留：如果它挂在本轮候选主数据上，就把对应主数据
        # 从“本轮可删集合”中退出来，宁可留候选，也不删用户要求保留的证据。
        pilot_rows = (
            (
                await session.execute(
                    select(
                        PurchaseRequestRecord.category_id,
                        PurchaseRequestRecord.department_id,
                    ).where(PurchaseRequestRecord.title.like(PILOT_REQUEST_TITLE_PREFIX))
                )
            ).all()
            if historical_patterns
            else []
        )
        protected_category_ids = {row.category_id for row in pilot_rows if row.category_id}
        protected_department_ids = {
            row.department_id for row in pilot_rows if row.department_id
        }
        category_ids = [
            item for item in category_ids if item not in protected_category_ids
        ]
        department_ids = [
            item for item in department_ids if item not in protected_department_ids
        ]
        supplier_reference_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(QuotationRecord).where(
                        QuotationRecord.supplier_id.in_(supplier_ids or [None])
                    )
                )
            ).scalar_one()
        ) + int(
            (
                await session.execute(
                    select(func.count()).select_from(PurchaseOrderRecord).where(
                        PurchaseOrderRecord.supplier_id.in_(supplier_ids or [None])
                    )
                )
            ).scalar_one()
        ) + int(
            (
                await session.execute(
                    select(func.count()).select_from(InvoiceRecord).where(
                        InvoiceRecord.supplier_id.in_(supplier_ids or [None])
                    )
                )
            ).scalar_one()
        )
        orphan_feedback_ids = list(
                await session.scalars(
                    select(ChatFeedbackRecord.id)
                    .outerjoin(
                        ChatMessageRecord,
                        ChatMessageRecord.id == ChatFeedbackRecord.message_id,
                    )
                    .outerjoin(UserRecord, UserRecord.id == ChatFeedbackRecord.user_id)
                    .where(
                        or_(
                            ChatMessageRecord.id.is_(None),
                            UserRecord.id.is_(None),
                        )
                    )
            )
        ) if historical_patterns else []
        pilot_count = (
            (
                await session.execute(
                    select(func.count())
                    .select_from(PurchaseRequestRecord)
                    .where(PurchaseRequestRecord.title.like(PILOT_REQUEST_TITLE_PREFIX))
                )
            ).scalar_one()
            if historical_patterns
            else 0
        )

        print(f"范围={scope}{'（空跑）' if dry_run else ''}")
        print(
            f"  匹配到：品类 {len(category_ids)} / 部门 {len(department_ids)} / "
            f"账号 {len(user_ids)} / 申请 {len(request_ids)} / 制度文档 {len(knowledge_doc_ids)}"
            f" / Agent 运行 {agent_run_count}"
        )
        if historical_patterns:
            print(
                f"  历史扩展：供应商 {len(supplier_ids)}（旧窄口径） / "
                f"孤立反馈 {len(orphan_feedback_ids)} / "
                f"试点保留 {pilot_count} 张"
            )
        if dry_run:
            names = list(
                (
                    await session.scalars(
                        select(PurchaseCategoryRecord.code).where(
                            PurchaseCategoryRecord.id.in_(category_ids or [None])
                        ).limit(5)
                    )
                ).all()
            )
            for name in names:
                print(f"    会删品类：{name}")
            if len(category_ids) > len(names):
                print(f"    会删品类：…（共 {len(category_ids)} 个）")
            category_budget_count = (
                await session.execute(
                    select(func.count()).select_from(BudgetRecord).where(
                        BudgetRecord.category_id.in_(category_ids or [None])
                    )
                )
            ).scalar_one()
            category_request_count = (
                await session.execute(
                    select(func.count()).select_from(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.category_id.in_(category_ids or [None]),
                        ~PurchaseRequestRecord.title.like(PILOT_REQUEST_TITLE_PREFIX),
                    )
                )
            ).scalar_one()
            department_budget_count = (
                await session.execute(
                    select(func.count()).select_from(BudgetRecord).where(
                        BudgetRecord.department_id.in_(department_ids or [None])
                    )
                )
            ).scalar_one()
            department_user_count = (
                await session.execute(
                    select(func.count()).select_from(UserRecord).where(
                        UserRecord.username.like(TEST_USERNAME_PREFIX),
                        UserRecord.department_id.in_(department_ids or [None]),
                    )
                )
            ).scalar_one()
            print(
                f"    关联核对：品类预算 {category_budget_count} / "
                f"品类申请 {category_request_count} / "
                f"部门预算 {department_budget_count} / "
                f"部门测试账号 {department_user_count}"
            )
            request_titles = list(
                (
                    await session.scalars(
                        select(PurchaseRequestRecord.title).where(
                            PurchaseRequestRecord.id.in_(request_ids or [None])
                        )
                    )
                ).all()
            )
            if request_titles:
                print(f"    会删申请：{', '.join(request_titles[:5])}")
            if department_ids:
                doomed_codes = list(
                    (
                        await session.scalars(
                            select(DepartmentRecord.code)
                            .where(DepartmentRecord.id.in_(department_ids))
                            .order_by(DepartmentRecord.code)
                            .limit(5)
                        )
                    ).all()
                )
                more = "" if len(department_ids) <= 5 else f" …（共 {len(department_ids)} 个）"
                print(f"    会删部门：{', '.join(doomed_codes)}{more}")
            print(f"    会删 Agent 运行：{agent_run_count} 条")
            if historical_patterns:
                supplier_codes = [
                    row.code
                    for row in supplier_rows
                    if row.id in supplier_ids
                ]
                print(f"    会删供应商：{', '.join(supplier_codes)}")
                review_suppliers = [
                    f"{row.code} / {row.name}"
                    for row in supplier_rows
                    if row.id not in supplier_ids
                ]
                print(
                    "    供应商复核（不删）："
                    + (", ".join(review_suppliers) if review_suppliers else "无")
                )
                print(f"    会删孤立反馈：{len(orphan_feedback_ids)} 条")
                if supplier_reference_count:
                    print(
                        f"    ❌ 旧窄口径供应商仍有引用 {supplier_reference_count} 条，"
                        "本轮不得删除"
                    )
            audit_removed = await _cleanup_test_audit(session, dry_run=True)
            print(f"    会删测试审计：{audit_removed} 条")
            dry_orphans = _list_orphan_files(await _registered_keys(session))
            print(f"    会删孤儿附件文件：{len(dry_orphans)} 个")
            return 0

        counts: dict[str, int] = {}

        if supplier_reference_count:
            print(
                f"  ❌ 中止：旧窄口径供应商仍有 {supplier_reference_count} 条报价/订单/发票引用。"
                "已回滚计划，未删除任何数据。"
            )
            return 1

        # ---- ① 申请及其从属数据（先删引用方，避免外键挡住）----
        if request_ids:
            for label, model in (
                ("审批任务", ApprovalTaskRecord),
                ("审批流", ApprovalFlowRecord),
                ("事件", RequestEventRecord),
                ("明细", PurchaseItemRecord),
            ):
                counts[label] = (
                    await session.execute(
                        delete(model).where(model.request_id.in_(request_ids))
                    )
                ).rowcount or 0
            counts["申请"] = (
                await session.execute(
                    delete(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.id.in_(request_ids)
                    )
                )
            ).rowcount or 0

        # ---- ②a0 条款（A′）：**必须在删制度文档与账号之前** ----
        # 两条外键性质不同，缺一条处置就会出错：
        #   · `clauses.confirmed_by` 是 **RESTRICT** —— 不显式删，删测试账号会被挡住，
        #     而报错指向 clauses，与"我在清账号"这件事看起来很遥远；
        #   · `clauses.source_chunk_id` 是 **SET NULL** —— 只靠它的话，制度文档删了
        #     条款还在，出处变成空指针，而覆盖矩阵**仍会把它当生效条款去比对**（静默算错）。
        # 判据取并集：**出处那份制度要删** 或 **确认人是待删账号**。
        clause_filter = or_(
            ClauseRecord.source_doc_id.in_(knowledge_doc_ids or [None]),
            ClauseRecord.confirmed_by.in_(user_ids or [None]),
        )
        counts["条款"] = (
            await session.execute(delete(ClauseRecord).where(clause_filter))
        ).rowcount or 0

        # ---- ②a 知识库与问答（M11）与 Agent 运行（M12++）----
        # 顺序由外键决定，**不能调**：
        #   消息 → 会话（`chat_sessions.user_id` 是 RESTRICT，会话不清掉就删不了账号）；
        #   **Agent 运行 → 会话**（`agent_runs.session_id` 是 CASCADE，但显式删一次
        #   让"清了多少次运行"可核对；而 `agent_runs.actor_id` 是 **RESTRICT** ——
        #   漏了它，删测试账号会被外键挡住，表现为"账号删不掉、也不报错原因"）；
        #   片段 → 文档（片段是 CASCADE，同样显式删一次让条数可核对）。
        # 范围（`chat_user_ids` / `agent_run_filter`）在**汇总行之前**就按好了，
        # 见那里的说明。
        counts["Agent 运行"] = (
            await session.execute(delete(AgentRunRecord).where(agent_run_filter))
        ).rowcount or 0
        doomed_session_ids = select(ChatSessionRecord.id).where(
            ChatSessionRecord.user_id.in_(chat_user_ids or [None])
        )
        counts["聊天消息"] = (
            await session.execute(
                delete(ChatMessageRecord).where(
                    ChatMessageRecord.session_id.in_(doomed_session_ids)
                )
            )
        ).rowcount or 0
        counts["会话"] = (
            await session.execute(
                delete(ChatSessionRecord).where(
                    ChatSessionRecord.user_id.in_(chat_user_ids or [None])
                )
            )
        ).rowcount or 0
        counts["制度片段"] = (
            await session.execute(
                delete(KnowledgeChunkRecord).where(
                    KnowledgeChunkRecord.doc_id.in_(knowledge_doc_ids or [None])
                )
            )
        ).rowcount or 0
        counts["制度文档"] = (
            await session.execute(
                delete(KnowledgeDocRecord).where(
                    KnowledgeDocRecord.id.in_(knowledge_doc_ids or [None])
                )
            )
        ).rowcount or 0

        # ---- ② 账号：先清引用它的表，再删账号本身 ----
        if user_ids:
            counts["幂等记录"] = (
                await session.execute(
                    delete(IdempotencyRecord).where(
                        IdempotencyRecord.actor_id.in_(user_ids)
                    )
                )
            ).rowcount or 0
            counts["事件(actor)"] = (
                await session.execute(
                    delete(RequestEventRecord).where(
                        RequestEventRecord.actor_id.in_(user_ids)
                    )
                )
            ).rowcount or 0
            counts["审批任务(决定人)"] = (
                await session.execute(
                    delete(ApprovalTaskRecord).where(
                        or_(
                            ApprovalTaskRecord.decided_by.in_(user_ids),
                            ApprovalTaskRecord.assignee_id.in_(user_ids),
                        )
                    )
                )
            ).rowcount or 0
            # 2026-12-22（批次 4）：补 12-16 之后新增的三张 **RESTRICT** 引用表 ——
            # 漏了它们时，真有残留就会在删账号那一步撞外键，而且报错指向 users，
            # 与"我在清账号"看起来毫无关系（审查点名的洞）：
            #   · agent_tasks.actor_id（RESTRICT）+ 其事件（CASCADE，显式删一次可核对）
            #   · event_deliveries.recipient_id（RESTRICT）
            #   · event_outbox.owner_id（RESTRICT；投递行随 CASCADE 走，先显式删可核对）
            counts["Agent 任务事件"] = (
                await session.execute(
                    delete(AgentTaskEventRecord).where(
                        AgentTaskEventRecord.task_id.in_(
                            select(AgentTaskRecord.id).where(
                                AgentTaskRecord.actor_id.in_(user_ids)
                            )
                        )
                    )
                )
            ).rowcount or 0
            counts["Agent 任务"] = (
                await session.execute(
                    delete(AgentTaskRecord).where(
                        AgentTaskRecord.actor_id.in_(user_ids)
                    )
                )
            ).rowcount or 0
            counts["事件投递(收件人)"] = (
                await session.execute(
                    delete(EventDeliveryRecord).where(
                        EventDeliveryRecord.recipient_id.in_(user_ids)
                    )
                )
            ).rowcount or 0
            counts["事件投递(Outbox)"] = (
                await session.execute(
                    delete(EventDeliveryRecord).where(
                        EventDeliveryRecord.outbox_id.in_(
                            select(EventOutboxRecord.id).where(
                                EventOutboxRecord.owner_id.in_(user_ids)
                            )
                        )
                    )
                )
            ).rowcount or 0
            counts["事件 Outbox"] = (
                await session.execute(
                    delete(EventOutboxRecord).where(
                        EventOutboxRecord.owner_id.in_(user_ids)
                    )
                )
            ).rowcount or 0
            counts["账号"] = (
                await session.execute(
                    delete(UserRecord).where(UserRecord.id.in_(user_ids))
                )
            ).rowcount or 0

        # ---- ③ 预算流水：`budget_transactions.budget_id` 是 RESTRICT，
        #      预算行不能带着流水被删（流水本身不按前缀认，只能按"要删的预算"反查）----
        doomed_budget_ids = select(BudgetRecord.id).where(
            or_(
                BudgetRecord.category_id.in_(category_ids or [None]),
                BudgetRecord.department_id.in_(department_ids or [None]),
            )
        )
        counts["预算流水"] = (
            await session.execute(
                delete(BudgetTransactionRecord).where(
                    BudgetTransactionRecord.budget_id.in_(doomed_budget_ids)
                )
            )
        ).rowcount or 0

        # ---- ④ 品类：预算引用它（RESTRICT），必须先删预算 ----
        if category_ids:
            counts["预算(按品类)"] = (
                await session.execute(
                    delete(BudgetRecord).where(BudgetRecord.category_id.in_(category_ids))
                )
            ).rowcount or 0
            counts["品类"] = (
                await session.execute(
                    delete(PurchaseCategoryRecord).where(
                        PurchaseCategoryRecord.id.in_(category_ids)
                    )
                )
            ).rowcount or 0

        # ---- ⑤ 部门：**四处** RESTRICT 引用都要先清 ----
        # users.department_id / budgets.department_id /
        # purchase_requests.department_id / departments.parent_id
        # 漏一处，删部门就静默 0 行、留下孤儿部门（实测踩过）。
        if department_ids:
            counts["预算(按部门)"] = (
                await session.execute(
                    delete(BudgetRecord).where(
                        BudgetRecord.department_id.in_(department_ids)
                    )
                )
            ).rowcount or 0
            counts["账号(按部门)"] = (
                await session.execute(
                    delete(UserRecord).where(
                        UserRecord.username.like(TEST_USERNAME_PREFIX),
                        UserRecord.department_id.in_(department_ids),
                    )
                )
            ).rowcount or 0
            counts["申请(按部门)"] = (
                await session.execute(
                    delete(PurchaseRequestRecord).where(
                        PurchaseRequestRecord.department_id.in_(department_ids)
                    )
                )
            ).rowcount or 0
            counts["部门"] = (
                await session.execute(
                    delete(DepartmentRecord).where(
                        DepartmentRecord.id.in_(department_ids)
                    )
                )
            ).rowcount or 0

        # ---- ⑥ 旧窄口径供应商：仅在预检确认 0 引用时到这里 ----
        if supplier_ids:
            counts["供应商"] = (
                await session.execute(
                    delete(SupplierRecord).where(SupplierRecord.id.in_(supplier_ids))
                )
            ).rowcount or 0

        # ---- ⑦ 孤立反馈与外键收口：先删历史坏行，再完成两个 NOT VALID ----
        if orphan_feedback_ids:
            counts["孤立反馈"] = (
                await session.execute(
                    delete(ChatFeedbackRecord).where(
                        ChatFeedbackRecord.id.in_(orphan_feedback_ids)
                    )
                )
            ).rowcount or 0
        for constraint in CHAT_FEEDBACK_CONSTRAINTS:
            await session.execute(
                text(f"ALTER TABLE chat_feedback VALIDATE CONSTRAINT {constraint}")
            )
            counts[f"外键校验:{constraint.split('_')[-1]}"] = 1

        await session.commit()

        deleted = {key: value for key, value in counts.items() if value}
        print(f"  已删除：{deleted if deleted else '（没有符合条件的记录）'}")

        # ---- ⑥ 附件文件（M9）：删掉**没有数据库记录指向**的文件 ----
        #
        # 为什么按"孤儿"而不是按前缀删：磁盘上的文件名是服务端生成的 UUID
        # （`infrastructure/object_store.py`），**看不出是不是测试数据** ——
        # 这正是它的优点（用户文件名不参与拼路径），代价是清理脚本没法按名字判据。
        #
        # 所以判据换成"库里还有没有这条 storage_key"：
        #   有记录（含已软删除的）  → 留着，它是业务数据
        #   没有任何记录指向        → 孤儿文件，删掉
        #
        # 这个判据**在空跑时也能算出条数**，而且不会误伤任何在册附件。
        orphan_files = _list_orphan_files(await _registered_keys(session))
        if orphan_files:
            freed = sum(path.stat().st_size for path in orphan_files)
            if dry_run:
                print(f"  会删孤儿附件文件：{len(orphan_files)} 个（{freed} 字节）")
            else:
                for path in orphan_files:
                    path.unlink()
                print(f"  已删除孤儿附件文件：{len(orphan_files)} 个（{freed} 字节）")
        else:
            print("  孤儿附件文件：0 个")

        # ---- 被拒留痕（M14）：清掉"账号已不存在"的孤儿痕迹 ----
        # `denied_attempts.actor_id` 故意没有外键（删账号不该抹掉越权痕迹），
        # 代价是测试账号被删后，它撞出来的 403 会留成一批"谁都不指向"的行。
        # 这里**只清孤儿**：actor 还在的记录一条不动（那是真实审计数据）。
        # 返回值不用：这里只关心"删到了几条"，回查那一步会给出结果。
        await session.execute(
            delete(DeniedAttemptRecord).where(
                DeniedAttemptRecord.actor_id.is_not(None),
                DeniedAttemptRecord.actor_id.not_in(select(UserRecord.id)),
            )
        )

        # ---- 审计日志（批次 A2）：只清"目标明显是测试数据"的行 ----
        audit_removed = await _cleanup_test_audit(session, dry_run=dry_run)
        if dry_run:
            print(f"  会删测试审计：{audit_removed} 条")
        else:
            # 这一步没有单独的 commit：它必须与前面的清理一起提交，
            # 否则"输出说删了、库里还在"——正是审计最不该有的假象。
            await session.commit()
            print(f"  已删测试审计：{audit_removed} 条")

        # ---- 回查：残留必须为 0 ----
        leftover = {
            "品类": (
                await session.execute(
                    select(func.count())
                    .select_from(PurchaseCategoryRecord)
                    .where(
                        or_(
                            *[
                                PurchaseCategoryRecord.code.like(prefix)
                                for prefix in category_prefixes
                            ]
                        )
                    )
                )
            ).scalar_one(),
            "部门": (
                await session.execute(
                    select(func.count())
                    .select_from(DepartmentRecord)
                    .where(
                        or_(
                            *[
                                DepartmentRecord.code.like(prefix)
                                for prefix in TEST_DEPARTMENT_PREFIXES
                            ]
                        )
                    )
                )
            ).scalar_one()
            if scope == "all"
            else 0,
            "账号": (
                await session.execute(
                    select(func.count())
                    .select_from(UserRecord)
                    .where(UserRecord.username.like(username_pattern))
                )
            ).scalar_one(),
            "申请": (
                await session.execute(
                    select(func.count())
                    .select_from(PurchaseRequestRecord)
                    .where(PurchaseRequestRecord.title.like(PAGE_TITLE_PREFIX))
                )
            ).scalar_one(),
            "历史品类": await _historical_category_residual(
                session, protected_category_ids
            )
            if historical_patterns
            else 0,
            "历史部门": (
                await session.execute(
                    select(func.count())
                    .select_from(DepartmentRecord)
                    .where(
                        or_(
                            *[
                                DepartmentRecord.code.like(f"{prefix}%")
                                for prefix in HISTORICAL_DEPARTMENT_PREFIXES
                            ]
                        )
                    )
                )
            ).scalar_one()
            if historical_patterns
            else 0,
            "旧窄口径供应商": (
                await session.execute(
                    select(func.count()).select_from(SupplierRecord).where(
                        or_(
                            SupplierRecord.code.startswith(
                                NARROW_SUPPLIER_CODE_PREFIX
                            ),
                            SupplierRecord.name.contains(
                                NARROW_SUPPLIER_NAME_MARKER
                            ),
                        )
                    )
                )
            ).scalar_one()
            if historical_patterns
            else 0,
            "孤立反馈": (
                await session.execute(
                    select(func.count())
                    .select_from(ChatFeedbackRecord)
                    .outerjoin(
                        ChatMessageRecord,
                        ChatMessageRecord.id == ChatFeedbackRecord.message_id,
                    )
                    .outerjoin(UserRecord, UserRecord.id == ChatFeedbackRecord.user_id)
                    .where(
                        or_(
                            ChatMessageRecord.id.is_(None),
                            UserRecord.id.is_(None),
                        )
                    )
                )
            ).scalar_one()
            if historical_patterns
            else 0,
            # Agent 运行也要回查：它是**唯一**一条"删不掉也不报错"的链路
            # （`actor_id` 是 RESTRICT），不回查就只会看到"账号残留 0"却不知道为什么。
            # 被拒留痕也要回查：它的 actor_id 没有外键，删账号**不会报错**，
            # 只会留下一批指向已不存在账号的行 —— 不回查就永远看不见。
            "被拒留痕": (
                await session.execute(
                    select(func.count())
                    .select_from(DeniedAttemptRecord)
                    .where(
                        or_(
                            DeniedAttemptRecord.actor_id.is_not(None)
                            & DeniedAttemptRecord.actor_id.not_in(
                                select(UserRecord.id)
                            )
                        )
                    )
                )
            ).scalar_one(),
            "Agent 运行": (
                await session.execute(
                    select(func.count()).select_from(AgentRunRecord).where(agent_run_filter)
                )
            ).scalar_one(),
            "制度文档": (
                await session.execute(
                    select(func.count())
                    .select_from(KnowledgeDocRecord)
                    .where(
                        or_(
                            *[
                                KnowledgeDocRecord.source_key.like(pattern)
                                for pattern in KNOWLEDGE_SOURCE_PREFIXES
                            ]
                        )
                    )
                )
            ).scalar_one(),
            # 条款按**同一个判据**回查（出处文档要删 / 确认人是测试账号）。
            # 不做这条回查的话，"删了制度但条款还在"这种状态会被矩阵当成
            # 生效条款继续比对 —— 而那是最难发现的一类算错。
            "条款": (
                await session.execute(
                    select(func.count()).select_from(ClauseRecord).where(clause_filter)
                )
            ).scalar_one(),
        }
        print(f"  清理后残留：{leftover}")
        ok = all(value == 0 for value in leftover.values())
        print("  ✅ 干净" if ok else "  ❌ 仍有残留，请检查上面的判据")
        return 0 if ok else 1


def main() -> int:
    args = _parse_args()

    async def wrapped() -> int:
        try:
            return await _run(
                args.scope, args.dry_run, knowledge_prefix=args.knowledge_prefix
            )
        finally:
            # 连接池绑定在创建它的事件循环上，脚本结束前丢掉，避免复用时报
            # "'NoneType' object has no attribute 'send'"
            await engine.dispose()

    return asyncio.run(wrapped())


if __name__ == "__main__":
    sys.exit(main())
