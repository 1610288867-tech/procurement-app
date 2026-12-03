/** 首页：工作台 —— 按「总结 → 行动 → 明细」重排（2026-12 改版）。
 *
 * ============================ 这一页的新顺序 ============================
 *   1. **紧凑标题行** —— 工作台 + 姓名/日期做次要信息；右侧只留一个主按钮（新建申请）；
 *   2. **一条指标带** —— 待办、草稿、审批中、已驳回与履约队列放进同一个平面容器，
 *      用发丝分隔线区分，不再每个数字各套一张悬浮卡片；点击进入对应筛选列表；
 *   3. **主次双栏** —— 左 2/3 最近申请（主要工作区），右 1/3 有待办时是「待你处理」、
 *      无待办时只留少量高频操作；「概况」卡与重复的「申请状态」卡已删除；
 *   4. **角色卡下沉** —— 预算（财务/管理员）与经营检查（管理员）放在双栏之下；
 *   5. 系统状态继续折叠在页尾。
 *
 * 长句「姓名 + 完整日期 + 工作提示」拆开：工作提示回到待办卡（数量 / 最早等待 /
 * 金额 + 去处理），不再挤在页面标题里。
 *
 * 一条纪律不变：业务数字与列表**不新开接口**，都来自已有的
 * `/requests`、`/approvals/tasks`、`/suppliers`；环境自检的 `/health/ai`
 * 只做只读探测，不在业务数据链路里。
 */

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import { useTodoList } from "../api/hooks/useApprovals";
import { useMe } from "../api/hooks/useAuth";
import { useRequests } from "../api/hooks/useRequests";
import { useBoardBudgets, useSuppliers } from "../api/hooks/useCatalog";
import {
  usePaymentQueue,
  useReceiptQueue,
  useSourcingQueue,
} from "../api/hooks/useFulfillment";
import { describeDependency } from "../lib/aiStatus";
import {
  Card,
  ErrorNote,
  Loading,
  PageHeader,
  RequestStatusBadge,
  SkeletonTable,
  Stat,
} from "../components/ui";
import { formatRelative, formatSmartTime } from "../lib/datetime";
import { formatFen } from "../lib/money";
import { canSeeBudgets as canSeeBudgetsByRole } from "../lib/roles";

/** 快捷入口：一个链接 + 一句「点进去干什么」。
 *  悬停背景覆盖**完整点击区域**（含左右内边距），文字不贴边。 */
function Shortcut({ to, title, detail }: { to: string; title: string; detail: string }) {
  return (
    <Link
      to={to}
      className="group flex min-h-[52px] items-center justify-between gap-3 rounded-lg px-2 transition-colors duration-150 hover:bg-section/70"
    >
      <span className="min-w-0">
        <span className="block text-sm font-medium text-ink">{title}</span>
        <span className="mt-0.5 block text-xs text-muted">{detail}</span>
      </span>
      <span
        aria-hidden="true"
        className="shrink-0 text-muted transition-transform duration-150 group-hover:translate-x-0.5"
      >
        →
      </span>
    </Link>
  );
}

/** 指标带的单元格数据。 */
type MetricCellData = {
  label: string;
  value: ReactNode;
  to: string;
  tone?: "warning" | "danger";
  /** 待办清零时的小状态，只出现在「我的待办」一格旁边。 */
  chip?: string;
};

