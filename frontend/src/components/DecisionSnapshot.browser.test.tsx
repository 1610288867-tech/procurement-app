import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { render } from "vitest-browser-react";
import { page } from "vitest/browser";
import { describe, expect, it, vi } from "vitest";

import type { DecisionDetailOut } from "../api/generated/types.gen";
import { DecisionSnapshot } from "./DecisionSnapshot";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      decision: vi.fn(async (): Promise<DecisionDetailOut> => DECISION),
    },
  };
});

const DECISION: DecisionDetailOut = {
  request_id: "10000000-0000-4000-8000-000000000001",
  policy_version: 4,
  engine_version: "approval-engine/v2",
  input_snapshot: {},
  policy_snapshot: {},
  policy_snapshot_schema_version: 1,
  clause_snapshots: [],
  original_chain: [{ order: 1, role: "DEPT_MANAGER", mode: "SINGLE" }],
  planned_chain: [{ order: 1, role: "DEPT_MANAGER", mode: "SINGLE" }],
  current_chain: [{ order: 1, role: "DEPT_MANAGER", mode: "SINGLE", status: "PENDING" }],
  actual_chain: [{ order: 1, role: "DEPT_MANAGER", mode: "SINGLE", status: "APPROVED" }],
  divergence: null,
  replay_compatibility: "COMPATIBLE",
  created_at: "2026-12-09T10:00:00Z",
};

function Harness({ isAdmin = true }: { isAdmin?: boolean }) {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <DecisionSnapshot requestId={DECISION.request_id} isAdmin={isAdmin} />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("申请详情决策快照（浏览器）", () => {
  it("显示提交时口径并保留工作台跳转", async () => {
    render(<Harness />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("决策快照")).toBeInTheDocument();
      await expect.element(page.getByText("第 4 版")).toBeInTheDocument();
      await expect.element(page.getByText("计划与实际没有角色差异")).toBeInTheDocument();
      await expect
        .element(page.getByRole("link", { name: "打开内控决策工作台" }))
        .toBeInTheDocument();
    });
  });

  it("非管理员仍能看快照，但不给管理端入口", async () => {
    render(<Harness isAdmin={false} />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("决策快照")).toBeInTheDocument();
    });
    try {
      await page.getByRole("link", { name: "打开内控决策工作台" }).element();
      throw new Error("管理员入口不应出现");
    } catch (error) {
      expect((error as Error).message).not.toBe("管理员入口不应出现");
    }
  });
});
