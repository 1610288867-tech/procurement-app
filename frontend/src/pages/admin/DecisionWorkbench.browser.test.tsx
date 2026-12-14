import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { render } from "vitest-browser-react";
import { page } from "vitest/browser";
import { describe, expect, it, vi } from "vitest";

import type {
  ClauseListOut,
  DecisionDetailOut,
  DecisionReplayOut,
  DeviationOut,
  PolicyDeviationAnalysisOut,
  PolicyDeviationExplanationOut,
  PolicyDeviationReadModelOut,
  RequestPageOut,
} from "../../api/generated/types.gen";
import DecisionWorkbench from "./DecisionWorkbench";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  const confirmClause = vi.fn(async (id: string) => ({
    ...CLAUSES.rows.find((row) => row.id === id)!,
    confirmed: true,
  }));
  const decision = vi.fn(async () => DECISION);
  const replayDecision = vi.fn(async (): Promise<DecisionReplayOut> => REPLAY);

  return {
    ...actual,
    api: {
      ...actual.api,
      listRequests: vi.fn(async (): Promise<RequestPageOut> => REQUESTS),
      listClauses: vi.fn(async (): Promise<ClauseListOut> => CLAUSES),
      confirmClause,
      policyDeviations: vi.fn(async (): Promise<DeviationOut> => DEVIATIONS),
      policyDeviationAnalysis: vi.fn(
        async (): Promise<PolicyDeviationAnalysisOut> => ANALYSIS,
      ),
      policyDeviationReadModel: vi.fn(
        async (): Promise<PolicyDeviationReadModelOut> => READ_MODEL,
      ),
      explainPolicyDeviations: vi.fn(
        async (): Promise<PolicyDeviationExplanationOut> => EXPLANATION,
      ),
      decision,
      replayDecision,
      controlEvidence: vi.fn(async () => ({
        schema_version: "1",
        generated_at: "2026-12-09T10:00:00Z",
        record: {
          request: {
            status: "OK",
            data: { code: "PR-2026-001", title: "高额设备采购", status: "IN_APPROVAL", items: [] },
          },
          sourcing: { status: "NOT_PRESENT", data: null },
          fulfillment: { status: "NOT_PRESENT", data: null },
          approval: {
            status: "OK",
            data: { policy_version: 4, status: "RUNNING", current_step_order: 1, tasks: [] },
          },
          attachments: { status: "OK", data: [] },
          invoices: { status: "OK", data: [] },
          payments: { status: "OK", data: [] },
          refunds: { status: "OK", data: [] },
          match: { status: "NOT_PRESENT", data: null },
          budget: {
            status: "OK",
            data: { amount_fen: 1000000, reserved_fen: 0, spent_fen: 0, checks: [] },
          },
        },
        releases: [],
      }) as never),
    },
  };
});

const REQUESTS: RequestPageOut = {
  items: [
    {
      id: "10000000-0000-4000-8000-000000000001",
      code: "PR-2026-001",
      requester_id: "20000000-0000-4000-8000-000000000001",
      department_id: "30000000-0000-4000-8000-000000000001",
      category_id: "40000000-0000-4000-8000-000000000001",
      title: "高额设备采购",
      reason: null,
      amount_total_fen: 1_200_000_00,
      urgency: "URGENT",
      status: "IN_APPROVAL",
      version: 2,
      form_data: {},
      needed_on: null,
      created_at: "2026-12-09T10:00:00Z",
      updated_at: "2026-12-09T10:01:00Z",
      submitted_at: "2026-12-09T10:01:00Z",
      closed_at: null,
    },
  ],
  total: 1,
  limit: 20,
  offset: 0,
};

const CLAUSES: ClauseListOut = {
  pending: 1,
  rows: [
    {
      id: "50000000-0000-4000-8000-000000000001",
      clause_key: "RULE-NEW",
      version: 2,
      requirement: "新增条款要求复核",
      source_quote: "新增条款原文",
      required_roles: ["FINANCE"],
      condition: {},
      testable: true,
      testable_reason: null,
      confirmed: false,
      confirmed_at: null,
      effective_from: "2026-12-01T00:00:00Z",
      effective_to: null,
      created_at: "2026-12-01T00:00:00Z",
    },
  ],
};

