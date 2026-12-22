import { describe, expect, it } from "vitest";

import type { ControlEvidence } from "../api/client";
import { evidenceFilename, evidenceJson } from "./evidenceExport";

const evidence = {
  schema_version: "1.1",
  generated_at: "2026-11-26T00:00:00Z",
  record: {
    request: {
      status: "OK",
      data: { code: "PR-2026-A1", title: "中文标题", amount_total_fen: 100 },
    },
    sourcing: { status: "NOT_PERMITTED", data: null },
    fulfillment: { status: "NOT_PERMITTED", data: null },
    approval: { status: "NOT_PRESENT", data: null },
    attachments: { status: "OK", data: [] },
    invoices: { status: "OK", data: [] },
    payments: { status: "OK", data: [] },
    refunds: { status: "OK", data: [] },
    match: { status: "NOT_PERMITTED", data: null },
    budget: { status: "DETACHED", data: { message: "历史单据" } },
  },
  releases: [
    {
      id: "e1",
      request_id: "r1",
      event_type: "REQUEST_CREATED",
      from_status: null,
      to_status: "DRAFT",
      actor_id: "u1",
      payload: {},
      created_at: "2026-11-26T00:00:00Z",
    },
  ],
} satisfies ControlEvidence;

describe("evidenceExport", () => {
  it("文件名使用申请单号", () => {
    expect(evidenceFilename("PR-2026-A1")).toBe(
      "PR-2026-A1-control-evidence.json",
    );
  });

  it("Unicode 保持可读，导出后可解析且结构未被修改", () => {
    const text = evidenceJson(evidence);
    expect(text).toContain("中文标题");
    const parsed = JSON.parse(text) as ControlEvidence;
    expect(parsed).toEqual(evidence);
    expect(parsed.record.request.data?.amount_total_fen).toBe(100);
  });
});
