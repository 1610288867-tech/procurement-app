/** 决策记录 → 图形与列表共用的只读模型。
 *
 * 这里刻意不做 React Flow 类型依赖：页面组件负责渲染，纯函数负责把
 * JSONB 快照里的四条链变成稳定、可测试的泳道。任何链为空时仍然保留
 * 另外三条链；列表页因此能明确说“没有”，而不是让图悄悄隐藏缺口。
 */

import dagre from "dagre";

import type { DecisionDetailOut } from "../api/generated/types.gen";

export type DecisionChainKind =
  | "original"
  | "planned"
  | "current"
  | "actual";

export type DecisionTone = "neutral" | "info" | "success" | "warning" | "danger";

export type DecisionGraphNodeData = {
  laneLabel: string;
  order: number;
  role: string;
  mode: string;
  source: string;
  status: string;
  clauseLabel: string;
  ariaLabel: string;
  tone: DecisionTone;
};

export type DecisionGraphNode = {
  id: string;
  position: { x: number; y: number };
  data: DecisionGraphNodeData;
};

export type DecisionGraphEdge = {
  id: string;
  source: string;
  target: string;
};

export type DecisionGraphModel = {
  nodes: DecisionGraphNode[];
  edges: DecisionGraphEdge[];
};

type ChainStep = Record<string, unknown> & {
  order?: unknown;
  role?: unknown;
  mode?: unknown;
  source?: unknown;
  status?: unknown;
  clause_key?: unknown;
  clause_version?: unknown;
};

const LANES: Array<{
  kind: DecisionChainKind;
  label: string;
  get: (decision: DecisionDetailOut) => ChainStep[];
}> = [
  { kind: "original", label: "提交时决策", get: (item) => item.original_chain },
  { kind: "planned", label: "计划链", get: (item) => item.planned_chain },
  { kind: "current", label: "当前任务", get: (item) => item.current_chain },
  { kind: "actual", label: "实际执行", get: (item) => item.actual_chain },
];

const ROLE_LABELS: Record<string, string> = {
  DEPT_MANAGER: "部门主管",
  DEPT_HEAD: "部门负责人",
  PROCUREMENT: "采购",
  FINANCE: "财务",
  GM: "总经理",
};

const MODE_LABELS: Record<string, string> = {
  SINGLE: "单人任一",
  ALL: "全部同意",
};

const SOURCE_LABELS: Record<string, string> = {
  POLICY: "策略",
  URGENCY: "加急",
};

const STATUS_LABELS: Record<string, { label: string; tone: DecisionTone }> = {
  APPROVED: { label: "已同意", tone: "success" },
  REJECTED: { label: "已驳回", tone: "danger" },
  PENDING: { label: "待处理", tone: "warning" },
  EXPIRED: { label: "已过期", tone: "neutral" },
  CANCELLED: { label: "已取消", tone: "neutral" },
};

function text(value: unknown, fallback: string): string {
  return typeof value === "string" && value.trim() ? value.trim() : fallback;
}

function stepOrder(step: ChainStep, fallback: number): number {
  const value = Number(step.order);
  return Number.isInteger(value) && value > 0 ? value : fallback;
}

function clauseLabel(step: ChainStep): string {
  const key = typeof step.clause_key === "string" ? step.clause_key : "";
  if (!key) return "未锚定";
  const version = Number(step.clause_version);
  return Number.isInteger(version) && version > 0 ? `${key} v${version}` : `${key} v?`;
}

function layoutLane(
  kind: DecisionChainKind,
  laneY: number,
  steps: ChainStep[],
  makeNodeId: (kind: DecisionChainKind, index: number) => string,
): { nodes: DecisionGraphNode[]; edges: DecisionGraphEdge[] } {
  const graph = new dagre.graphlib.Graph();
  graph.setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: "LR", nodesep: 24, ranksep: 44 });

  const nodeIds = steps.map((_, index) => makeNodeId(kind, index));
  steps.forEach((_, index) => {
    graph.setNode(nodeIds[index]!, { width: 248, height: 76 });
  });
  for (let index = 1; index < steps.length; index += 1) {
    graph.setEdge(nodeIds[index - 1]!, nodeIds[index]!);
  }

  dagre.layout(graph);

  const nodes = steps.map((step, index) => {
    const positioned = graph.node(nodeIds[index]!) as {
      x: number;
      y: number;
      width: number;
      height: number;
    };
    const order = stepOrder(step, index + 1);
    const roleKey = text(step.role, "未知角色");
    const role = ROLE_LABELS[roleKey] ?? roleKey;
    const modeKey = text(step.mode, "未知方式");
    const mode = MODE_LABELS[modeKey] ?? modeKey;
    const sourceKey = text(step.source, "未提供");
    const statusKey = text(step.status, "");
    const status = STATUS_LABELS[statusKey] ?? {
      label: statusKey || "未执行",
      tone: "neutral" as DecisionTone,
    };
    const clause = clauseLabel(step);

    return {
      id: nodeIds[index]!,
      position: {
        x: Math.round(positioned.x - positioned.width / 2),
        y: Math.round(laneY + positioned.y - positioned.height / 2),
      },
      data: {
        laneLabel: LANES.find((lane) => lane.kind === kind)!.label,
        order,
        role,
        mode,
        source: SOURCE_LABELS[sourceKey] ?? sourceKey,
        status: status.label,
        clauseLabel: clause,
        ariaLabel: `${order} ${role} ${mode} ${clause} ${status.label}`,
        tone: status.tone,
      },
    };
  });

  const edges = [];
  for (let index = 1; index < steps.length; index += 1) {
    edges.push({
      id: `${nodeIds[index - 1]}->${nodeIds[index]}`,
      source: nodeIds[index - 1]!,
      target: nodeIds[index]!,
    });
  }

  return { nodes, edges };
}

/** 输出顺序固定：原始决策 → 计划 → 当前 → 实际；Dagre 只负责行内排序。
 *  `lanes` 供不同工作台视口复用同一份数据，避免把策略证据混进执行对比。 */
export function buildDecisionGraph(
  decision: DecisionDetailOut,
  lanes: DecisionChainKind[] = LANES.map((lane) => lane.kind),
): DecisionGraphModel {
  const nodes: DecisionGraphNode[] = [];
  const edges: DecisionGraphEdge[] = [];

  lanes.forEach((kind, laneIndex) => {
    const lane = LANES.find((item) => item.kind === kind);
    if (!lane) return;
    const laneModel = layoutLane(
      kind,
      laneIndex * 144,
      lane.get(decision),
      (kind, index) => `${kind}-${index + 1}`,
    );
    nodes.push(...laneModel.nodes);
    edges.push(...laneModel.edges);
  });

  return { nodes, edges };
}
