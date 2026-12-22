"""terminated request status - 口径⑤ (2026-12-21)

第一行刻意留成 ASCII：Alembic 会把 docstring 首行打进日志，中文在 GBK 控制台上会乱码。

口径⑤（2026-12-21 拍板）：SOURCING / AWARDED 可终止（TERMINATED，终态），
采购发起、财务确认，终止时释放预算预留。ORDERED 已对供应商发出订单，
涉及对外义务，**不在**首批终止范围。

与 6d2e9a4c1f37 / 3772ae5acab4 同一个坑：Alembic **检测不到 CHECK 约束的
内容变化**（只比对名字与存在性），新增状态必须手写 drop + create。
不改的话，财务确认终止那一刻会撞 `ck_request_status_known`，经过应用层的
`SQLAlchemyError` 处理器变成 **503「数据库暂不可用」**—— 完全指错方向。
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e5f2a8c9d4"
down_revision: Union[str, Sequence[str], None] = "a9c4e7b1d2f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONSTRAINT = "ck_request_status_known"

#: 旧（M10 8.4 之后）与新的白名单。字面量与
#: `records/purchase.KNOWN_REQUEST_STATUSES` 保持一致 ——
#: 迁移里**不 import 应用代码**（它要能在任意历史版本下跑）。
_OLD = (
    "DRAFT",
    "IN_APPROVAL",
    "DISCARDED",
    "WITHDRAWN",
    "SOURCING",
    "REJECTED",
    "AWARDED",
    "ORDERED",
    "RECEIVED",
    "INVOICED",
    "PAID",
    "CLOSED",
)
_NEW = (*_OLD, "TERMINATED")


def _check(statuses: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{value}'" for value in statuses) + ")"


def upgrade() -> None:
    op.drop_constraint(CONSTRAINT, "purchase_requests", type_="check")
    op.create_check_constraint(CONSTRAINT, "purchase_requests", _check(_NEW))


def downgrade() -> None:
    """Downgrade schema.

    ⚠️ 回退前必须先把 TERMINATED 的行挪走，否则旧约束加不上。
    这里不擅自改业务数据 —— 自动把 TERMINATED 改回任何状态都会
    静默抹掉"已终止并释放预留"这个事实（它已写进事件流与预算流水）。
    """
    op.drop_constraint(CONSTRAINT, "purchase_requests", type_="check")
    op.create_check_constraint(CONSTRAINT, "purchase_requests", _check(_OLD))
