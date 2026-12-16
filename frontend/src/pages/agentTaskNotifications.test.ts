import { describe, expect, it } from "vitest";

import { mergeTaskNotifications } from "./AgentTasks";

describe("mergeTaskNotifications", () => {
  it("按 notification_id 去重并保留最新展示顺序", () => {
    const existing = [{
      notification_id: "10",
      task_id: "task-a",
      title: null,
      event_type: "TASK_SUCCEEDED",
      status: "SUCCEEDED",
      created_at: "2026-12-15T10:00:00+00:00",
    }];
    const replay = [{ ...existing[0]! }];
    const newer = [{
      notification_id: "11",
      task_id: "task-b",
      title: null,
      event_type: "TASK_FAILED",
      status: "FAILED",
      created_at: "2026-12-15T10:01:00+00:00",
    }];

    const merged = mergeTaskNotifications(existing, [...replay, ...newer]);

    expect(merged.map((item) => item.notification_id)).toEqual(["11", "10"]);
    expect(merged).toHaveLength(2);
  });
});