const DECISION: DecisionDetailOut = {
  request_id: REQUESTS.items[0]!.id,
  policy_version: 4,
  engine_version: "approval-engine/v2",
  input_snapshot: { amount_total_fen: 1_200_000_00, urgency: "URGENT" },
  policy_snapshot: { version: 4 },
  policy_snapshot_schema_version: 1,
  clause_snapshots: [],
  original_chain: [
    { order: 1, role: "DEPT_MANAGER", mode: "SINGLE", source: "POLICY" },
    { order: 2, role: "GM", mode: "ALL", source: "URGENCY" },
  ],
  planned_chain: [
    { order: 1, role: "DEPT_MANAGER", mode: "SINGLE", source: "POLICY" },
    { order: 2, role: "GM", mode: "ALL", source: "URGENCY" },
  ],
  current_chain: [
    { order: 1, role: "DEPT_MANAGER", mode: "SINGLE", status: "APPROVED" },
  ],
  actual_chain: [
    { order: 1, role: "DEPT_MANAGER", mode: "SINGLE", status: "APPROVED" },
    { order: 2, role: "GM", mode: "ALL", status: "PENDING" },
  ],
  divergence: null,
  replay_compatibility: "COMPATIBLE",
  created_at: "2026-12-09T10:01:00Z",
};

const REPLAY: DecisionReplayOut = {
  request_id: REQUESTS.items[0]!.id,
  engine_version: "approval-engine/v2",
  policy_snapshot_schema_version: 1,
  compatible: true,
  replayed: true,
  matches_original: true,
  original_chain: DECISION.original_chain,
  replayed_chain: DECISION.original_chain,
  message: "",
};

const DEVIATIONS: DeviationOut = {
  rows: [
    {
      request_id: REQUESTS.items[0]!.id,
      request_code: "PR-2026-001",
      request_title: "高额设备采购",
      clause_key: "RULE-APPROVE",
      clause_version: 1,
      kind: "MISSING",
      level: "ALERT",
      missing: ["GM"],
      extra: [],
    },
  ],
  alert_count: 1,
  info_count: 0,
  anchored_requests: 1,
  actual_evaluated_requests: 1,
  match_count: 0,
  unknown_anchor_pairs: 2,
  unanchored_requests: 3,
  unverifiable_pairs: 4,
};

const ANALYSIS: PolicyDeviationAnalysisOut = {
  scope: "CURRENT_POLICY_DEVIATIONS",
  headline: "1 条缺级告警，0 条多级记录；覆盖 1 笔申请",
  metrics: {
    alert_count: 1,
    info_count: 0,
    deviation_count: 1,
    actual_evaluated_requests: 1,
    unanchored_requests: 3,
    unknown_anchor_pairs: 2,
    unverifiable_pairs: 4,
  },
  findings: [
    {
      request_id: REQUESTS.items[0]!.id,
      request_code: "PR-2026-001",
      request_title: "高额设备采购",
      clause_key: "RULE-APPROVE",
      clause_version: 1,
      kind: "MISSING",
      level: "ALERT",
      missing: ["GM"],
      missing_labels: ["总经理"],
      extra: [],
      extra_labels: [],
      recommendation: "核查缺失角色的候选人配置。",
      decision_available: true,
      policy_version: 4,
      engine_version: "approval-chain@1",
      planned_roles: ["部门主管", "总经理"],
      actual_roles: ["部门主管"],
      replay_compatibility: "COMPATIBLE",
    },
  ],
  limitations: [
    "UNANCHORED_REQUESTS",
    "UNKNOWN_ANCHOR_PAIRS",
    "UNVERIFIABLE_CLAUSE_PAIRS",
    "不能把 0 条偏差解释为全局合规",
  ],
};

