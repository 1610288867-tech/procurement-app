/** 异步任务列表的轮询范围与尝试次数口径（2B.8 / #29，2026-12-22）。
 *
 * 1. `agentTaskNeedsPolling` 把 CANCELLING 也算"还会变"——
 *    之前点了「取消」后列表停在"取消中"，worker 判定完成也不会刷出来。
 * 2. 尝试次数统一口径：从没跑过（QUEUED 且 attempts=0）显示"等待执行"，
 *    不编造"第 1 次尝试"；跑过的显示"第 attempts+1 次"。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  agentTaskAttemptsLabel,
  agentTaskNeedsPolling,
  default as AgentTasks,
} from "./AgentTasks";
import { request } from "../api/client";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    request: vi.fn(),
  };
});

const task = (partial: { id: string; status: string; attempts: number }) => ({
  id: partial.id,
  title: `任务-${partial.id}`,
  question: "问题",
  status: partial.status,
  attempts: partial.attempts,
  version: 1,
  result: null,
  failure_reason: null,
  created_at: "2026-12-22T10:00:00Z",
});

const TASKS = {
  items: [
    task({ id: "cancelling", status: "CANCELLING", attempts: 1 }),
    task({ id: "queued-fresh", status: "QUEUED", attempts: 0 }),
    task({ id: "failed-twice", status: "FAILED", attempts: 2 }),
  ],
  total: 3,
};

vi.mocked(request).mockImplementation(async (path: string) => {
  if (path.startsWith("/api/v1/agent-tasks?")) return TASKS;
  if (path.startsWith("/api/v1/agent-tasks/notifications"))
    return { items: [], next_seq: 0, has_more: false };
  if (path.startsWith("/api/v1/event-notifications"))
    return { items: [], next_seq: 0, has_more: false };
  throw new Error(`测试没准备的请求：${path}`);
});

beforeEach(() => {
  vi.mocked(request).mockClear();
});

function Harness() {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AgentTasks />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("agentTaskNeedsPolling", () => {
  it("RUNNING / QUEUED / CANCELLING 都继续轮询；终态不再轮询", () => {
    expect(agentTaskNeedsPolling([{ status: "RUNNING" }])).toBe(true);
    expect(agentTaskNeedsPolling([{ status: "QUEUED" }])).toBe(true);
    expect(agentTaskNeedsPolling([{ status: "CANCELLING" }])).toBe(true);
    expect(agentTaskNeedsPolling([{ status: "SUCCEEDED" }])).toBe(false);
    expect(agentTaskNeedsPolling([{ status: "CANCELLED" }])).toBe(false);
    expect(agentTaskNeedsPolling(undefined)).toBe(false);
  });
});

describe("agentTaskAttemptsLabel", () => {
  it("没跑过 = 等待执行；跑过 = 第 attempts+1 次", () => {
    expect(agentTaskAttemptsLabel({ status: "QUEUED", attempts: 0 })).toBe("等待执行");
    expect(agentTaskAttemptsLabel({ status: "RUNNING", attempts: 0 })).toBe("第 1 次尝试");
    expect(agentTaskAttemptsLabel({ status: "FAILED", attempts: 2 })).toBe("第 3 次尝试");
    expect(agentTaskAttemptsLabel({ status: "CANCELLING", attempts: 1 })).toBe("第 2 次尝试");
  });
});

describe("任务列表（浏览器）", () => {
  it("取消中的任务可见（轮询会把它刷成已取消），次数口径统一", async () => {
    render(<Harness />);
    await expect.element(page.getByText("任务-cancelling")).toBeInTheDocument();

    await expect.element(page.getByText("取消中")).toBeInTheDocument();
    // 行内文案是"时间 · 等待执行"整段，字符串匹配要按整段或正则
    await expect.element(page.getByText(/· 等待执行$/)).toBeInTheDocument();
    await expect.element(page.getByText(/第 3 次尝试/)).toBeInTheDocument();
  });
});