/** 指标带：一个平面容器 + 发丝分隔线，取代"每个数字套一张卡"。 */
function MetricBand({ cells }: { cells: MetricCellData[] }) {
  return (
    <section aria-label="工作指标" className="overflow-hidden rounded-xl border border-line bg-card">
      {/* 列数跟实际指标数量走：auto-fit 会收掉空轨道，4 个指标就四等分填满，
          不再给"不足 6 个"的格子留灰底。窄屏两列，落单的最后一块自然占满整行。 */}
      <div className="grid grid-cols-2 gap-px bg-line md:grid-cols-3 xl:grid-cols-[repeat(auto-fit,minmax(140px,1fr))] [&>*:last-child:nth-child(odd)]:max-md:col-span-2">
        {cells.map((cell) => (
          <Link
            key={cell.label}
            to={cell.to}
            className="block bg-card px-4 py-3.5 transition-colors duration-150 hover:bg-section/60"
          >
            <span className="flex items-center gap-2 text-xs text-muted">
              {cell.label}
              {cell.chip && (
                <span className="rounded-full bg-success-bg px-1.5 py-0.5 text-[11px] font-medium text-success">
                  {cell.chip}
                </span>
              )}
            </span>
            <span
              className={
                "mt-1 block text-[22px] leading-7 font-semibold tabular-nums " +
                (cell.tone === "warning"
                  ? "text-warning"
                  : cell.tone === "danger"
                    ? "text-danger"
                    : "text-ink")
              }
            >
              {cell.value}
            </span>
          </Link>
        ))}
      </div>
    </section>
  );
}

