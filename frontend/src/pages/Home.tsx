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
import { useSuppliers } from "../api/hooks/useCatalog";
import { describeDependency } from "../lib/aiStatus";
import {
  Badge,
  Card,
  ErrorNote,
  Loading,
  PageHeader,
  RequestStatusBadge,
} from "../components/ui";
import { formatRelative, formatSmartTime } from "../lib/datetime";
import { formatFen } from "../lib/money";
import { canFulfill as canFulfillByRole, canSeeBudgets as canSeeBudgetsByRole } from "../lib/roles";

/** 快捷入口：一个链接 + 一句"点进去干什么"。 */
function Shortcut({ to, title, detail }: { to: string; title: string; detail: string }) {
  return (
    <Link
      to={to}
      className="group flex items-start justify-between gap-3 border-b border-line py-3 last:border-0"
    >
      <span className="min-w-0">
        <span className="block text-sm font-medium text-ink group-hover:underline">{title}</span>
        <span className="mt-0.5 block text-xs text-muted">{detail}</span>
      </span>
      <span aria-hidden="true" className="text-muted transition-transform group-hover:translate-x-0.5">
        →
      </span>
    </Link>
  );
}

function Workbench() {
  const me = useMe();
  const requests = useRequests({ limit: 5 });
  const todo = useTodoList(5);
  const suppliers = useSuppliers();

  const canRequest = Boolean(me.data?.department_id);
  const isFinanceOrAdmin = canSeeBudgetsByRole(me.data?.roles);
  const isAdmin = Boolean(me.data?.roles.includes("ADMIN"));
  const canFulfill = canFulfillByRole(me.data?.roles);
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

  return (
    <>
      {/* 置顶的注意力条：有活要干的时候，它比任何统计数字都重要 */}
      {todoTotal > 0 && (
        <section className="mb-4 rounded-lg border border-warning/30 bg-warning-bg px-5 py-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-ink">
              有 <span className="font-mono font-semibold">{todoTotal}</span> 条申请等您审批，
              最早的一条 {todoItems[0]?.request.submitted_at
                ? formatRelative(todoItems[0].request.submitted_at) + "提交"
                : ""}
              。
            </p>
            <Link
              to="/approvals/tasks"
              className="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-fg hover:bg-primary-hover"
            >
              去处理
            </Link>
          </div>
          <ul className="mt-3 space-y-1.5">
            {todoItems.slice(0, 3).map((item) => (
              <li key={item.task.id} className="flex items-baseline justify-between gap-3 text-sm">
                <Link to={`/approvals/tasks/${item.task.id}`} className="truncate hover:underline">
                  {item.request.title}
                </Link>
                <span className="shrink-0 font-mono text-xs text-muted">
                  {formatFen(item.request.amount_total_fen)}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="min-w-0 space-y-6">
          <Card
            title="待你处理"
            description="只显示现在轮到您这一级的；别人的待办不会出现在这里。"
          >
            {todo.isPending && <Loading label="加载待办…" />}
            <ErrorNote error={todo.error} />
            {todo.data && todoItems.length === 0 && (
              <p className="text-sm text-muted">
                现在没有待办。审批通过后会出现在这里，也会在顶部提示。
              </p>
            )}
            {todoItems.length > 0 && (
              <ul className="divide-y divide-line">
                {todoItems.map((item) => (
                  <li key={item.task.id} className="flex items-baseline gap-3 py-3 first:pt-0">
                    <div className="min-w-0 flex-1">
                      <Link
                        to={`/approvals/tasks/${item.task.id}`}
                        className="block truncate text-sm font-medium text-ink hover:underline"
                      >
                        {item.request.title}
                      </Link>
                      <p className="mt-0.5 text-xs text-muted">
                        {item.request.code} · {item.request.category_name} ·{" "}
                        {item.request.submitted_at
                          ? formatSmartTime(item.request.submitted_at)
                          : "—"}
                      </p>
                    </div>
                    <div className="shrink-0 text-right">
                      <p className="font-mono text-sm text-ink">
                        {formatFen(item.request.amount_total_fen)}
                      </p>
                      <Badge tone={item.request.urgency === "URGENT" ? "danger" : "neutral"}>
                        {item.request.urgency === "URGENT" ? "加急" : "普通"}
                      </Badge>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {todoTotal > todoItems.length && (
              <Link to="/approvals/tasks" className="mt-3 inline-block text-sm text-body hover:underline">
                查看全部 {todoTotal} 条 →
              </Link>
            )}
          </Card>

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
            {requests.isPending && <Loading label="加载申请…" />}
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
                      <span className="font-mono text-sm text-ink">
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
            <dl className="space-y-3 text-sm">
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">我的申请</dt>
                <dd className="font-mono text-ink">{requests.data ? requests.data.total : "—"}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">待我审批</dt>
                <dd className="font-mono text-ink">{todo.data ? todo.data.total : "—"}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">合格供应商</dt>
                <dd className="font-mono text-ink">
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
    <details open={open} className="rounded-lg border border-line bg-card px-5 py-4 shadow-card">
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
      <div className="mt-3">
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

  return (
    <>
      <PageHeader
        title={me.data ? "工作台" : "环境自检"}
        description={
          me.data
            ? `${me.data.full_name}，这是今天要处理的事。`
            : "确认前端、后端、数据库三层都在位。"
        }
        breadcrumb={[{ label: "首页" }]}
      />

      {me.data ? (
        <>
          <Workbench />
          <div className="mt-6">
            <SystemStatus />
          </div>
        </>
      ) : (
        <SystemStatus open />
      )}
    </>
  );
}
