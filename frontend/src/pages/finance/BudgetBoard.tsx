/** 预算看板（M7）—— **只读**。
 *
 * ============================ 这一页解决什么问题 ============================
 * 钱花在哪、还占着多少、还能花多少 —— 财务在批付款之前要看的就是这三个数。
 * 之前的 `/admin/budgets` 只有管理员能开，而"看钱"是财务的本职
 * （内控指引第 7 号把"审核采购预算"列为付款前置），所以 M7 单开一个只读看板：
 *
 *     看钱 = FINANCE + ADMIN（这一页）
 *     改钱 = 只走 /admin/budgets（ADMIN）
 *
 * 两个动作分开，才能分别收紧 —— 混成一个接口就只能取权限的并集。
 *
 * ============================ 金额一律「分」 ============================
 * 接口给的是 `*_fen`，界面上的「元」只经 `lib/money.ts` 换算。
 * "可用"由三个字段相减得出，**不在前端另发明公式**：
 * 后端 `domain/budget_policy.available_fen` 是那条公式的唯一落点。
 */

import { useMemo, useState } from "react";

import { useBoardBudgets, useBudgetTransactions } from "../../api/hooks/useCatalog";
import type { BudgetTransactionKind } from "../../api/client";
import { fenToYuan, formatFen } from "../../lib/money";
import { formatDateTime } from "../../lib/datetime";
import {
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  PageHeader,
  Row,
  Table,
  SkeletonTable,
} from "../../components/ui";

/** 流水类型的中文名与配色。三类合起来必须能还原预算的每一次变动。 */
const KIND_LABEL: Record<BudgetTransactionKind, string> = {
  RESERVE: "预留",
  RELEASE: "释放",
  SPEND: "结转",
  REFUND: "退款",
};

const KIND_CLASS: Record<BudgetTransactionKind, string> = {
  RESERVE: "bg-hover text-muted",
  RELEASE: "bg-success-bg text-success",
  SPEND: "bg-danger-bg text-danger",
  REFUND: "bg-success-bg text-success",
};

/** 使用率的两个阈值：70% 提醒、90% 告警。它们是**界面提醒**，不是业务规则 ——
 *  真正的拦截在后端（可用为 0 时新申请 422）。 */
const WARN_RATIO = 0.7;
const DANGER_RATIO = 0.9;

/** 组织本地时区：预算是业务年度，"当前年度"跟业务所在地的日历一致 ——
 *  与后端 `domain/budget_policy.resolve_budget_year`（Asia/Shanghai）同一口径。 */
const ORGANIZATION_TIMEZONE = "Asia/Shanghai";

function currentBudgetYear(): number {
  return Number(
    new Intl.DateTimeFormat("en-US", {
      timeZone: ORGANIZATION_TIMEZONE,
      year: "numeric",
    }).format(new Date()),
  );
}

function UsageBar({ ratio }: { ratio: number }) {
  const percent = Math.min(100, Math.max(0, ratio * 100));
  // 用掉得越多越紧张：>=90% 红、>=70% 黄、其余绿。
  // （早先写成"越低越红"，与「可用」列的红字自相矛盾。）
  const tone =
    ratio >= DANGER_RATIO ? "bg-danger" : ratio >= WARN_RATIO ? "bg-warning" : "bg-success";
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-24 overflow-hidden rounded-full bg-hover">
        <div
          className={"h-full transition-[width] duration-200 " + tone}
          style={{ width: `${percent}%` }}
        />
      </div>
      <span className="font-mono text-xs text-muted">{percent.toFixed(0)}%</span>
    </div>
  );
}