const EXPLANATION: PolicyDeviationExplanationOut = {
  analysis: ANALYSIS,
  explanation: {
    summary: "缺级告警集中在本次测试申请。",
    impact: "缺级可能让内控复核被绕过。",
    recommendations: ["核查 GM 候选人配置。"],
    limitations: ["当前结论只覆盖已评估申请。"],
  },
  model_name: "fake-policy-explainer",
  used_model: true,
  usage: { prompt_tokens: 12, completion_tokens: 34, model: "fake-policy-explainer" },
};

const READ_MODEL: PolicyDeviationReadModelOut = {
  source_event_id: "60000000-0000-4000-8000-000000000001",
  source_event_seq: 42,
  source_event_type: "APPROVAL_APPROVED",
  payload: { headline: ANALYSIS.headline },
  refreshed_at: "2026-12-11T10:02:00Z",
};

function Harness({ initialEntry }: { initialEntry: string }) {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <DecisionWorkbench />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("内控决策工作台（浏览器）", () => {
  it("候选条款经人工确认后才进入有效口径", async () => {
    render(<Harness initialEntry="/admin/decision-workbench?tab=clauses" />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("候选条款")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "确认条款" }).click();
    await vi.waitFor(() => {
      expect(page.getByRole("button", { name: "已确认" }).element()).toBeTruthy();
    });
  });

  it("决策图和键盘可读列表表达同一份历史快照", async () => {
    render(
      <Harness initialEntry="/admin/decision-workbench?request=10000000-0000-4000-8000-000000000001&tab=decision" />,
    );

    await vi.waitFor(async () => {
      await expect.element(page.getByText("策略版本")).toBeInTheDocument();
      expect(document.body.textContent).toContain("第 4 版");
      expect(document.body.textContent).toContain("提交时决策");
      expect(document.body.textContent).toContain("部门主管");
      expect(document.body.textContent).toContain("总经理");
      expect(document.body.textContent).toContain("加急");
      expect(document.querySelector('[data-id="original-1"]')?.textContent).toContain(
        "部门主管",
      );
    });

    await page.getByRole("button", { name: "展开内控证据" }).click();
    await vi.waitFor(async () => {
      await expect.element(page.getByText("内控证据")).toBeInTheDocument();
      await expect.element(page.getByText("PR-2026-001 · 高额设备采购 · IN_APPROVAL")).toBeInTheDocument();
    });
  });

  it("历史重放显式给出结果与兼容性，不把 VIEW_ONLY 冒充完成", async () => {
    render(
      <Harness initialEntry="/admin/decision-workbench?request=10000000-0000-4000-8000-000000000001&tab=replay" />,
    );
    await vi.waitFor(async () => {
      await expect.element(page.getByText("重放这次决策")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "重放这次决策" }).click();
    await vi.waitFor(async () => {
      await expect.element(page.getByText("重放一致").first()).toBeInTheDocument();
      await expect.element(page.getByText("可兼容重放").first()).toBeInTheDocument();
    });
  });

  it("偏差解释证据卡只呈现确定性事实与限制", async () => {
    render(<Harness initialEntry="/admin/decision-workbench?tab=deviations" />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("偏差解释证据卡")).toBeInTheDocument();
      expect(document.body.textContent).toContain("决策快照：策略 v4");
      expect(document.body.textContent).toContain("总经理");
      expect(document.body.textContent).toContain("不能把 0 条偏差解释为全局合规");
      await expect.element(page.getByText("事件读模型")).toBeInTheDocument();
      expect(document.body.textContent).toContain("APPROVAL_APPROVED · seq=42");
    });
  });

  it("可用模型归纳证据卡并显示结构化解释", async () => {
    render(<Harness initialEntry="/admin/decision-workbench?tab=deviations" />);
    await vi.waitFor(async () => {
      await expect.element(page.getByText("偏差解释证据卡")).toBeInTheDocument();
    });

    await page.getByRole("button", { name: "归纳解释" }).click();
    await vi.waitFor(async () => {
      await expect.element(page.getByText("缺级告警集中在本次测试申请。")).toBeInTheDocument();
      await expect.element(page.getByText("缺级可能让内控复核被绕过。")).toBeInTheDocument();
      expect(document.body.textContent).toContain("fake-policy-explainer");
    });
  });
});
