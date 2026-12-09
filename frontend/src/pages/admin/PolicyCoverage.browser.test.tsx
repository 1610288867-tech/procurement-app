import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { render } from "vitest-browser-react";
import { describe, expect, it, vi } from "vitest";

import type { CoverageOut } from "../../api/generated/types.gen";
import AdminPolicyCoverage from "./PolicyCoverage";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    request: vi.fn(async () => FIXTURE),
  };
});

const FIXTURE: CoverageOut = {
  rows: [
    {
      clause_key: "RULE-EXACT",
      mode: "EXACT",
      requirement: "高额申请必须总经理审批",
      source_quote: "超过 100 万元由总经理审批",
      status: "IMPLEMENTED",
      version: 1,
    },
    {
      clause_key: "RULE-PROBE",
      mode: "PROBE",
      requirement: "指定金额档需要复核",
      source_quote: "指定金额档需要复核",
      status: "IMPLEMENTED",
      version: 1,
    },
    {
      clause_key: "RULE-NONE",
      mode: "NONE",
      requirement: "应当合理",
      source_quote: "采购应当合理",
      status: "UNVERIFIABLE",
      reason: "没有可机械核查的要求",
      version: 1,
    },
  ],
  implemented: 2,
  unverifiable: 1,
  gap: 0,
};

function Harness() {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AdminPolicyCoverage />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("制度落地覆盖矩阵（浏览器）", () => {
  it("显示三档核查强度，不把 PROBE/NONE 冒充精确结论", async () => {
    render(<Harness />);
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("精确阈值");
      expect(document.body.textContent).toContain("弱探测");
      expect(document.body.textContent).toContain("未核查");
      expect(
        document.querySelector('a[href="/admin/decision-workbench?tab=deviations"]'),
      ).not.toBeNull();
    });
  });
});