export default function BudgetBoard() {
  const budgets = useBoardBudgets();
  const transactions = useBudgetTransactions();

  // 年度筛选（2B.5 / #22，2026-12-22）：默认只看**当前业务年度**。
  // 之前没有筛选，种子了两年预算时合计直接翻倍 —— 财务照着"总可用"批付款
  // 会把两年的额度当成一年的。选「全部年度」才把所有行加进来。
  const [selectedYear, setSelectedYear] = useState<number | "all">(() => currentBudgetYear());

  const availableYears = useMemo(
    () =>
      [...new Set((budgets.data ?? []).map((budget) => budget.year))].sort(
        (a, b) => b - a,
      ),
    [budgets.data],
  );

  const rows = useMemo(() => {
    return (budgets.data ?? [])
      .filter((budget) => selectedYear === "all" || budget.year === selectedYear)
      .map((budget) => {
        const available =
          budget.amount_total_fen -
          budget.amount_reserved_fen -
          budget.amount_spent_fen;
        return {
          ...budget,
          available_fen: available,
          used_ratio:
            budget.amount_total_fen > 0
              ? (budget.amount_reserved_fen + budget.amount_spent_fen) /
                budget.amount_total_fen
              : 0,
        };
      });
  }, [budgets.data, selectedYear]);

  const totals = rows.reduce(
    (acc, row) => ({
      total: acc.total + row.amount_total_fen,
      reserved: acc.reserved + row.amount_reserved_fen,
      spent: acc.spent + row.amount_spent_fen,
      available: acc.available + row.available_fen,
    }),
    { total: 0, reserved: 0, spent: 0, available: 0 },
  );

  return (
    <>
      <PageHeader
        title="预算看板"
        description="部门 × 品类的总额 / 已预留 / 已花 / 可用。只读 —— 调整预算请走「预算配置」管理页。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "预算看板" }]}
      />

      <Card
        title="合计"
        action={
          <label className="flex items-center gap-2 text-sm text-muted">
            年度
            <select
              value={selectedYear === "all" ? "all" : String(selectedYear)}
              onChange={(event) =>
                setSelectedYear(
                  event.target.value === "all"
                    ? "all"
                    : Number(event.target.value),
                )
              }
              className="rounded-md border border-line bg-card px-2 py-1 text-sm text-ink"
              aria-label="预算年度筛选"
            >
              {availableYears.map((year) => (
                <option key={year} value={String(year)}>
                  {year} 年
                </option>
              ))}
              <option value="all">全部年度</option>
            </select>
          </label>
        }
      >
        <ErrorNote error={budgets.error} />
        {budgets.isPending && <SkeletonTable rows={1} />}
        {budgets.data && (
          <>
            <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
              {[
                ["总额", totals.total],
                ["已预留", totals.reserved],
                ["已花", totals.spent],
                ["可用", totals.available],
              ].map(([label, value]) => (
                <div key={label as string}>
                  <p className="text-xs text-muted">{label}</p>
                  <p
                    className={
                      "font-mono text-lg " +
                      (label === "可用"
                        ? (value as number) > 0
                          ? "text-success"
                          : "text-danger"
                        : "text-ink")
                    }
                    title={`${fenToYuan(value as number)} 元`}
                  >
                    {formatFen(value as number)}
                  </p>
                </div>
              ))}
            </div>
            {/* 跨年提示：库里还有别的年度没进这份合计（2B.5 / #22） */}
            {selectedYear !== "all" && availableYears.length > 1 && (
              <p className="mt-3 text-xs text-muted">
                当前合计只含 {selectedYear} 年；库里还有{" "}
                {availableYears.filter((year) => year !== selectedYear).join("、")}{" "}
                年的预算 —— 切到「全部年度」看全量。
              </p>
            )}
          </>
        )}
      </Card>

      <Card title={`预算（${rows.length}）`}>
        <ErrorNote error={budgets.error} />
        {budgets.isPending && <SkeletonTable />}
        {budgets.data && rows.length === 0 && (
          <EmptyState>还没有预算。请先在「预算配置」管理页配置部门 × 品类的额度。</EmptyState>
        )}

        {rows.length > 0 && (
          <Table
            caption="部门 × 品类预算占用"
            sticky
            dense
            head={[
              "部门",
              "品类",
              "年度",
              <span className="block text-right">总额</span>,
              <span className="block text-right">已预留</span>,
              <span className="block text-right">已花</span>,
              <span className="block text-right">可用</span>,
              "使用率",
            ]}
          >
            {rows.map((row) => (
              <Row key={row.id}>
                <Cell>{row.department_name}</Cell>
                <Cell>{row.category_name}</Cell>
                <Cell className="text-muted">{row.year}</Cell>
                <Cell className="text-right font-mono">{formatFen(row.amount_total_fen)}</Cell>
                <Cell className="text-right font-mono text-muted">
                  {formatFen(row.amount_reserved_fen)}
                </Cell>
                <Cell className="text-right font-mono text-muted">
                  {formatFen(row.amount_spent_fen)}
                </Cell>
                <Cell
                  className={
                    "text-right font-mono " +
                    (row.available_fen > 0 ? "text-success" : "text-danger")
                  }
                >
                  {formatFen(row.available_fen)}
                </Cell>
                <Cell>
                  <UsageBar ratio={row.used_ratio} />
                </Cell>
              </Row>
            ))}
          </Table>
        )}

        <p className="mt-3 text-xs text-muted">
          「可用」= 总额 − 已预留 − 已花。可用为 0 时新的申请会被拒绝（422），
          需要先调整预算再重新提交。
        </p>
      </Card>

      <Card title={`预算流水（最近 ${transactions.data?.length ?? 0} 条）`}>
        <ErrorNote error={transactions.error} />
        {transactions.isPending && <SkeletonTable rows={4} />}

        {transactions.data && transactions.data.length === 0 && (
          <EmptyState>还没有流水。提交一笔申请后就会出现 RESERVE。</EmptyState>
        )}

        {transactions.data && transactions.data.length > 0 && (
          <Table
            caption="预算流水"
            dense
            head={[
              "时间",
              "单号",
              "类型",
              <span className="block text-right">金额</span>,
            ]}
          >
            {transactions.data.map((item) => (
              <Row key={item.id}>
                <Cell className="whitespace-nowrap text-muted">
                  {formatDateTime(item.created_at)}
                </Cell>
                <Cell className="font-mono text-xs">{item.request_code}</Cell>
                <Cell>
                  <span
                    className={
                      "rounded-sm px-1.5 py-0.5 text-xs " + KIND_CLASS[item.kind]
                    }
                  >
                    {KIND_LABEL[item.kind]}
                  </span>
                </Cell>
                <Cell className="text-right font-mono">{formatFen(item.amount_fen)}</Cell>
              </Row>
            ))}
          </Table>
        )}

        <p className="mt-3 text-xs text-muted">
          预留（提交）− 释放（驳回 / 撤回，以及"预留 − 实付"的差额）− 结转（付款）
          = 0：这三类流水加起来必须归零，否则说明有一笔钱没放回去。
        </p>
      </Card>
    </>
  );
}
