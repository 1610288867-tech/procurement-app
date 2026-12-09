import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { render } from "vitest-browser-react";
import { page } from "vitest/browser";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "../../api/client";
import type { Category } from "../../api/client";
import type { PolicySimulationOut } from "../../api/generated/types.gen";
import { FeedbackProvider } from "../../components/Feedback";
import AdminCategories from "./Categories";

const CATEGORY: Category = {
  id: "10000000-0000-4000-8000-000000000001",
  name: "办公用品",
  code: "CAT-OFFICE",
  form_schema: {},
  approval_policy: {
    steps: [
      {
        order: 10,
        role: "DEPT_MANAGER",
        mode: "SINGLE",
        when: { gte: ["amount_fen", 0] },
      },
      {
        order: 20,
        role: "DEPT_HEAD",
        mode: "SINGLE",
        when: { gte: ["amount_fen", 1_000_000] },
      },
    ],
    skip_when_framework_contract: false,
    urgency_extra_step: null,
  },
  version: 1,
  active: true,
};

const CLEAN_SIMULATION: PolicySimulationOut = {
  scenario_results: [],
  changes: [],
  issues: [],
};

const BLOCKED_SIMULATION: PolicySimulationOut = {
  scenario_results: [],
  changes: [],
  issues: [
    {
      policy: "CANDIDATE",
      kind: "EMPTY_CHAIN",
      detail: "策略在此场景算出的审批链为空",
      scenario_key: "normal@0",
      role: null,
    },
  ],
};

vi.spyOn(api, "adminListCategories").mockResolvedValue([CATEGORY]);
const simulate = vi.spyOn(api, "simulateApprovalPolicy");
const update = vi.spyOn(api, "adminUpdateApprovalPolicy");

function Harness() {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <FeedbackProvider>
        <MemoryRouter>
          <AdminCategories />
        </MemoryRouter>
      </FeedbackProvider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.mocked(api.adminListCategories).mockClear();
  simulate.mockReset();
  update.mockReset();
});

describe("品类策略发布前模拟（浏览器）", () => {
  it("存在阻断问题时只展示模拟结论，不调用发布接口", async () => {
    simulate.mockResolvedValue(BLOCKED_SIMULATION);
    render(<Harness />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("CAT-OFFICE")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "编辑策略" }).click();
    await page.getByRole("button", { name: "保存策略" }).click();

    await vi.waitFor(async () => {
      await expect.element(page.getByText("发现 1 个发布阻断问题")).toBeInTheDocument();
      expect(document.body.textContent).toContain("策略在此场景算出的审批链为空");
    });
    expect(update).not.toHaveBeenCalled();
  });

  it("发布 409 时弹窗和编辑内容保留", async () => {
    simulate.mockResolvedValue(CLEAN_SIMULATION);
    update.mockRejectedValue(new ApiError("审批策略已被他人发布（当前版本 2）", 409));
    render(<Harness />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("CAT-OFFICE")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "编辑策略" }).click();
    await page.getByRole("button", { name: "保存策略" }).click();

    await vi.waitFor(async () => {
      await expect.element(page.getByText("审批策略已被他人发布（当前版本 2）")).toBeInTheDocument();
    });
    expect(page.getByRole("button", { name: "保存策略" }).element()).toBeTruthy();
  });
});
