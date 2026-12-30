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

  it("模拟无阻断也不自动发布，需手动确认后才调发布接口（2A.11）", async () => {
    simulate.mockResolvedValue(CLEAN_SIMULATION);
    update.mockResolvedValue({ ...CATEGORY, version: 2 });
    render(<Harness />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("CAT-OFFICE")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "编辑策略" }).click();
    await page.getByRole("button", { name: "保存策略" }).click();

    // 模拟通过：停在"展示影响"，发布接口还没被调
    await vi.waitFor(async () => {
      await expect.element(page.getByRole("button", { name: "确认发布" })).toBeInTheDocument();
    });
    expect(update).not.toHaveBeenCalled();

    await page.getByRole("button", { name: "确认发布" }).click();
    await vi.waitFor(async () => {
      expect(update).toHaveBeenCalledTimes(1);
    });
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
      await expect.element(page.getByRole("button", { name: "确认发布" })).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "确认发布" }).click();
    await vi.waitFor(async () => {
      await expect.element(page.getByText("审批策略已被他人发布（当前版本 2）")).toBeInTheDocument();
    });
    expect(page.getByRole("button", { name: "保存策略" }).element()).toBeTruthy();
  });

  it("会签/加急级等非简单形状拒绝进表单，避免保存时被静默改写", async () => {
    // 这个形状表单表达不了：mode ALL 会签 + urgency_extra_step 加急级。
    // 保存会固定写 SINGLE 并丢弃加急级 —— 所以入口必须直接拒绝。
    const countersign: Category = {
      ...CATEGORY,
      id: "10000000-0000-4000-8000-000000000002",
      code: "CAT-COUNTERSIGN",
      approval_policy: {
        steps: [
          {
            order: 10,
            role: "DEPT_MANAGER",
            mode: "ALL",
            when: { gte: ["amount_fen", 0] },
          },
        ],
        skip_when_framework_contract: false,
        urgency_extra_step: {
          order: 99,
          role: "GM",
          mode: "SINGLE",
          when: { gte: ["amount_fen", 0] },
        },
      },
    };
    vi.mocked(api.adminListCategories).mockResolvedValue([countersign]);
    render(<Harness />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("CAT-COUNTERSIGN")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "编辑策略" }).click();

    await vi.waitFor(() => {
      // toast 是整句文案（带前后缀），按正文包含断言而不是按元素精确匹配
      expect(document.body.textContent).toContain("为避免静默改写审批链");
    });
    // 弹窗没开：保存按钮（在对话框里）不存在
    expect(page.getByRole("button", { name: "保存策略" }).query()).toBeFalsy();
    expect(update).not.toHaveBeenCalled();
  });
});
