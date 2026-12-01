/** 首页：工作台。
 *
 * ============================ 这一页回答三个问题 ============================
 * 主流后台首页的顺序都是「现在要做什么 → 最近发生了什么 → 还有哪些入口」，
 * 而不是先摆一排数字。所以这里按同样的顺序排：
 *
 *   1. **待你处理** —— 有审批任务时置顶，直接列出是哪几张、多少钱（不是只给一个数字）；
 *   2. **我的最近申请** —— 自己提的单子走到哪了；
 *   3. **快捷入口 + 概况** —— 右侧，给"没事要点"的人一个去处。
 *
 * 环境自检收进页面底部的一段折叠区：它对排障有用，但业务用户每天打开工作台
 * 不需要先读 uvicorn 与数据库状态（原来它占着首屏第二块）。
 *
 * 一条纪律：业务数字与列表**不新开接口**，都来自已有的
 * `/requests`、`/approvals/tasks`、`/suppliers`；环境自检的 `/health/ai`
 * 只做只读探测，不在业务数据链路里。
 */

import { useQuery } from "@tanstack/react-query";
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
import { canFulfill as canFulfillByRole, canSeeBudgets as canSeeBudgetsByRole } from "../lib/roles";

/** 快捷入口：一个链接 + 一句"点进去干什么"。 */
function Shortcut({ to, title, detail }: { to: string; title: string; detail: string }) {
  return (
    <Link
      to={to}
      className="group flex items-start justify-between gap-3 border-b border-line py-3 transition-colors duration-150 last:border-0 hover:bg-section/40"
    >
      <span className="min-w-0">
        <span className="block text-sm font-medium text-ink group-hover:underline">{title}</span>
        <span className="mt-0.5 block text-xs text-muted">{detail}</span>
      </span>
      <span aria-hidden="true" className="text-muted transition-transform duration-150 group-hover:translate-x-0.5">
        →
      </span>
    </Link>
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
  const canFulfill = canFulfillByRole(me.data?.roles);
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
      ? `已列 ${todoItems.length} 条合计`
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
  const today = new Intl.DateTimeFormat("zh-CN", { dateStyle: "full" }).format(new Date());
  const workTip =
    todoTotal > 0
      ? `${todoTotal} 条审批事项正等待您处理。`
      : isProcurement && (sourcing.data?.total ?? 0) > 0
        ? `${sourcing.data?.total} 条申请已进入询价或定标环节。`
        : isReceiver && (receipt.data?.total ?? 0) > 0
          ? `${receipt.data?.total} 张订单等待验收收货。`
          : isFinance && (payment.data?.total ?? 0) > 0
            ? `${payment.data?.total} 笔付款等待财务确认。`
            : canRequest && (drafts.data?.total ?? 0) > 0
              ? `${drafts.data?.total} 张草稿可以继续编辑或提交。`
              : isAdmin
                ? "可以从预算、供应商资质和审计记录开始检查经营状态。"
                : "今天没有必须立即处理的审批事项。";
  if (!me.data) return null;

  return (
    <>
      <PageHeader
        title="工作台"
        description={`${me.data.full_name} · ${today} · ${workTip}`}
        breadcrumb={[{ label: "首页" }]}
      />

      {/* 首屏只有一个视觉中心：有待办时它是待办区；无待办时立刻交给申请与指标。 */}
      {todoItems.length > 0 && (
        <section
          aria-label="待你处理"
          className="mb-6 rounded-xl border border-warning/30 bg-warning-bg p-4 md:p-6"
        >
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <h2 className="text-lg leading-7 font-semibold text-ink">待你处理</h2>
              <p className="mt-1 text-sm text-muted">
                只显示现在轮到您这一级的申请。
              </p>
            </div>
            <Link
              to="/approvals/tasks"
              className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-fg transition-colors duration-150 hover:bg-primary-hover"
            >
              去处理
            </Link>
          </div>

          <dl className="mt-5 grid grid-cols-2 gap-3 border-t border-warning/20 pt-4 md:grid-cols-3 md:gap-4">
            <div>
              <dt className="text-xs text-muted">待处理数量</dt>
              <dd className="mt-1 text-2xl leading-8 font-semibold tabular-nums text-ink md:text-[28px] md:leading-9">
                {todoTotal}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-muted">最早等待</dt>
              <dd className="mt-1 text-2xl leading-8 font-semibold text-ink md:text-[28px] md:leading-9">
                {todoItems[0]?.request.submitted_at
                  ? formatRelative(todoItems[0].request.submitted_at)
                  : "—"}
              </dd>
            </div>
            <div className="col-span-2 md:col-span-1">
              <dt className="text-xs text-muted">{todoAmountLabel}</dt>
              <dd className="mt-1 text-2xl leading-8 font-semibold tabular-nums text-ink md:text-[28px] md:leading-9">
                {formatFen(todoAmountShown)}
              </dd>
            </div>
          </dl>

          <ul className="mt-4 space-y-1.5">
            {todoItems.slice(0, 3).map((item) => (
              <li key={item.task.id} className="flex items-baseline justify-between gap-3 text-sm">
                <Link to={`/approvals/tasks/${item.task.id}`} className="truncate hover:underline">
                  {item.request.title}
                </Link>
                <span className="shrink-0 tabular-nums text-xs text-muted">
                  {formatFen(item.request.amount_total_fen)}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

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

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="min-w-0 space-y-6">
          {todo.isPending && (
            <div className="rounded-xl border border-line bg-card p-4 md:p-6">
              <Loading label="加载待办…" />
            </div>
          )}
          <ErrorNote error={todo.error} />
          {todo.data && todoItems.length === 0 && (
            <div className="rounded-xl border border-dashed border-line bg-card px-4 py-5 text-sm text-muted md:px-6">
              现在没有待办。审批到达时这里会变成首屏提醒。
            </div>
            )}
          {canRequest && (
            <Card title="申请状态" description="数字来自您可见范围内的申请列表。">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <Stat label="草稿" value={drafts.data?.total ?? "—"} to="/requests?status=DRAFT" />
                <Stat
                  label="审批中"
                  value={approving.data?.total ?? "—"}
                  to="/requests?status=IN_APPROVAL"
                />
                <Stat
                  label="已驳回"
                  value={rejected.data?.total ?? "—"}
                  tone="danger"
                  to="/requests?status=REJECTED"
                />
              </div>
            </Card>
          )}

          {canFulfill && (
            <Card title="履约队列" description="只显示分配给您角色处理的环节。">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {isProcurement && (
                  <Stat
                    label="待询价 / 定标"
                    value={sourcing.data ? sourcing.data.total : "—"}
                    to="/fulfillment"
                  />
                )}
                {isReceiver && (
                  <Stat
                    label="待收货"
                    value={receipt.data ? receipt.data.total : "—"}
                    to="/fulfillment"
                  />
                )}
                {isFinance && (
                  <Stat
                    label="待付款"
                    value={payment.data ? payment.data.total : "—"}
                    to="/fulfillment"
                  />
                )}
              </div>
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

          <Card
            title="我的最近申请"
            description="自己提的单子走到哪一步了。"
            action={
              canRequest ? (
                <Link to="/requests/new" className="text-sm text-body hover:underline">
                  + 新建申请
                </Link>
              ) : undefined
            }
          >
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
              <ul className="divide-y divide-line">
                {requests.data.items.map((request) => (
                  <li key={request.id} className="flex items-baseline gap-3 py-3 first:pt-0">
                    <div className="min-w-0 flex-1">
                      <Link
                        to={`/requests/${request.id}`}
                        className="block truncate text-sm font-medium text-ink hover:underline"
                      >
                        {request.title}
                      </Link>
                      <p className="mt-0.5 text-xs text-muted">
                        {request.code} ·{" "}
                        {request.submitted_at
                          ? formatSmartTime(request.submitted_at)
                          : "未提交"}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-baseline gap-3">
                      <span className="text-sm font-medium tabular-nums text-ink">
                        {formatFen(request.amount_total_fen)}
                      </span>
                      <RequestStatusBadge status={request.status} />
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <Link to="/requests" className="mt-3 inline-block text-sm text-body hover:underline">
              查看全部申请 →
            </Link>
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="快捷入口">
            <div className="flex flex-col">
              {canRequest && (
                <Shortcut to="/requests/new" title="新建申请" detail="选品类、填明细，金额自动算" />
              )}
              <Shortcut to="/approvals/tasks" title="我的待办" detail="轮到您审批的单子" />
              {canFulfill && (
                <Shortcut
                  to="/fulfillment"
                  title="履约工作台"
                  detail="询价 / 下单 / 收货 / 付款"
                />
              )}
              {isFinanceOrAdmin ? (
                <Shortcut to="/budgets" title="预算看板" detail="总额、预留、已花与流水" />
              ) : (
                <Shortcut to="/suppliers" title="合格供应商" detail="未停用、资质未过期" />
              )}
              <Shortcut to="/chat" title="制度助手" detail="问制度、查依据" />
              {isAdmin && (
                <Shortcut to="/admin/budgets" title="配置预算" detail="部门 × 品类的年度预算" />
              )}
            </div>
          </Card>

          <Card title="概况">
            <dl className="space-y-4">
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">我的申请</dt>
                <dd className="text-[28px] leading-9 font-semibold tabular-nums text-ink">
                  {requests.data ? requests.data.total : "—"}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">待我审批</dt>
                <dd className="text-[28px] leading-9 font-semibold tabular-nums text-ink">
                  {todo.data ? todo.data.total : "—"}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">合格供应商</dt>
                <dd className="text-[28px] leading-9 font-semibold tabular-nums text-ink">
                  {suppliers.data ? suppliers.data.length : "—"}
                </dd>
              </div>
            </dl>
            <p className="mt-3 text-xs text-muted">
              数字按您的可见范围统计；看不到的内容不会计入。
            </p>
            {expiringSuppliers > 0 && (
              <p className="mt-2 text-xs text-warning">
                其中 {expiringSuppliers} 家供应商的资质将在 30 天内到期，请采购部门跟进。
              </p>
            )}
          </Card>
        </div>
      </div>
    </>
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
                ? `后端 ${data.status} · 数据库 ${data.database}${
                    ai.data ? ` · AI ${ai.data.status === "ok" ? "就绪" : "降级"}` : ""
                  }`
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
