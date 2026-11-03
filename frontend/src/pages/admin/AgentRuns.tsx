/** Agent 轨迹回放（阶段 4.2，仅 ADMIN）：**这次提问它到底做了什么、每一步花了多久**。
 *
 * ============================ 这一页要回答的问题 ============================
 * Agent 的回答对不对，只有"看着它走一遍"才说得清：
 *
 *   · 它调了哪几个工具、参数是什么   → 才能判断"是查错了，还是答错了"；
 *   · 每一步花了多久 / 多少 token     → 才能说清"慢在哪、贵在哪"；
 *   · 为什么停下来（stop_reason）     → `max_rounds` / `timeout` / `too_many_failures`
 *                                      与"答完了"是四种完全不同的结局。
 *
 * 没有这一页，上面三件事只能翻数据库的 JSONB —— 面试里讲"可观测"就变成了空话。
 *
 * ============================ 两条边界（与后端一致） ============================
 * 1. **只读**：轨迹的写入口只有 Agent 循环自己。管理端不许改，也不提供"重跑"按钮 ——
 *    重跑会真的花钱，而且会与真实会话的上下文错位。
 * 2. `duration_ms` / `total_tokens` 可能是 `None`（拿不到用量就不估算）：
 *    显示"未上报"，**不显示 0** —— 0 会被读成"没有成本"。
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { request } from "../../api/client";
import { formatDateTime } from "../../lib/datetime";
import {
  Badge,
  Button,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  HintNote,
  Loading,
  PageHeader,
  Row,
  Table,
} from "../../components/ui";

// ================================================================ 类型（与后端形状一一对应）

type RunStatus = "RUNNING" | "FINISHED" | "INTERRUPTED" | "FAILED";

type RunStep = {
  round: number;
  /** tool_call / tool_result / answer / guard */
  kind: string;
  detail: string;
  tool: string | null;
  arguments: string | null;
  /** 拿不到就是 null（不估算） */
  duration_ms: number | null;
  total_tokens: number | null;
};

type RunRow = {
  id: string;
  session_id: string;
  actor_id: string;
  question: string;
  status: RunStatus;
  stop_reason: string | null;
  answer: string | null;
  steps: number;
  created_at: string;
  updated_at: string;
};

type RunList = { rows: RunRow[]; total: number };

type RunDetail = RunRow & { steps_detail: RunStep[] };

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

function when(iso: string): string {
  // 后端给的是带时区的 ISO；统一走 lib/datetime（与其它页同一套显示口径）
  return formatDateTime(iso);
}

