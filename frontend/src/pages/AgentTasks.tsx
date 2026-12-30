import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import type { ChangeEvent } from "react";

import { request } from "../api/client";
import { formatDateTime } from "../lib/datetime";
import { useIdempotencyKey } from "../lib/idempotency";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  PageHeader,
  SkeletonTable,
} from "../components/ui";
import {
  mergeEventNotifications,
  type EventNotification,
} from "./eventNotifications";

type AgentTaskNotification = {
  notification_id: string;
  task_id: string;
  title: string | null;
  event_type: string;
  status: string;
  created_at: string;
};

export function mergeTaskNotifications(
  current: AgentTaskNotification[],
  fresh: AgentTaskNotification[],
): AgentTaskNotification[] {
  const merged = new Map(current.map((item) => [item.notification_id, item]));
  for (const item of fresh) {
    if (!merged.has(item.notification_id)) merged.set(item.notification_id, item);
  }
  return [...merged.values()].sort((left, right) =>
    right.created_at.localeCompare(left.created_at),
  );
}

type AgentTask = {
  id: string;
  title: string;
  question: string;
  status: string;
  attempts: number;
  version: number;
  result: Record<string, unknown> | null;
  failure_reason: string | null;
  created_at: string;
};

const STATUS: Record<string, { label: string; tone: "neutral" | "success" | "warning" | "danger" }> = {
  QUEUED: { label: "排队中", tone: "neutral" },
  RUNNING: { label: "运行中", tone: "warning" },
  WAITING_INPUT: { label: "等待输入", tone: "warning" },
  CANCELLING: { label: "取消中", tone: "warning" },
  CANCELLED: { label: "已取消", tone: "neutral" },
  SUCCEEDED: { label: "已完成", tone: "success" },
  FAILED: { label: "失败", tone: "danger" },
};

const EVENT_STATUS: Record<string, { label: string; tone: "neutral" | "success" | "warning" | "danger" }> = {
  INFO: { label: "已更新", tone: "neutral" },
  NEEDS_ATTENTION: { label: "需要处理", tone: "danger" },
  SUCCEEDED: { label: "已完成", tone: "success" },
  FAILED: { label: "失败", tone: "danger" },
};

/** 这些状态还会自己变化：RUNNING/QUEUED 由 worker 推进，
 *  CANCELLING 要等 worker 确认取消 —— 有它们在列表里就继续轮询（2B.8 / #29）。
 *  之前漏了 CANCELLING：点了「取消」之后列表停在"取消中"永不变成"已取消"，
 *  用户只能手动刷新才能看到结果。 */
export function agentTaskNeedsPolling(
  tasks: ReadonlyArray<{ status: string }> | undefined,
): boolean {
  return (
    tasks?.some(
      (task) =>
        task.status === "RUNNING" ||
        task.status === "QUEUED" ||
        task.status === "CANCELLING",
    ) ?? false
  );
}

/** 尝试次数的统一口径（2B.8 / #29）：
 *  `attempts` 是**已经失败重试了几次**（0 = 从没重试过）。
 *  从没跑过（QUEUED 且 0）就说"等待执行"，不编造"第 1 次尝试"；
 *  其余显示"第 N 次尝试"，N = attempts + 1（正在进行的这次也算一次）。 */
export function agentTaskAttemptsLabel(task: { status: string; attempts: number }): string {
  if (task.status === "QUEUED" && task.attempts === 0) return "等待执行";
  return `第 ${task.attempts + 1} 次尝试`;
}

