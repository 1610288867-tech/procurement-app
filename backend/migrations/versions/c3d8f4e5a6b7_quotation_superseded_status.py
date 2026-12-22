"""quotation superseded status + active-unique - added item 5 (2026-12-22)

第一行刻意留成 ASCII：Alembic 会把 docstring 首行打进日志，中文在 GBK 控制台上会乱码。

审查添加项 5（报价更正，2026-12-22）：更正报价挂新行顶替旧行，旧行置
`SUPERSEDED` 留档 —— 历史报价与事件都保留。

两处结构变化：
1. `ck_quotation_status_known` 增加 SUPERSEDED 字面值。与 b7e5f2a8c9d4 同一个坑：
   Alembic 检测不到 CHECK 约束的内容变化（只比对名字与存在性），必须手写 drop + create。
2. `uq_quotation_request_supplier`（全列 UNIQUE）换成部分唯一索引
   `uq_quotation_active_supplier`：唯一性只约束"还在比价中的状态"
   （SUBMITTED / SELECTED），历史行（SUPERSEDED / EXPIRED / NOT_SELECTED）
   不占名额，同一家才能挂第二行。凑数控制一条没少 —— 同一家同时仍只有一条有效报价。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "c3d8f4e5a6b7"
down_revision: Union[str, Sequence[str], None] = "b7e5f2a8c9d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECK = "ck_quotation_status_known"
OLD_UNIQUE = "uq_quotation_request_supplier"
NEW_UNIQUE = "uq_quotation_active_supplier"

#: 旧与新白名单。字面量与 `domain/enums.QuotationStatus` 保持一致 ——
#: 迁移里不 import 应用代码（它要能在任意历史版本下跑）。
_OLD = ("SUBMITTED", "EXPIRED", "SELECTED", "NOT_SELECTED")
_NEW = (*_OLD, "SUPERSEDED")


def _check(statuses: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{value}'" for value in statuses) + ")"


def upgrade() -> None:
    op.drop_constraint(CHECK, "quotations", type_="check")
    op.create_check_constraint(CHECK, "quotations", _check(_NEW))
    op.drop_constraint(OLD_UNIQUE, "quotations", type_="unique")
    op.create_index(
        NEW_UNIQUE,
        "quotations",
        ["request_id", "supplier_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('SUBMITTED', 'SELECTED')"
        ),
    )


def downgrade() -> None:
    """Downgrade schema.

    ⚠️ 回退前必须先把 SUPERSEDED 的行挪走，否则旧 CHECK 加不上。
    这里不擅自改业务数据 —— 自动改回 SUBMITTED 会静默造成"同一家两条有效报价"
    撞新索引、还会把"这行是历史报价"的事实抹掉。
    """
    op.drop_index(NEW_UNIQUE, table_name="quotations")
    op.create_unique_constraint(
        OLD_UNIQUE, "quotations", ["request_id", "supplier_id"]
    )
    op.drop_constraint(CHECK, "quotations", type_="check")
    op.create_check_constraint(CHECK, "quotations", _check(_OLD))
