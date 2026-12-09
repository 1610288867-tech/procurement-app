/** 决策链图 + 等价键盘列表。
 *
 * 图负责空间对比，列表是同一份数据的可达性兜底；两者都由
 * `lib/decisionGraph.ts` 派生，禁止在组件里再手写一条链。
 */

import { useMemo } from "react";
import {
  Background,
  Controls,
  Handle,
  Position,
  ReactFlow,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import type { DecisionDetailOut } from "../api/generated/types.gen";
import {
  buildDecisionGraph,
  type DecisionChainKind,
  type DecisionGraphNodeData,
  type DecisionTone,
} from "../lib/decisionGraph";

type DecisionFlowNode = Node<DecisionGraphNodeData, "decision">;

const TONE_CLASS: Record<DecisionTone, string> = {
  neutral: "border-line bg-card text-muted",
  info: "border-primary/30 bg-primary-bg text-primary",
  success: "border-success/30 bg-success-bg text-success",
  warning: "border-warning/30 bg-warning-bg text-warning",
  danger: "border-danger/30 bg-danger-bg text-danger",
};

function DecisionNode({ data }: NodeProps<DecisionFlowNode>) {
  return (
    <div
      className={`h-full rounded-lg border p-3 shadow-card ${TONE_CLASS[data.tone]}`}
      aria-label={data.ariaLabel}
    >
      <p className="text-[11px] text-faint">
        {data.laneLabel} · 第 {data.order} 步
      </p>
      <p className="mt-1 text-sm font-medium text-ink">{data.role}</p>
      <p className="mt-1 text-xs text-muted">
        {data.mode} · {data.source}
      </p>
      <p className="mt-1 text-xs">
        <span className="font-mono">{data.clauseLabel}</span>
        <span className="ml-1">· {data.status}</span>
      </p>
      <Handle type="target" position={Position.Left} className="!bg-line-strong" />
      <Handle type="source" position={Position.Right} className="!bg-line-strong" />
    </div>
  );
}

const nodeTypes = { decision: DecisionNode };

export function DecisionFlowGraph({
  decision,
  lanes,
}: {
  decision: DecisionDetailOut;
  lanes: DecisionChainKind[];
}) {
  const model = useMemo(() => buildDecisionGraph(decision, lanes), [decision, lanes]);
  const nodes = useMemo<DecisionFlowNode[]>(
    () => model.nodes.map((node) => ({ ...node, type: "decision" })),
    [model],
  );
  const laneLabels = [...new Set(model.nodes.map((node) => node.data.laneLabel))];

  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
      <div
        data-testid="decision-flow"
        className="h-[440px] overflow-hidden rounded-xl border border-line bg-section"
      >
        <ReactFlow
          nodes={nodes}
          edges={model.edges}
          nodeTypes={nodeTypes}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          minZoom={0.25}
          fitView
          proOptions={{ hideAttribution: false }}
        >
          <Background />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>

      <div className="space-y-4">
        {laneLabels.map((laneLabel) => (
          <section key={laneLabel} aria-label={laneLabel}>
            <h3 className="text-sm font-semibold text-ink">{laneLabel}</h3>
            <ol className="mt-2 space-y-2">
              {model.nodes
                .filter((node) => node.data.laneLabel === laneLabel)
                .map((node) => (
                  <li
                    key={node.id}
                    className="rounded-lg border border-line bg-card px-3 py-2 text-sm"
                  >
                    <p className="font-medium text-ink">
                      {node.data.order}. {node.data.role}
                    </p>
                    <p className="mt-1 text-xs text-muted">
                      {node.data.mode} · {node.data.source} · {node.data.status}
                    </p>
                    <p className="mt-1 font-mono text-xs text-faint">
                      {node.data.clauseLabel}
                    </p>
                  </li>
                ))}
            </ol>
          </section>
        ))}
      </div>
    </div>
  );
}