export default function AgentTasks() {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState("");
  const [question, setQuestion] = useState("");
  const tasks = useQuery({
    queryKey: ["agent-tasks"],
    queryFn: () => request<{ items: AgentTask[]; total: number }>("/api/v1/agent-tasks?limit=50"),
    refetchInterval: (query) =>
      agentTaskNeedsPolling(query.state.data?.items) ? 3_000 : false,
  });
  const nextNotificationSeq = useRef(0);
  const [notifications, setNotifications] = useState<AgentTaskNotification[]>([]);
  const nextEventSeq = useRef(0);
  const [eventNotifications, setEventNotifications] = useState<EventNotification[]>([]);
  useQuery({
    queryKey: ["agent-task-notifications"],
    queryFn: async () => {
      const page = await request<{
        items: AgentTaskNotification[];
        next_seq: number;
        has_more: boolean;
      }>(`/api/v1/agent-tasks/notifications?after_seq=${nextNotificationSeq.current}`);
      setNotifications((current) => mergeTaskNotifications(current, page.items));
      nextNotificationSeq.current = Math.max(nextNotificationSeq.current, page.next_seq);
      return page;
    },
    refetchInterval: 3_000,
  });
  useQuery({
    queryKey: ["event-notifications"],
    queryFn: async () => {
      const page = await request<{
        items: EventNotification[];
        next_seq: number;
        has_more: boolean;
      }>(`/api/v1/event-notifications?after_seq=${nextEventSeq.current}`);
      setEventNotifications((current) =>
        mergeEventNotifications(current, page.items),
      );
      nextEventSeq.current = Math.max(nextEventSeq.current, page.next_seq);
      return page;
    },
    refetchInterval: 10_000,
  });
  // 幂等键：键在**提交前**生成一次，成功后才轮换；失败时保留同一把 ——
  // 超时后的重试必须让服务端认成"同一件事"。上一版在 mutationFn 里现生成
  // `crypto.randomUUID()`：每次重试都是新键，等于没有幂等；
  // 且 randomUUID 只在安全上下文可用（HTTP 直连会直接抛）。
  const [startKey, rotateStartKey] = useIdempotencyKey();
  // 取消失败的提示：不提示的话用户点了"取消"什么都没发生 —— 而运行中任务
  // 的版本随心跳不断变化，409（状态刚变）是最常见的失败原因。
  const [cancelError, setCancelError] = useState<Error | null>(null);
  const start = useMutation({
    mutationFn: () =>
      request<AgentTask>("/api/v1/agent-tasks", {
        method: "POST",
        headers: { "Idempotency-Key": startKey },
        body: JSON.stringify({ title, question }),
      }),
    onSuccess: () => {
      setTitle("");
      setQuestion("");
      rotateStartKey();
      void queryClient.invalidateQueries({ queryKey: ["agent-tasks"] });
    },
  });
  const cancel = useMutation({
    mutationFn: (task: AgentTask) =>
      request<AgentTask>(`/api/v1/agent-tasks/${task.id}/cancel`, {
        method: "POST",
        body: JSON.stringify({ version: task.version }),
      }),
    onSuccess: () => {
      setCancelError(null);
      void queryClient.invalidateQueries({ queryKey: ["agent-tasks"] });
    },
    onError: (error) => {
      const detail = error instanceof Error ? error.message : "请求没有成功";
      setCancelError(
        new Error(
          `${detail} —— 任务状态可能刚发生变化，请刷新列表后再试一次。`,
        ),
      );
    },
  });

  return (
    <div data-testid="agent-tasks" className="space-y-5">
      <PageHeader
        title="Agent 任务中心"
        description="启动异步只读分析任务；提交后立即返回，状态由持久任务队列推进。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "Agent 任务" }]}
      />

      <Card title="新建任务" description="Worker 只执行只读业务问答，不审批、不付款、不建单。">
        <form
          className="grid gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            start.mutate();
          }}
        >
          <input
            required
            value={title}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setTitle(event.target.value)
            }
            placeholder="任务标题"
            className="w-full rounded-lg border border-line bg-card px-3 py-2 text-sm"
          />
          <textarea
            required
            minLength={2}
            maxLength={4000}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            className="min-h-24 rounded-lg border border-line bg-card p-3 text-sm"
            placeholder="例如：汇总我最近一周的申请和待办风险。"
          />
          <div className="flex items-center gap-3">
            <Button type="submit" loading={start.isPending}>
              启动任务
            </Button>
            <ErrorNote error={start.error ?? tasks.error} />
          </div>
        </form>
      </Card>

      <Card
        title="任务通知"
        description="同一任务只保留最新状态；按通知水位增量接收，刷新和重放不重复展示。"
      >
        {notifications.length === 0 ? (
          <EmptyState>还没有任务完成、失败、取消或等待输入的通知。</EmptyState>
        ) : (
          <ol className="space-y-2" data-testid="agent-task-notification-list">
            {notifications.map((item) => {
              const style = STATUS[item.status] ?? {
                label: item.status,
                tone: "neutral" as const,
              };
              return (
                <li
                  key={item.notification_id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-section p-3 text-sm"
                  data-testid={`agent-task-notification-${item.notification_id}`}
                >
                  <span>
                    {item.title ?? `任务 ${item.task_id.slice(0, 8)}`} · {formatDateTime(item.created_at)}
                  </span>
                  <Badge tone={style.tone}>{style.label}</Badge>
                </li>
              );
            })}
          </ol>
        )}
      </Card>

      <Card
        title="业务事件通知"
        description="审批完成/驳回、发票匹配失败和内控偏差告警按白名单投递；只展示与自己相关的低打扰通知。"
      >
        {eventNotifications.length === 0 ? (
          <EmptyState>还没有需要关注的业务事件。</EmptyState>
        ) : (
          <ol className="space-y-2" data-testid="event-notification-list">
            {eventNotifications.map((item) => {
              const style = EVENT_STATUS[item.status] ?? {
                label: item.status,
                tone: "neutral" as const,
              };
              return (
                <li
                  key={item.notification_id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-section p-3 text-sm"
                  data-testid={`event-notification-${item.notification_id}`}
                >
                  <span>
                    {item.title} · {formatDateTime(item.created_at)}
                  </span>
                  <Badge tone={style.tone}>{style.label}</Badge>
                </li>
              );
            })}
          </ol>
        )}
      </Card>

      <Card title="任务列表" description={tasks.data ? `共 ${tasks.data.total} 个任务。` : undefined}>
        {tasks.isPending ? <SkeletonTable rows={5} /> : null}
        <ErrorNote error={cancelError} />
        {tasks.data?.items.length === 0 ? <EmptyState>还没有异步任务。</EmptyState> : null}
        <ol className="space-y-3">
          {tasks.data?.items.map((task) => {
            const style = STATUS[task.status] ?? { label: task.status, tone: "neutral" as const };
            const cancellable = task.status === "QUEUED" || task.status === "RUNNING";
            return (
              <li key={task.id} className="rounded-lg border border-line bg-card p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-ink">{task.title}</p>
                    <p className="mt-1 text-xs text-muted">
                      {formatDateTime(task.created_at)} · {agentTaskAttemptsLabel(task)}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge tone={style.tone}>{style.label}</Badge>
                    {cancellable ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        loading={cancel.isPending && cancel.variables?.id === task.id}
                        onClick={() => cancel.mutate(task)}
                      >
                        取消
                      </Button>
                    ) : null}
                  </div>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm text-body">{task.question}</p>
                {task.result ? (
                  <details className="mt-2">
                    <summary className="cursor-pointer text-xs text-muted">查看结果</summary>
                    <pre className="mt-1 max-h-48 overflow-auto rounded bg-section p-2 text-xs">
                      {JSON.stringify(task.result, null, 2)}
                    </pre>
                  </details>
                ) : null}
                {task.failure_reason ? (
                  <p className="mt-2 text-sm text-danger">{task.failure_reason}</p>
                ) : null}
              </li>
            );
          })}
        </ol>
      </Card>
    </div>
  );
}