/** 「待你处理」：真正的行动提醒 —— 数量、最早等待、金额和去处理。 */
function TodoCard({
  todoTotal,
  todoItems,
  todoAmountShown,
  todoAmountLabel,
}: {
  todoTotal: number;
  todoItems: {
    task: { id: string };
    request: { title: string; amount_total_fen: number; submitted_at?: string | null };
  }[];
  todoAmountShown: number;
  todoAmountLabel: string;
}) {
  return (
    <Card
      title="待你处理"
      description="只显示现在轮到您这一级的申请。"
      action={
        <Link
          to="/approvals/tasks"
          className="inline-flex h-8 shrink-0 items-center rounded-lg bg-primary px-3 text-xs font-medium text-primary-fg transition-colors duration-150 hover:bg-primary-hover"
        >
          去处理
        </Link>
      }
    >
      <dl className="grid grid-cols-3 gap-3">
        <div>
          <dt className="text-xs text-muted">待处理数量</dt>
          <dd className="mt-1 text-xl leading-7 font-semibold tabular-nums text-warning">
            {todoTotal}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">最早等待</dt>
          <dd className="mt-1 text-xl leading-7 font-semibold text-ink">
            {todoItems[0]?.request.submitted_at
              ? formatRelative(todoItems[0].request.submitted_at)
              : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">{todoAmountLabel}</dt>
          <dd className="mt-1 text-xl leading-7 font-semibold tabular-nums text-ink">
            {formatFen(todoAmountShown)}
          </dd>
        </div>
      </dl>

      {todoItems.length > 0 && (
        <ul className="mt-3 space-y-0.5 border-t border-line pt-2">
          {todoItems.slice(0, 3).map((item) => (
            <li key={item.task.id}>
              <Link
                to={"/approvals/tasks/" + item.task.id}
                className="flex min-h-[40px] items-center justify-between gap-3 rounded-lg px-2 text-sm transition-colors duration-150 hover:bg-section/60"
              >
                <span className="truncate">{item.request.title}</span>
                <span className="shrink-0 tabular-nums text-xs text-muted">
                  {formatFen(item.request.amount_total_fen)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Workbench() {
  const me = useMe();
  const requests = useRequests({ limit: 5 });
  const roles = me.data?.roles ?? [];
  const todo = useTodoList(5, 0, me.isSuccess);
  const suppliers = useSuppliers();

  const canRequest = Boolean(me.data?.department_id);
  const isFinanceOrAdmin = canSeeBudgetsByRole(me.data?.roles);
  const isAdmin = Boolean(me.data?.roles.includes("ADMIN"));
  const isProcurement = roles.includes("PROCUREMENT");
  const isReceiver = roles.includes("RECEIVER");
  const isFinance = roles.includes("FINANCE");

  // 角色卡只启用当前角色真正能访问的队列；同一个组件不会替后端猜测权限。
  const drafts = useRequests({ status: "DRAFT", limit: 1, enabled: canRequest });
  const approving = useRequests({ status: "IN_APPROVAL", limit: 1, enabled: canRequest });
  const rejected = useRequests({ status: "REJECTED", limit: 1, enabled: canRequest });
  const budgets = useBoardBudgets(undefined, isFinanceOrAdmin);
  const sourcing = useSourcingQueue(isProcurement);
  const receipt = useReceiptQueue(isReceiver);
  const payment = usePaymentQueue(isFinance);

  // 资质提醒只数"能用但快不能用"的那批：已过期的不在合格清单里，数不到也不该数
  const expiringSuppliers = (suppliers.data ?? []).filter((supplier) => {
    if (!supplier.qualification_expires_at) return false;
    const days = Math.floor(
      (new Date(supplier.qualification_expires_at).getTime() - Date.now()) / 86_400_000,
    );
    return days <= 30;
  }).length;

  const todoTotal = todo.data?.total ?? 0;
  const todoItems = todo.data?.items ?? [];
  const todoAmountShown = todoItems.reduce(
    (sum, item) => sum + item.request.amount_total_fen,
    0,
  );
  const todoAmountLabel =
    todoTotal > todoItems.length
      ? "已列 " + todoItems.length + " 条合计"
      : "待办金额合计";
  const budgetRows = budgets.data ?? [];
  const budgetTotals = budgetRows.reduce(
    (acc, row) => ({
      total: acc.total + row.amount_total_fen,
      reserved: acc.reserved + row.amount_reserved_fen,
      spent: acc.spent + row.amount_spent_fen,
      available:
        acc.available +
        row.amount_total_fen -
        row.amount_reserved_fen -
        row.amount_spent_fen,
    }),
    { total: 0, reserved: 0, spent: 0, available: 0 },
  );
  const today = new Intl.DateTimeFormat("zh-CN", {
    month: "long",
    day: "numeric",
    weekday: "short",
  }).format(new Date());
  if (!me.data) return null;

  const band: MetricCellData[] = [
    {
      label: "我的待办",
      value: todo.data ? todoTotal : "—",
      to: "/approvals/tasks",
      tone: todoTotal > 0 ? "warning" : undefined,
      chip: todo.data && todoTotal === 0 ? "已清空" : undefined,
    },
  ];
  if (canRequest) {
    band.push(
      { label: "草稿", value: drafts.data ? drafts.data.total : "—", to: "/requests?status=DRAFT" },
      { label: "审批中", value: approving.data ? approving.data.total : "—", to: "/requests?status=IN_APPROVAL" },
      { label: "已驳回", value: rejected.data ? rejected.data.total : "—", to: "/requests?status=REJECTED", tone: "danger" },
    );
  }
  if (isProcurement) {
    band.push({ label: "待询价 / 定标", value: sourcing.data ? sourcing.data.total : "—", to: "/fulfillment" });
  }
  if (isReceiver) {
    band.push({ label: "待收货", value: receipt.data ? receipt.data.total : "—", to: "/fulfillment" });
  }
  if (isFinance) {
    band.push({ label: "待付款", value: payment.data ? payment.data.total : "—", to: "/fulfillment" });
  }

  return (
    <div className="space-y-5">
      {/* 第一行：紧凑标题与唯一主操作。用 PageHeader 收口（它现在就是 24px 轻标题），
          页内面包屑留给窄屏（宽屏由顶栏承担，见 ui.tsx 说明）。 */}
      <PageHeader
        title="工作台"
        description={`${me.data.full_name} · ${today}`}
        breadcrumb={[{ label: "首页" }]}
        action={
          canRequest ? (
            <Link
              to="/requests/new"
              className="inline-flex h-10 items-center rounded-lg bg-primary px-4 text-sm font-medium text-primary-fg transition-colors duration-150 hover:bg-primary-hover"
            >
              新建申请
            </Link>
          ) : undefined
        }
      />

      {/* 第二行：一条整合的指标带 */}
      <MetricBand cells={band} />

      {/* 第三行：主次双栏 */}
      <div className="grid gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]">
        <div className="min-w-0 space-y-5">
          {todo.isPending && (
            <div className="rounded-xl border border-line bg-card p-4 md:p-6">
              <Loading label="加载待办…" />
            </div>
          )}
          <ErrorNote error={todo.error} />

          <Card title="最近申请" description="自己提的单子走到哪一步了。">
            {requests.isPending && <SkeletonTable rows={3} />}
            <ErrorNote error={requests.error} />
            {requests.data && requests.data.items.length === 0 && (
              <div className="text-sm text-muted">
                <p>还没有申请。</p>
                {canRequest && (
                  <Link to="/requests/new" className="mt-2 inline-block text-body hover:underline">
                    新建第一张申请 →
                  </Link>
                )}
              </div>
            )}
            {requests.data && requests.data.items.length > 0 && (
              <ul className="-mx-2 space-y-0.5">
                {requests.data.items.map((request) => (
                  <li key={request.id}>
                    <Link
                      to={"/requests/" + request.id}
                      className="flex min-h-[52px] items-center gap-3 rounded-lg px-2 py-2 transition-colors duration-150 hover:bg-section/60"
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium text-ink">
                          {request.title}
                        </span>
                        <span className="mt-0.5 block text-xs text-muted">
                          {request.code} ·{" "}
                          {request.submitted_at
                            ? formatSmartTime(request.submitted_at)
                            : "未提交"}
                        </span>
                      </span>
                      <span className="shrink-0 text-sm font-medium tabular-nums text-ink">
                        {formatFen(request.amount_total_fen)}
                      </span>
                      <RequestStatusBadge status={request.status} />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
            {requests.data && requests.data.items.length > 0 && (
              <Link
                to="/requests"
                className="mt-3 inline-block border-t border-line pt-3 text-sm text-body hover:underline"
              >
                查看全部申请 →
              </Link>
            )}
          </Card>
        </div>

        <div className="space-y-5">
          {todoTotal > 0 ? (
            <TodoCard
              todoTotal={todoTotal}
              todoItems={todoItems}
              todoAmountShown={todoAmountShown}
              todoAmountLabel={todoAmountLabel}
            />
          ) : (
            <Card title="高频操作">
              <div className="-mx-2 flex flex-col gap-0.5">
                <Shortcut to="/approvals/tasks" title="我的待办" detail="轮到您审批的单子" />
                <Shortcut to="/chat" title="制度助手" detail="问制度、查依据" />
                <Shortcut to="/suppliers" title="合格供应商" detail="未停用、资质未过期" />
                {canRequest && (
                  <Shortcut to="/requests/new" title="新建申请" detail="选品类、填明细，金额自动算" />
                )}
              </div>
            </Card>
          )}
          {expiringSuppliers > 0 && (
            <p className="rounded-lg border border-warning/30 bg-warning-bg px-3 py-2 text-xs text-warning">
              {expiringSuppliers} 家供应商的资质将在 30 天内到期，请采购部门跟进。
            </p>
          )}
        </div>
      </div>

      {/* 角色卡下沉：预算与经营检查按角色出现（履约队列已并入上面的指标带） */}
      {isFinanceOrAdmin && (
        <Card title="预算概况" description="总额、预留与已花来自预算看板的同一份数据。">
          {budgets.isPending ? (
            <SkeletonTable rows={1} />
          ) : (
            <>
              <ErrorNote error={budgets.error} />
              {budgets.data && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                  <Stat label="总额" value={formatFen(budgetTotals.total)} />
                  <Stat label="已预留" value={formatFen(budgetTotals.reserved)} />
                  <Stat label="已花" value={formatFen(budgetTotals.spent)} />
                  <Stat
                    label="可用"
                    value={formatFen(budgetTotals.available)}
                    tone={budgetTotals.available > 0 ? "success" : "danger"}
                  />
                </div>
              )}
            </>
          )}
        </Card>
      )}

      {isAdmin && (
        <Card title="经营与系统" description="管理员日常检查的两个入口。">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Stat
              label="30 天内到期供应商"
              value={expiringSuppliers}
              tone={expiringSuppliers > 0 ? "warning" : "default"}
              to="/suppliers"
            />
            <Stat
              label="预算配置数"
              value={budgets.data ? budgets.data.length : "—"}
              to="/admin/budgets"
            />
          </div>
        </Card>
      )}
    </div>
  );
}

/** 环境自检：给排障用，默认收起。未登录时它就是整页内容。 */
function SystemStatus({ open = false }: { open?: boolean }) {
  const { data, isPending, isError, error } = useQuery({
    queryKey: ["health", "ready"],
    queryFn: api.ready,
    refetchInterval: 5000,
  });
  const ai = useQuery({
    queryKey: ["health", "ai"],
    queryFn: api.aiStatus,
    // 后端探测 30s 缓存一次；前端也按 30s 刷，不用 5s 去放大探测。
    refetchInterval: 30000,
  });

  return (
    <details open={open} className="rounded-xl border border-line bg-card px-5 py-4 shadow-card">
      <summary className="cursor-pointer text-sm font-medium text-body">
        系统状态
        <span className="ml-2 text-xs font-normal text-muted">
          {isPending
            ? "检查中…"
            : isError
              ? "后端不可达"
              : data
                ? "后端 " + data.status + " · 数据库 " + data.database +
                  (ai.data ? " · AI " + (ai.data.status === "ok" ? "就绪" : "降级") : "")
                : "—"}
        </span>
      </summary>
      <div className="details-enter mt-3">
        {isPending && <Loading label="检查中…" />}
        {isError && (
          <div className="text-sm text-danger">
            <p>后端不可达：{(error as Error).message}</p>
            <p className="mt-1 text-muted">
              先确认后端在 8000 端口跑着，再确认数据库容器是 healthy。这一项每 5 秒自动重查。
            </p>
          </div>
        )}
        {data && (
          <dl className="grid grid-cols-2 gap-2 text-sm">
            <div className="flex justify-between border-b border-line/60 py-1.5">
              <dt className="text-muted">后端</dt>
              <dd className="font-mono text-success">{data.status}</dd>
            </div>
            <div className="flex justify-between border-b border-line/60 py-1.5">
              <dt className="text-muted">数据库</dt>
              <dd className="font-mono text-success">{data.database}</dd>
            </div>
            {ai.data ? (
              <>
                <div className="flex justify-between border-b border-line/60 py-1.5">
                  <dt className="text-muted">对话模型</dt>
                  <dd
                    className={
                      "font-mono " +
                      (ai.data.llm.reachable === false ||
                      ai.data.llm.model_present === false
                        ? "text-danger"
                        : "text-body")
                    }
                  >
                    {describeDependency(ai.data.llm, "llm")}
                  </dd>
                </div>
                <div className="flex justify-between border-b border-line/60 py-1.5">
                  <dt className="text-muted">Embedding</dt>
                  <dd
                    className={
                      "font-mono " +
                      (ai.data.embedding.reachable === false ||
                      ai.data.embedding.model_present === false
                        ? "text-danger"
                        : "text-body")
                    }
                  >
                    {describeDependency(ai.data.embedding, "embedding")}
                  </dd>
                </div>
              </>
            ) : ai.isError ? (
              <div className="col-span-2 text-xs text-danger">
                AI 状态读取失败：{(ai.error as Error).message}
              </div>
            ) : null}
          </dl>
        )}
      </div>
    </details>
  );
}

export default function Home() {
  const me = useMe();

  if (me.data) {
    return (
      <>
        <Workbench />
        <div className="mt-6">
          <SystemStatus />
        </div>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="环境自检"
        description="确认前端、后端、数据库三层都在位。"
        breadcrumb={[{ label: "首页" }]}
      />
      <SystemStatus open />
    </>
  );
}
