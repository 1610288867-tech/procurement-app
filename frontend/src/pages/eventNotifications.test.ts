import { describe, expect, it } from "vitest";

import { mergeEventNotifications } from "./eventNotifications";

describe("mergeEventNotifications", () => {
  it("按 notification_id 去重并按时间倒序展示", () => {
    const existing = [{
      notification_id: "20",
      event_id: "event-a",
      event_type: "APPROVAL_REJECTED",
      thread_id: "request-a",
      title: "申请 审批驳回",
      status: "NEEDS_ATTENTION",
      payload: {},
      created_at: "2026-12-16T10:00:00+00:00",
    }];
    const replay = [{ ...existing[0]! }];
    const newer = [{
      notification_id: "21",
      event_id: "event-b",
      event_type: "INVOICE_MATCH_FAILED",
      thread_id: "request-b",
      title: "申请 发票匹配失败",
      status: "NEEDS_ATTENTION",
      payload: {},
      created_at: "2026-12-16T10:01:00+00:00",
    }];

    const merged = mergeEventNotifications(existing, [...replay, ...newer]);

    expect(merged.map((item) => item.notification_id)).toEqual(["21", "20"]);
    expect(merged).toHaveLength(2);
  });
});
