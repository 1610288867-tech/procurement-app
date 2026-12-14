import { describe, expect, it } from "vitest";

import { buildDecisionGraph } from "./decisionGraph";
import type { DecisionDetailOut } from "../api/generated/types.gen";

const decision: DecisionDetailOut = {
  request_id: "00000000-0000-4000-8000-000000000001",
  policy_version: 3,
  engine_version: "approval-engine/v2",
  input_snapshot: {},
  policy_snapshot: {},
  policy_snapshot_schema_version: 1,
  clause_snapshots: [],
  original_chain: [
    {
      order: 1,
      role: "DEPT_MANAGER",
      mode: "SINGLE",
      source: "POLICY",
      clause_key: "RULE-APPROVE",
      clause_version: 1,
    },
    { order: 2, role: "GM", mode: "ALL", source: "URGENCY" },
  ],
  planned_chain: [
    {
      order: 1,
      role: "DEPT_MANAGER",
      mode: "SINGLE",
      source: "POLICY",
      clause_key: "RULE-APPROVE",
      clause_version: 1,
    },
  ],
  current_chain: [
    {
      order: 1,
      role: "DEPT_MANAGER",
      mode: "SINGLE",
      status: "PENDING",
    },
  ],
  actual_chain: [
    {
      order: 1,
      role: "DEPT_MANAGER",
      mode: "SINGLE",
      status: "APPROVED",
    },
  ],
  divergence: { missing: [], extra: [] },
  replay_compatibility: "COMPATIBLE",
  created_at: "2026-12-09T10:00:00Z",
};

describe("决策图模型", () => {
  it("把四条链映射为互不重叠的泳道，且步骤顺序可从坐标读出", () => {
    const graph = buildDecisionGraph(decision);

    expect(graph.nodes).toHaveLength(5);
    expect(graph.edges).toHaveLength(1);

    const byId = new Map(graph.nodes.map((node) => [node.id, node]));
    const original = [byId.get("original-1"), byId.get("original-2")];
    const planned = byId.get("planned-1");
    const actual = byId.get("actual-1");

    expect(original[0]!.position.y).toBeLessThan(planned!.position.y);
    expect(planned!.position.y).toBeLessThan(actual!.position.y);
    expect(original[0]!.position.x).toBeLessThan(original[1]!.position.x);
    expect(graph.edges.map((edge) => edge.id)).toEqual([
      "original-1->original-2",
    ]);
  });

  it("按视图裁剪泳道，不把证据混在错误的视口里", () => {
    const strategyGraph = buildDecisionGraph(decision, ["original", "planned"]);
    const executionGraph = buildDecisionGraph(decision, [
      "planned",
      "current",
      "actual",
    ]);

    expect(strategyGraph.nodes.map((node) => node.id)).toEqual([
      "original-1",
      "original-2",
      "planned-1",
    ]);
    expect(executionGraph.nodes.map((node) => node.id)).toEqual([
      "planned-1",
      "current-1",
      "actual-1",
    ]);
  });

  it("节点携带与列表相同的判定证据，不把角色码原样留给读者", () => {
    const graph = buildDecisionGraph(decision);
    const node = graph.nodes.find((item) => item.id === "original-1");

    expect(node?.data).toMatchObject({
      laneLabel: "提交时决策",
      order: 1,
      role: "部门主管",
      mode: "单人任一",
      status: "未执行",
      clauseLabel: "RULE-APPROVE v1",
      tone: "neutral",
    });

    const actual = graph.nodes.find((item) => item.id === "actual-1");
    expect(actual?.data).toMatchObject({ status: "已同意", tone: "success" });
  });
});
