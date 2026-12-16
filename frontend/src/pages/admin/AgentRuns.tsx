/** Agent 轨迹回放（仅 ADMIN）：**这次提问它到底做了什么、每一步花了多久**。
 *
 * ============================ 这一页要回答的问题 ============================
 * Agent 的回答对不对，只有"看着它走一遍"才说得清：
 *   · 它调了哪几个工具、参数是什么   → 才能判断"是查错了，还是答错了"；
 *   · 每一步花了多久 / 多少 token     → 才能说清"慢在哪、贵在哪"；
 *   · 为什么停下来（stop_reason）     → 与"答完了"是完全不同的结局。
 *
 * ============================ 2026-12 改版：从"两张表"到"列表 + 时间线" ============================
 * 原来点「回放」后详情出现在页面下方，要点一次滚一次。现在**主从布局**：
 * 左列是运行列表（提问 / 状态 / 时间 / 步数），右列直接是选中运行的详情；
 * 状态筛选与翻页走**服务端**（`status/limit/offset`，后端已支持）；
 * 提问关键词在**当前已加载的这一页**里过滤（后端没有全文参数，如实标注）。
 * 每一步渲染成纵向时间线，工具参数默认折叠；最终回答是独立正文区。
 * 窄屏点运行打开全屏详情弹层。
 *
 * ============================ 两条边界（与后端一致） ============================
 * 1. **只读**：不提供"重跑"按钮 —— 重跑会真的花钱，而且会与真实会话上下文错位。
 * 2. `duration_ms` / `total_tokens` 可能是 `null`：显示"未上报"，**不显示 0** ——
 *    0 会被读成"没有成本"。
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Loader2,
  MessageSquareText,
  RefreshCw,
  Wrench,
} from "lucide-react";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import { request } from "../../api/client";
import type {
  AgentRunDetailOut,
  AgentRunListOut,
} from "../../api/generated/types.gen";
import { formatDateTime } from "../../lib/datetime";
import {
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  ErrorNote,
  ListToolbar,
  Loading,
  PageHeader,
  Select,
  SkeletonTable,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";

// ================================================================ 类型（契约供给，2026-12-03 批次 4）

type RunList = AgentRunListOut;
type RunDetail = AgentRunDetailOut;

const STATUS_STYLE: Record<
  string,
  { label: string; tone: "neutral" | "success" | "warning" | "danger" }
> = {
  RUNNING: { label: "进行中", tone: "warning" },
  FINISHED: { label: "已完成", tone: "success" },
  INTERRUPTED: { label: "已中断", tone: "warning" },
  FAILED: { label: "失败", tone: "danger" },
};

const KIND_LABEL: Record<string, string> = {
  tool_call: "调工具",
  tool_result: "工具结果",
  answer: "回答",
  guard: "护栏",
};

const STOP_LABEL: Record<string, string> = {
  answered: "答完了",
  max_rounds: "到轮次上限",
  timeout: "超时",
  too_many_failures: "连续失败",
};

const PAGE_SIZE = 20;

function when(iso: string): string {
  return formatDateTime(iso);
}

function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return "未上报";
  if (value < 1000) return String(Math.round(value)) + " ms";
  return (value / 1000).toFixed(2) + " s";
}

function tokens(value: number | null | undefined): string {
  if (value === null || value === undefined) return "未上报";
  return value.toLocaleString("zh-CN");
}

/** 窄屏判据：lg 断点（1024px）以下详情改走全屏弹层。 */
function useIsNarrow() {
  const [narrow, setNarrow] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 1023px)").matches,
  );
  useEffect(() => {
    const query = window.matchMedia("(max-width: 1023px)");
    const onChange = (event: MediaQueryListEvent) => setNarrow(event.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  return narrow;
}

// ================================================================ 数据

function useRuns(status: string, offset: number) {
  return useQuery({
    queryKey: ["admin", "agent-runs", status, offset],
    queryFn: () => {
      const params = new URLSearchParams();
      if (status) params.set("status", status);
      params.set("limit", String(PAGE_SIZE));
      params.set("offset", String(offset));
      return request<RunList>("/api/v1/admin/agent-runs?" + params.toString());
    },
    // 有跑着的就每 5 秒刷一次：否则用户盯着一条"运行中"的记录，不知道它是还在跑还是卡死了。
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.items.some((row) => row.status === "RUNNING") ? 5_000 : false;
    },
  });
}

function useRunDetail(id: string | null) {
  return useQuery({
    queryKey: ["admin", "agent-runs", id],
    queryFn: () => request<RunDetail>("/api/v1/admin/agent-runs/" + id),
    enabled: id !== null,
  });
}

type AiMetrics = {
  scope: { chat_messages: number; agent_runs: number };
  chat: {
    answers: number;
    model_answers: number;
    refusals: number;
    failures: number;
    citation_problem_messages: number;
    retrieval_ms: { average: number | null; unknown_count: number };
    model_ms: { average: number | null; unknown_count: number };
    prompt_tokens: { total: number | null; unknown_count: number };
    completion_tokens: { total: number | null; unknown_count: number };
    estimated_cost_micros: { total: number | null; unknown_count: number };
  };
  agent: {
    runs: number;
    model_retries: number;
    cached_input_tokens: { total: number | null; unknown_count: number };
    tools: Array<{ name: string; calls: number; failures: number }>;
    stop_reasons: Array<{ key: string; count: number }>;
  };
};

function useAiMetrics() {
  return useQuery({
    queryKey: ["admin", "ai-metrics"],
    queryFn: () => request<AiMetrics>("/api/v1/admin/ai-metrics"),
  });
}

function MetricsPanel() {
  const metrics = useAiMetrics();
  if (metrics.isPending) return <Loading label="正在读取 AI 指标…" />;
  if (metrics.error) return <ErrorNote error={metrics.error} />;
  if (!metrics.data) return null;
  const body = metrics.data;
  return (
    <Card
      title="AI 观测（最近 1000）"
      description="回答质量、延迟、token、成本与工具失败的一页口径。"
    >
      <dl
        data-testid="ai-metrics"
        className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2 xl:grid-cols-4"
      >
        <div>
          <dt className="text-xs text-muted">回答 / 模型回答</dt>
          <dd className="tabular-nums text-ink">
            {body.chat.answers} / {body.chat.model_answers}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">拒答 / 失败</dt>
          <dd className="tabular-nums text-ink">
            {body.chat.refusals} / {body.chat.failures}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">平均检索 / 模型延迟</dt>
          <dd className="tabular-nums text-ink">
            {body.chat.retrieval_ms.average === null
              ? "未上报"
              : `${Math.round(body.chat.retrieval_ms.average)} ms`}{" "}
            /{" "}
            {body.chat.model_ms.average === null
              ? "未上报"
              : `${Math.round(body.chat.model_ms.average)} ms`}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">Prompt / Completion token</dt>
          <dd className="tabular-nums text-ink">
            {body.chat.prompt_tokens.total === null
              ? "未上报"
              : body.chat.prompt_tokens.total.toLocaleString("zh-CN")}{" "}
            /{" "}
            {body.chat.completion_tokens.total === null
              ? "未上报"
              : body.chat.completion_tokens.total.toLocaleString("zh-CN")}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">模型重试</dt>
          <dd className="tabular-nums text-ink">{body.agent.model_retries}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted">缓存输入 token</dt>
          <dd className="tabular-nums text-ink">
            {body.agent.cached_input_tokens.total === null
              ? "未上报"
              : body.agent.cached_input_tokens.total.toLocaleString("zh-CN")}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">工具失败</dt>
          <dd className="tabular-nums text-ink">
            {body.agent.tools.reduce((sum, item) => sum + item.failures, 0)}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">引用问题回答</dt>
          <dd className="tabular-nums text-ink">
            {body.chat.citation_problem_messages}
          </dd>
        </div>
      </dl>
      <p className="mt-3 text-xs text-faint">
        未上报表示上游没有返回该项数据；面板不用 0 冒充未知。范围：最近{" "}
        {body.scope.chat_messages} 条回答、{body.scope.agent_runs} 次 Agent 运行。
      </p>
    </Card>
  );
}

// ================================================================ 时间线

/** 步骤种类 → 时间线节点样式。RUNNING 中只有最后一个节点在呼吸。 */
function StepNode({ kind, pending }: { kind: string; pending: boolean }) {
  const base = "flex h-7 w-7 shrink-0 items-center justify-center rounded-full border ";
  if (kind === "tool_call") {
    return (
      <span
        className={
          base +
          (pending
            ? "border-warning/40 bg-warning-bg text-warning pulse-soft"
            : "border-line bg-card text-muted")
        }
      >
        {pending ? (
          <Loader2 aria-hidden="true" className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Wrench aria-hidden="true" className="h-3.5 w-3.5" />
        )}
      </span>
    );
  }
  if (kind === "guard") {
    return (
      <span className={base + "border-warning/40 bg-warning-bg text-warning"}>
        <AlertTriangle aria-hidden="true" className="h-3.5 w-3.5" />
      </span>
    );
  }
  if (kind === "answer") {
    return (
      <span className={base + "border-primary/30 bg-accent-bg text-primary"}>
        <MessageSquareText aria-hidden="true" className="h-3.5 w-3.5" />
      </span>
    );
  }
  return (
    <span className={base + "border-success/30 bg-success-bg text-success"}>
      <CheckCircle2 aria-hidden="true" className="h-3.5 w-3.5" />
    </span>
  );
}

/** 单次运行的完整详情（桌面在右列，窄屏在全屏弹层）。 */
function RunDetailPanel({ detail }: { detail: RunDetail }) {
  const steps = detail.steps_detail ?? [];
  const durations = steps.map((step) => step.duration_ms).filter((value) => value !== null);
  const tokenCounts = steps.map((step) => step.total_tokens).filter((value) => value !== null);
  const style = STATUS_STYLE[detail.status] ?? { label: detail.status, tone: "neutral" as const };

  return (
    <div data-testid="run-detail" className="space-y-5">
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">状态</dt>
          <dd>
            <Badge tone={style.tone}>{style.label}</Badge>
          </dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">停止原因</dt>
          <dd className="text-body">
            {detail.stop_reason ? (STOP_LABEL[detail.stop_reason] ?? detail.stop_reason) : "—"}
          </dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">开始</dt>
          <dd className="whitespace-nowrap text-body">{when(detail.created_at)}</dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">最后更新</dt>
          <dd className="whitespace-nowrap text-body">{when(detail.updated_at)}</dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">总耗时</dt>
          <dd className="whitespace-nowrap tabular-nums text-body">
            {durations.length > 0
              ? ms(durations.reduce<number>((sum, value) => sum + (value ?? 0), 0))
              : "未上报"}
          </dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="text-xs text-muted">Token</dt>
          <dd className="whitespace-nowrap tabular-nums text-body">
            {tokenCounts.length > 0
              ? tokens(tokenCounts.reduce<number>((sum, value) => sum + (value ?? 0), 0))
              : "未上报"}
          </dd>
        </div>
      </dl>
      <p className="text-sm text-muted">
        <span className="text-faint">提问：</span>
        {detail.question}
      </p>
      <p className="text-xs text-faint">
        「未上报」表示后端没有拿到该项用量 —— 显示 0 会被读成"没有成本"。
      </p>

      <div data-testid="run-steps">
        <p className="mb-3 text-xs font-medium tracking-wide text-muted">步骤时间线</p>
        {steps.length === 0 ? (
          <p className="text-sm text-muted">这次运行没有记录到步骤。</p>
        ) : (
          <ol className="space-y-0">
            {steps.map((step, index) => {
              const isLast = index === steps.length - 1;
              const pending = isLast && detail.status === "RUNNING" && step.kind === "tool_call";
              return (
                <li key={step.round + "-" + index} className="flex gap-3">
                  <div className="flex flex-col items-center">
                    <StepNode kind={step.kind} pending={pending} />
                    {!isLast && <span aria-hidden="true" className="my-1 w-px flex-1 bg-line" />}
                  </div>
                  <div className={"min-w-0 flex-1 " + (isLast ? "pb-1" : "pb-4")}>
                    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                      <span className="text-sm font-medium text-ink">
                        {KIND_LABEL[step.kind] ?? step.kind}
                        {step.tool ? "：" + step.tool : ""}
                      </span>
                      <span className="whitespace-nowrap text-xs tabular-nums text-faint">
                        第 {step.round} 轮 · {ms(step.duration_ms)} · {tokens(step.total_tokens)}
                      </span>
                    </div>
                    <p className="mt-1 break-words text-sm text-body">{step.detail}</p>
                    {step.arguments ? (
                      <details className="mt-1.5">
                        <summary className="cursor-pointer text-xs text-muted hover:text-body">
                          工具参数
                        </summary>
                        <pre className="mt-1 max-h-40 overflow-auto rounded-md bg-section p-2 font-mono text-xs text-body">
                          {step.arguments}
                        </pre>
                      </details>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </div>

      {detail.answer ? (
        <div className="rounded-lg border border-line bg-card p-4">
          <p className="text-xs font-medium tracking-wide text-muted">最终回答</p>
          <p className="mt-2 whitespace-pre-wrap text-sm leading-[22px] text-body">
            {detail.answer}
          </p>
        </div>
      ) : null}
    </div>
  );
}

// ================================================================ 页面

export default function AdminAgentRuns() {
  const [statusFilter, setStatusFilter] = useState("");
  const [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const narrow = useIsNarrow();

  const offset = (page - 1) * PAGE_SIZE;
  const runs = useRuns(statusFilter, offset);
  const detail = useRunDetail(selectedId);

  // 提问关键词：**在当前已加载的这一页里过滤**。后端没有全文检索参数，
  // 这里如实按"当前页内过滤"工作，不假装它是全量搜索。
  const visibleRows = useMemo(() => {
    const rows = runs.data?.items ?? [];
    const value = keyword.trim().toLowerCase();
    if (!value) return rows;
    return rows.filter((row) => row.question.toLowerCase().includes(value));
  }, [runs.data, keyword]);

  function changeStatus(next: string) {
    setStatusFilter(next);
    setPage(1);
  }
  function changeKeyword(next: string) {
    setKeyword(next);
  }
  function openRun(id: string) {
    setSelectedId(id);
    if (narrow) setDrawerOpen(true);
  }

  const selectedRow = runs.data?.items.find((row) => row.id === selectedId) ?? null;

  return (
    <div data-testid="agent-runs">
      <PageHeader
        title="Agent 轨迹"
        description="每次提问走了几步、调了什么工具、每步花了多久。轨迹只读，改动只在 Agent 循环里发生。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "管理员" },
          { label: "Agent 轨迹" },
        ]}
      />

      <div className="grid gap-5 lg:grid-cols-[minmax(320px,1fr)_minmax(0,1.25fr)]">
        <div className="lg:col-span-2">
          <MetricsPanel />
        </div>

        {/* ---- 左列：运行列表 ---- */}
        <div className="min-w-0">
          <Card title="最近运行" description={runs.data ? "共 " + runs.data.total + " 次。" : undefined}>
            <ListToolbar
              searchValue={keyword}
              onSearchChange={changeKeyword}
              searchPlaceholder="在当前结果中搜提问"
              filters={
                <Select
                  aria-label="按状态筛选"
                  className="w-32"
                  value={statusFilter}
                  onChange={(event) => changeStatus(event.target.value)}
                >
                  <option value="">全部状态</option>
                  {Object.entries(STATUS_STYLE).map(([value, item]) => (
                    <option key={value} value={value}>
                      {item.label}
                    </option>
                  ))}
                </Select>
              }
              actions={
                <Button
                  variant="ghost"
                  size="sm"
                  loading={runs.isFetching}
                  onClick={() => void runs.refetch()}
                >
                  <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />
                  刷新
                </Button>
              }
            />

            {runs.isPending && <SkeletonTable rows={5} />}
            <ErrorNote error={runs.error} />

            {runs.data && runs.data.items.length === 0 && (
              <EmptyState>
                还没有 Agent 运行记录。到「制度助手」问一个需要调工具的问题就会出现。
              </EmptyState>
            )}
            {runs.data && runs.data.items.length > 0 && visibleRows.length === 0 && (
              <EmptyState>当前页没有匹配「{keyword.trim()}」的运行。</EmptyState>
            )}

            {visibleRows.length > 0 && (
              <ul className="space-y-1.5">
                {visibleRows.map((run) => {
                  const style =
                    STATUS_STYLE[run.status] ?? { label: run.status, tone: "neutral" as const };
                  const selected = run.id === selectedId;
                  return (
                    <li key={run.id}>
                      <button
                        type="button"
                        onClick={() => openRun(run.id)}
                        aria-pressed={selected}
                        className={
                          "block w-full rounded-lg px-3 py-2.5 text-left transition-colors duration-150 hover:bg-section/60 " +
                          (selected ? "bg-section" : "")
                        }
                      >
                        <span className="flex items-center justify-between gap-2">
                          <span className={"min-w-0 flex-1 truncate text-sm " + (selected ? "font-medium text-ink" : "text-body")}>
                            {run.question}
                          </span>
                          <ChevronRight aria-hidden="true" className="h-4 w-4 shrink-0 text-faint" />
                        </span>
                        <span className="mt-1 flex items-center gap-2 text-xs text-muted">
                          <Badge tone={style.tone}>{style.label}</Badge>
                          <span className="whitespace-nowrap">{when(run.created_at)}</span>
                          <span className="whitespace-nowrap tabular-nums">{run.steps} 步</span>
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
            {runs.data && runs.data.items.length > 0 && (
              <Pagination page={page} pageSize={PAGE_SIZE} total={runs.data.total} onChange={setPage} />
            )}
          </Card>
        </div>

        {/* ---- 右列：选中运行的详情（桌面）---- */}
        <div className="min-w-0">
          <Card title="这次运行" description="按发生顺序列出每一步。栏位为空表示这次运行没有那项数据。">
            {!selectedId ? (
              <EmptyState>从左侧选一次运行，这里显示它的完整轨迹。</EmptyState>
            ) : detail.isPending ? (
              <Loading label="正在读取轨迹…" />
            ) : detail.error ? (
              <ErrorNote error={detail.error} />
            ) : detail.data ? (
              <RunDetailPanel detail={detail.data} />
            ) : null}
          </Card>
        </div>
      </div>

      {/* ---- 窄屏：详情全屏弹层 ---- */}
      <Dialog
        open={drawerOpen && selectedId !== null}
        onOpenChange={setDrawerOpen}
        width="lg"
        title="这次运行"
        description={selectedRow ? selectedRow.question : undefined}
        footer={
          <DialogPrimitive.Close asChild>
            <Button variant="ghost">关闭</Button>
          </DialogPrimitive.Close>
        }
      >
        {detail.isPending ? <Loading label="正在读取轨迹…" /> : null}
        {detail.error ? <ErrorNote error={detail.error} /> : null}
        {detail.data ? <RunDetailPanel detail={detail.data} /> : null}
      </Dialog>
    </div>
  );
}