function ms(value: number | null): string {
  if (value === null || value === undefined) return "未上报";
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(2)} s`;
}

function tokens(value: number | null): string {
  if (value === null || value === undefined) return "未上报";
  return value.toLocaleString("zh-CN");
}

// ================================================================ 数据

function useRuns() {
  return useQuery({
    queryKey: ["admin", "agent-runs"],
    queryFn: () => request<RunList>("/api/v1/admin/agent-runs?limit=50"),
    // 有跑着的就每 5 秒刷一次：否则用户盯着一条"运行中"的记录，
    // 不知道它是还在跑还是已经卡死了。
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.rows.some((row) => row.status === "RUNNING") ? 5_000 : false;
    },
  });
}

function useRunDetail(id: string | null) {
  return useQuery({
    queryKey: ["admin", "agent-runs", id],
    queryFn: () => request<RunDetail>(`/api/v1/admin/agent-runs/${id}`),
    enabled: id !== null,
  });
}

// ================================================================ 页面

export default function AdminAgentRuns() {
  const runs = useRuns();
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useRunDetail(selected);
  // 轨迹卡在列表下方：点「回放」后不滚过去，用户会以为没点上。
  const detailRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (selected !== null) detailRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [selected]);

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

      {runs.isPending ? <Loading label="正在读取运行记录…" /> : null}
      {runs.error ? <ErrorNote error={runs.error} /> : null}

      {runs.data ? (
        <div className="space-y-6">
          <HintNote>
            「耗时」「token」拿不到时显示<strong>未上报</strong>，不是 0 ——
            估算值一旦混进真实用量，"这次提问花了多少"就成了一笔算不清的账。
          </HintNote>

          <Card
            title="最近运行"
            description={`共 ${runs.data.total} 次；点「回放」看完整轨迹（只列最近 50 次）。`}
            action={
              <Button
                variant="ghost"
                size="sm"
                disabled={runs.isFetching}
                onClick={() => void runs.refetch()}
              >
                {runs.isFetching ? "刷新中…" : "刷新"}
              </Button>
            }
          >
            {runs.data.rows.length === 0 ? (
              <EmptyState>
                还没有 Agent 运行记录。到「制度助手」问一个需要调工具的问题就会出现。
              </EmptyState>
            ) : (
              <Table caption="Agent 运行列表" sticky dense head={["时间", "提问", "状态", "停止原因", "步数", ""]}>
                {runs.data.rows.map((run) => {
                  const style =
                    STATUS_STYLE[run.status] ?? {
                      label: run.status,
                      tone: "neutral" as const,
                    };
                  return (
                    <Row key={run.id}>
                      <Cell className="whitespace-nowrap text-xs">{when(run.created_at)}</Cell>
                      <Cell className="max-w-sm">
                        <span className="block truncate">{run.question}</span>
                      </Cell>
                      <Cell>
                        <Badge tone={style.tone}>{style.label}</Badge>
                      </Cell>
                      <Cell className="text-xs text-muted">
                        {run.stop_reason ? (STOP_LABEL[run.stop_reason] ?? run.stop_reason) : "—"}
                      </Cell>
                      <Cell className="tabular-nums">{run.steps}</Cell>
                      <Cell>
                        <button
                          type="button"
                          className="text-xs underline decoration-dotted hover:text-accent"
                          onClick={() => setSelected(run.id)}
                        >
                          回放
                        </button>
                      </Cell>
                    </Row>
                  );
                })}
              </Table>
            )}
          </Card>

          {selected ? (
            <div ref={detailRef} className="scroll-mt-24">
              <Card
                title="这次运行"
                description="按发生顺序列出每一步。栏位为空表示这次运行没有那项数据。"
              >
              <div data-testid="run-detail">
                {detail.isPending ? <Loading label="正在读取轨迹…" /> : null}
                {detail.error ? <ErrorNote error={detail.error} /> : null}
                {detail.data ? (
                  <>
                    <dl className="mb-4 grid gap-2 text-sm sm:grid-cols-2">
                      <div>
                        <dt className="text-xs text-faint">提问</dt>
                        <dd>{detail.data.question}</dd>
                      </div>
                      <div>
                        <dt className="text-xs text-faint">停止原因</dt>
                        <dd>
                          {detail.data.stop_reason
                            ? (STOP_LABEL[detail.data.stop_reason] ?? detail.data.stop_reason)
                            : "—"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-xs text-faint">开始</dt>
                        <dd>{when(detail.data.created_at)}</dd>
                      </div>
                      <div>
                        <dt className="text-xs text-faint">最后更新</dt>
                        <dd>{when(detail.data.updated_at)}</dd>
                      </div>
                    </dl>

                    <div data-testid="run-steps">
                      <Table caption="单次运行的步骤" dense head={["轮", "步骤", "内容", "工具", "耗时", "token"]}>
                        {detail.data.steps_detail.map((step, index) => (
                          <Row key={`${step.round}-${index}`}>
                            <Cell className="tabular-nums">{step.round}</Cell>
                            <Cell className="whitespace-nowrap text-xs">
                              {KIND_LABEL[step.kind] ?? step.kind}
                            </Cell>
                            <Cell className="max-w-md">
                              <span className="block">{step.detail}</span>
                              {step.arguments ? (
                                <span
                                  className="mt-1 block break-all font-mono text-xs text-faint"
                                  title={step.arguments}
                                >
                                  {step.arguments}
                                </span>
                              ) : null}
                            </Cell>
                            <Cell className="font-mono text-xs">{step.tool ?? "—"}</Cell>
                            <Cell className="whitespace-nowrap tabular-nums text-xs">
                              {ms(step.duration_ms)}
                            </Cell>
                            <Cell className="whitespace-nowrap tabular-nums text-xs">
                              {tokens(step.total_tokens)}
                            </Cell>
                          </Row>
                        ))}
                      </Table>
                    </div>

                    {detail.data.answer ? (
                      <div className="mt-4">
                        <div className="text-xs text-faint">最终回答</div>
                        <p className="mt-1 whitespace-pre-wrap text-sm">{detail.data.answer}</p>
                      </div>
                    ) : null}
                  </>
                ) : null}
              </div>
              </Card>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
