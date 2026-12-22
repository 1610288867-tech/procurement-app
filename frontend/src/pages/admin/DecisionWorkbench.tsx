/** 内控决策工作台（阶段 3，仅 ADMIN）。
 *
 * 四个核心视口按证据阶段分开：
 *   条款与版本 —— 候选必须先经人工确认；
 *   策略与决策 —— 提交时快照与当时计划链；
 *   计划与实际 —— 当前任务、实际执行和偏差；
 *   历史重放 —— 只读重放结果与兼容性。
 * 全局偏差核对是第五个入口，因为它跨所有申请，不依赖右侧选择的单笔决策。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Link } from "react-router-dom";

import {
  api,
  type Clause,
  type PurchaseRequest,
} from "../../api/client";
import { useRequests } from "../../api/hooks/useRequests";
import { ControlEvidence } from "../../components/ControlEvidence";
import { DecisionFlowGraph } from "../../components/DecisionFlowGraph";
import {
  Badge,
  Button,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  HintNote,
  Loading,
  PageHeader,
  Row,
  Stat,
  Table,
} from "../../components/ui";
import { formatDateTime } from "../../lib/datetime";
import { formatFen } from "../../lib/money";
import type {
  DecisionChainKind,
} from "../../lib/decisionGraph";

const TABS = [
  { key: "clauses", label: "条款与版本" },
  { key: "decision", label: "策略与决策" },
  { key: "execution", label: "计划与实际" },
  { key: "replay", label: "历史重放" },
  { key: "deviations", label: "偏差核对" },
] as const;

type TabKey = (typeof TABS)[number]["key"];

const STRATEGY_LANES: DecisionChainKind[] = ["original", "planned"];
const EXECUTION_LANES: DecisionChainKind[] = ["planned", "current", "actual"];
const REPLAY_LANES: DecisionChainKind[] = ["original", "planned"];

const ROLE_LABELS: Record<string, string> = {
  DEPT_MANAGER: "部门主管",
  DEPT_HEAD: "部门负责人",
  PROCUREMENT: "采购",
  FINANCE: "财务",
  GM: "总经理",
};

const REQUEST_STATUS_LABELS: Record<string, string> = {
  IN_APPROVAL: "审批中",
  APPROVED: "已通过",
  REJECTED: "已驳回",
  WITHDRAWN: "已撤回",
  SOURCING: "询价中",
  AWARDED: "已定标",
  ORDERED: "已下单",
  RECEIVED: "已收货",
  INVOICED: "已收票",
  PAID: "已付款",
  CLOSED: "已归档",
  TERMINATED: "已终止",
};

function roleLabel(value: string): string {
  return ROLE_LABELS[value] ?? value;
}

function roleList(values: string[]): string {
  return values.map(roleLabel).join(" / ") || "未提供";
}

function requestStatusLabel(value: string): string {
  return REQUEST_STATUS_LABELS[value] ?? value;
}

function ClauseCard() {
  const queryClient = useQueryClient();
  const clausesQuery = useQuery({
    queryKey: ["admin", "decision-workbench", "clauses"],
    queryFn: () => api.listClauses(200),
  });
  const confirmMutation = useMutation({
    mutationFn: (clause: Clause) => api.confirmClause(clause.id),
    onSuccess: (confirmed) => {
      queryClient.setQueryData<{ rows: Clause[]; pending: number }>(
        ["admin", "decision-workbench", "clauses"],
        (current) =>
          current
            ? {
                rows: current.rows.map((row) =>
                  row.id === confirmed.id ? confirmed : row,
                ),
                pending: current.pending - 1,
              }
            : current,
      );
    },
  });

  return (
    <Card
      title="条款与版本"
      description="候选条款只是机器抽取结果；这里确认后才会进入覆盖、偏差与决策核查口径。"
    >
      {clausesQuery.isPending ? <Loading label="正在读取条款版本…" /> : null}
      {clausesQuery.error ? <ErrorNote error={clausesQuery.error} /> : null}
      {clausesQuery.data ? (
        <>
          <div className="mb-6 grid gap-3 sm:grid-cols-3">
            <Stat
              label="候选条款"
              value={clausesQuery.data.pending}
              hint="未经人工确认，不参与判定"
              tone={clausesQuery.data.pending > 0 ? "warning" : "success"}
            />
            <Stat
              label="全部版本"
              value={clausesQuery.data.rows.length}
              hint="含候选与已确认"
            />
            <Stat
              label="可机械核查"
              value={clausesQuery.data.rows.filter((row) => row.testable).length}
              hint="其余必须保留人工核查原因"
            />
          </div>

          {clausesQuery.data.rows.length === 0 ? (
            <EmptyState>还没有条款。先到「知识库」上传制度并抽取条款。</EmptyState>
          ) : (
            <Table
              caption="条款版本与确认状态"
              sticky
              dense
              head={["条款 / 版本", "状态", "要求与原文", "判定口径", "有效区间", "操作"]}
            >
              {clausesQuery.data.rows.map((row) => (
                <Row key={row.id}>
                  <Cell className="font-mono text-xs">
                    {row.clause_key}
                    <span className="ml-1 text-faint">v{row.version}</span>
                  </Cell>
                  <Cell>
                    <Badge tone={row.confirmed ? "success" : "warning"}>
                      {row.confirmed ? "已确认" : "候选"}
                    </Badge>
                    {!row.testable && (
                      <span className="ml-1">
                        <Badge tone="neutral">不可机械核查</Badge>
                      </span>
                    )}
                  </Cell>
                  <Cell className="max-w-md">
                    <span className="block">{row.requirement}</span>
                    <span className="mt-1 block text-xs text-faint">
                      原文：{row.source_quote}
                    </span>
                  </Cell>
                  <Cell className="max-w-md text-xs">
                    <span className="block">要求角色：{roleList([...row.required_roles])}</span>
                    {row.testable ? (
                      <span className="text-success">可机械核查</span>
                    ) : (
                      <span className="text-warning">
                        {row.testable_reason || "缺少可判定原因"}
                      </span>
                    )}
                  </Cell>
                  <Cell className="text-xs text-muted">
                    {formatDateTime(row.effective_from)}
                    {row.effective_to ? ` → ${formatDateTime(row.effective_to)}` : " → 至今"}
                  </Cell>
                  <Cell>
                    <Button
                      variant={row.confirmed ? "ghost" : "primary"}
                      disabled={row.confirmed || confirmMutation.isPending}
                      onClick={() => void confirmMutation.mutateAsync(row)}
                    >
                      {row.confirmed
                        ? "已确认"
                        : confirmMutation.isPending
                          ? "确认中…"
                          : "确认条款"}
                    </Button>
                  </Cell>
                </Row>
              ))}
            </Table>
          )}
          {confirmMutation.error ? <ErrorNote error={confirmMutation.error} /> : null}
        </>
      ) : null}
    </Card>
  );
}

function DecisionEvidenceCard({
  requestId,
  tab,
}: {
  requestId: string;
  tab: "decision" | "execution" | "replay";
}) {
  const decisionQuery = useQuery({
    queryKey: ["decision", requestId],
    queryFn: () => api.decision(requestId),
    enabled: requestId !== "",
  });
  const decision = decisionQuery.data;
  const [showEvidence, setShowEvidence] = useState(false);

  if (!requestId) {
    return (
      <Card title={TABS.find((item) => item.key === tab)?.label}>
        <EmptyState>先选择一笔已提交的申请，再查看它的版本化决策。</EmptyState>
      </Card>
    );
  }
  if (decisionQuery.isPending) {
    return (
      <Card title={TABS.find((item) => item.key === tab)?.label}>
        <Loading label="正在读取决策快照…" />
      </Card>
    );
  }
  if (decisionQuery.error || !decision) {
    return (
      <Card title={TABS.find((item) => item.key === tab)?.label}>
        <ErrorNote error={decisionQuery.error} />
        <HintNote>没有快照不等于没有审批流；只有旧提交可能缺少阶段 2 之前的决策记录。</HintNote>
      </Card>
    );
  }

  const lanes =
    tab === "decision"
      ? STRATEGY_LANES
      : tab === "execution"
        ? EXECUTION_LANES
        : REPLAY_LANES;

  return (
    <Card
      title={TABS.find((item) => item.key === tab)?.label}
      description={`决策时间 ${formatDateTime(decision.created_at)} · 快照只读`}
      action={
        <Badge tone={decision.replay_compatibility === "COMPATIBLE" ? "success" : "warning"}>
          {decision.replay_compatibility === "COMPATIBLE" ? "可兼容重放" : "只能查看历史"}
        </Badge>
      }
    >
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="策略版本" value={`第 ${decision.policy_version} 版`} />
        <Stat label="引擎版本" value={<span className="font-mono text-base">{decision.engine_version}</span>} />
        <Stat label="条款快照" value={decision.clause_snapshots.length} hint="提交时命中的原件" />
        <Stat
          label="计划差异"
          value={
            decision.divergence
              ? `${(decision.divergence.missing ?? []).length + (decision.divergence.extra ?? []).length}`
              : "0"
          }
          hint={decision.divergence ? "见下方缺失/多出角色" : "计划与实际没有角色差异"}
          tone={decision.divergence ? "warning" : "success"}
        />
      </div>

      <div className="mt-6">
        <DecisionFlowGraph decision={decision} lanes={lanes} />
      </div>

      {decision.divergence && (
        <div className="mt-5 rounded-lg border border-warning/30 bg-warning-bg p-3 text-sm">
          <p className="font-medium text-warning">实际执行与计划不一致</p>
          <p className="mt-1 text-body">
            缺失：{(decision.divergence.missing ?? []).map(roleLabel).join("、") || "无"}
            ；多出：{(decision.divergence.extra ?? []).map(roleLabel).join("、") || "无"}
          </p>
        </div>
      )}

      <details className="mt-5 rounded-lg border border-line bg-section p-3">
        <summary className="cursor-pointer text-sm font-medium text-body">
          展开输入、策略与条款快照
        </summary>
        <div className="mt-3 space-y-3">
          {[
            { title: "输入快照", value: decision.input_snapshot },
            { title: "策略快照", value: decision.policy_snapshot },
            { title: "条款快照", value: decision.clause_snapshots },
          ].map((section) => (
            <div key={section.title}>
              <p className="text-xs text-muted">{section.title}</p>
              <pre className="scroll-dark mt-1 max-h-52 overflow-auto rounded-md bg-card p-3 font-mono text-xs text-muted">
                {JSON.stringify(section.value, null, 2)}
              </pre>
            </div>
          ))}
        </div>
      </details>

      <div className="mt-5 flex flex-wrap gap-3 text-sm">
        <Button variant="ghost" onClick={() => setShowEvidence((visible) => !visible)}>
          {showEvidence ? "关闭内控证据" : "展开内控证据"}
        </Button>
      </div>

      {showEvidence && (
        <div className="mt-5">
          <ControlEvidence
            requestId={requestId}
            requestCode={`决策快照 ${requestId}`}
            open={showEvidence}
          />
        </div>
      )}
    </Card>
  );
}

function ReplayCard({ requestId }: { requestId: string }) {
  const replayMutation = useMutation({
    mutationFn: (id: string) => api.replayDecision(id),
  });
  const replay = replayMutation.data;

  return (
    <div className="space-y-6">
      <DecisionEvidenceCard requestId={requestId} tab="replay" />
      {requestId ? (
        <Card
          title="只读重放"
          description="重放只使用提交时快照；不会新建任务、改预算、写事件或改变申请状态。"
        >
          <Button
            disabled={replayMutation.isPending}
            onClick={() => void replayMutation.mutateAsync(requestId)}
          >
            {replayMutation.isPending ? "重放中…" : "重放这次决策"}
          </Button>

          {replayMutation.error ? <ErrorNote error={replayMutation.error} /> : null}

          {replay && replay.request_id === requestId ? (
            <div className="mt-5 space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={replay.compatible ? "success" : "warning"}>
                  {replay.compatible ? "可兼容重放" : "只能查看历史"}
                </Badge>
                <Badge
                  tone={
                    replay.matches_original === true
                      ? "success"
                      : replay.matches_original === false
                        ? "danger"
                        : "neutral"
                  }
                >
                  {replay.matches_original === true
                    ? "重放一致"
                    : replay.matches_original === false
                      ? "重放不一致"
                      : "未执行重放"}
                </Badge>
              </div>
              {replay.message ? <HintNote>{replay.message}</HintNote> : null}
              <div className="grid gap-4 lg:grid-cols-2">
                {[
                  { title: "原始链", steps: replay.original_chain },
                  { title: "重放链", steps: replay.replayed_chain },
                ].map((side) => (
                  <section key={side.title} aria-label={side.title}>
                    <h3 className="text-sm font-semibold text-ink">{side.title}</h3>
                    {side.steps.length === 0 ? (
                      <p className="mt-2 text-sm text-muted">没有可展示的步骤。</p>
                    ) : (
                      <ol className="mt-2 space-y-2">
                        {side.steps.map((step, index) => {
                          const role = typeof step.role === "string" ? step.role : "未知角色";
                          const order = Number(step.order) || index + 1;
                          return (
                            <li
                              key={`${side.title}-${order}-${role}-${index}`}
                              className="rounded-lg border border-line bg-card px-3 py-2 text-sm"
                            >
                              {order}. {roleLabel(role)}
                            </li>
                          );
                        })}
                      </ol>
                    )}
                  </section>
                ))}
              </div>
            </div>
          ) : null}
        </Card>
      ) : null}
    </div>
  );
}

function DeviationCard() {
  const deviationsQuery = useQuery({
    queryKey: ["admin", "decision-workbench", "deviations"],
    queryFn: () => api.policyDeviations(),
  });
  const analysisQuery = useQuery({
    queryKey: ["admin", "decision-workbench", "deviation-analysis"],
    queryFn: () => api.policyDeviationAnalysis(),
  });
  const readModelQuery = useQuery({
    queryKey: ["admin", "decision-workbench", "deviation-read-model"],
    queryFn: () => api.policyDeviationReadModel(),
  });
  const explanationMutation = useMutation({
    mutationFn: api.explainPolicyDeviations,
  });
  const report = deviationsQuery.data;

  return (
    <Card
      title="偏差核对"
      description="只统计 APPROVED / REJECTED 的实际执行；未锚定、未知锚点和不可核查分别呈现。"
    >
      {deviationsQuery.isPending ? <Loading label="正在核对偏差…" /> : null}
      {deviationsQuery.error ? <ErrorNote error={deviationsQuery.error} /> : null}
      {report ? (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="告警偏差" value={report.alert_count} tone={report.alert_count ? "danger" : "success"} />
            <Stat label="记录偏差" value={report.info_count} tone={report.info_count ? "warning" : "success"} />
            <Stat label="实际评估申请" value={report.actual_evaluated_requests} />
            <Stat label="完全匹配" value={report.match_count} tone="success" />
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-4">
            <Stat label="未锚定" value={report.unanchored_requests} hint="不参与判定" />
            <Stat label="未知锚点" value={report.unknown_anchor_pairs} hint="不猜测版本" />
            <Stat label="不可核查" value={report.unverifiable_pairs} hint="不当作通过" />
            <Stat label="已锚定申请" value={report.anchored_requests} />
          </div>

          {analysisQuery.data && (
            <section
              data-testid="deviation-analysis"
              className="mt-6 rounded-xl border border-line bg-card p-4"
              aria-label="偏差解释证据卡"
            >
              <h3 className="text-sm font-semibold text-ink">
                偏差解释证据卡
              </h3>
              <div className="mt-1 flex items-start justify-between gap-3">
                <p className="text-xs text-muted">{analysisQuery.data.headline}</p>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={explanationMutation.isPending}
                  onClick={() => void explanationMutation.mutateAsync()}
                >
                  {explanationMutation.isPending ? "归纳中…" : "归纳解释"}
                </Button>
              </div>
              <ErrorNote error={explanationMutation.error} />
              <ul className="mt-3 space-y-3">
                {analysisQuery.data.findings.map((finding) => (
                  <li
                    key={`${finding.request_id}-${finding.clause_key}-${finding.clause_version}`}
                    className="rounded-lg border border-line bg-section p-3 text-sm"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-ink">{finding.request_code}</span>
                      <Badge tone={finding.level === "ALERT" ? "danger" : "warning"}>
                        {finding.kind === "MISSING" ? "缺级" : "多级"}
                      </Badge>
                      <span className="font-mono text-xs text-faint">
                        {finding.clause_key} v{finding.clause_version}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      缺失：{finding.missing_labels.join("、") || "无"}；多出：
                      {finding.extra_labels.join("、") || "无"}
                    </p>
                    {finding.decision_available ? (
                      <p className="mt-1 text-xs text-muted">
                        决策快照：策略 v{finding.policy_version} · 计划{" "}
                        {finding.planned_roles.join("、")} · 实际{" "}
                        {finding.actual_roles.join("、")} ·{" "}
                        {finding.replay_compatibility === "COMPATIBLE"
                          ? "可兼容重放"
                          : "只能查看历史"}
                      </p>
                    ) : (
                      <p className="mt-1 text-warning">
                        缺少提交时决策记录，只能解释偏差报告事实。
                      </p>
                    )}
                    <p className="mt-2 text-body">{finding.recommendation}</p>
                  </li>
                ))}
              </ul>
              <div className="mt-3 border-t border-line pt-3 text-xs text-muted">
                <p className="font-medium text-body">证据限制</p>
                <ul className="mt-1 space-y-0.5">
                  {analysisQuery.data.limitations.map((limitation) => (
                    <li key={limitation}>
                      {limitation === "MISSING_DECISION_RECORD"
                        ? "部分偏差缺少提交时决策记录"
                        : limitation === "UNANCHORED_REQUESTS"
                          ? "存在没有条款锚点的申请"
                          : limitation === "UNKNOWN_ANCHOR_PAIRS"
                            ? "存在未知条款版本锚点"
                            : limitation === "UNVERIFIABLE_CLAUSE_PAIRS"
                              ? "存在不可机械核查的条款配对"
                              : limitation}
                    </li>
                  ))}
                </ul>
              </div>
              {explanationMutation.data && (
                <div className="mt-3 rounded-lg border border-primary/20 bg-primary-bg p-3">
                  <p className="text-sm font-medium text-ink">
                    {explanationMutation.data.explanation.summary}
                  </p>
                  <p className="mt-2 text-sm text-body">
                    {explanationMutation.data.explanation.impact}
                  </p>
                  <ul className="mt-2 space-y-1 text-xs text-body">
                    {explanationMutation.data.explanation.recommendations.map(
                      (recommendation) => (
                        <li key={recommendation}>建议：{recommendation}</li>
                      ),
                    )}
                  </ul>
                  <p className="mt-2 text-xs text-faint">
                    模型 {explanationMutation.data.model_name} · 事实以证据卡为准
                  </p>
                </div>
              )}
            </section>
          )}

          {readModelQuery.data ? (
            <section
              data-testid="deviation-read-model"
              className="mt-3 rounded-lg border border-line bg-section p-3 text-xs"
              aria-label="事件刷新偏差读模型"
            >
              <div className="flex flex-wrap items-center gap-2 text-muted">
                <span className="font-medium text-ink">事件读模型</span>
                <span>
                  {readModelQuery.data.source_event_type} · seq=
                  {readModelQuery.data.source_event_seq}
                </span>
                {readModelQuery.data.refreshed_at && (
                  <span>
                    刷新于 {formatDateTime(readModelQuery.data.refreshed_at)}
                  </span>
                )}
              </div>
              <p className="mt-1 text-muted">
                {String(readModelQuery.data.payload.headline)}
              </p>
            </section>
          ) : null}

          {report.rows.length === 0 ? (
            <EmptyState>当前没有需要处理的实际执行偏差。</EmptyState>
          ) : (
            <div className="mt-6">
              <Table caption="实际执行偏差" dense head={["申请", "条款", "结论", "差异"]}>
                {report.rows.map((row) => (
                  <Row key={`${row.request_id}-${row.clause_key}-${row.clause_version}`}>
                    <Cell>
                      <Link
                        className="text-primary hover:underline"
                        to={`/admin/decision-workbench?request=${row.request_id}&tab=execution`}
                      >
                        {row.request_code}
                      </Link>
                      <span className="mt-1 block text-xs text-muted">{row.request_title}</span>
                    </Cell>
                    <Cell className="font-mono text-xs">
                      {row.clause_key} v{row.clause_version}
                    </Cell>
                    <Cell>
                      <Badge tone={row.level === "ALERT" ? "danger" : "warning"}>
                        {row.kind === "MISSING" ? "缺级" : "多级"} · {row.level}
                      </Badge>
                    </Cell>
                    <Cell className="text-xs">
                      缺失：{(row.missing ?? []).map(roleLabel).join("、") || "无"}
                      <br />
                      多出：{(row.extra ?? []).map(roleLabel).join("、") || "无"}
                    </Cell>
                  </Row>
                ))}
              </Table>
            </div>
          )}
        </>
      ) : null}
    </Card>
  );
}

export default function DecisionWorkbench() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("tab");
  const tab: TabKey = TABS.some((item) => item.key === tabParam)
    ? (tabParam as TabKey)
    : "clauses";
  const requestId = searchParams.get("request") ?? "";
  const requestsQuery = useRequests({ limit: 50 });
  const submittedRequests: PurchaseRequest[] = (requestsQuery.data?.items ?? []).filter(
    (request) => request.status !== "DRAFT" && request.status !== "DISCARDED",
  );

  function selectRequest(nextId: string) {
    const next = new URLSearchParams(searchParams);
    if (nextId) next.set("request", nextId);
    else next.delete("request");
    setSearchParams(next, { replace: true });
  }

  return (
    <div data-testid="decision-workbench">
      <PageHeader
        title="内控决策工作台"
        description="把条款版本、提交时决策、计划与实际、只读重放放在同一套证据口径里。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "管理员" },
          { label: "内控决策" },
        ]}
      />

      <div className="mt-6 grid gap-4 lg:grid-cols-[minmax(0,320px)_minmax(0,1fr)]">
        <label className="block text-sm">
          <span className="mb-1 block text-muted">选择申请</span>
          <select
            className="w-full rounded-md border border-line bg-white px-3 py-2 text-sm text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            value={requestId}
            onChange={(event) => selectRequest(event.target.value)}
          >
            <option value="">选择一笔已提交申请…</option>
            {submittedRequests.map((request) => (
              <option key={request.id} value={request.id}>
                {request.code} · {request.title} · {formatFen(request.amount_total_fen)} ·{" "}
                {requestStatusLabel(request.status)}
              </option>
            ))}
          </select>
        </label>

        <nav aria-label="决策工作台视图" className="flex flex-wrap gap-2">
          {TABS.map((item) => {
            const active = item.key === tab;
            const next = new URLSearchParams(searchParams);
            next.set("tab", item.key);
            return (
              <Link
                key={item.key}
                to={`?${next}`}
                aria-current={active ? "page" : undefined}
                className={
                  "rounded-lg border px-3 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary " +
                  (active
                    ? "border-primary bg-primary-bg font-medium text-primary"
                    : "border-line bg-card text-muted hover:bg-hover hover:text-ink")
                }
              >
                {item.label}
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="mt-6 space-y-6">
        {tab === "clauses" && <ClauseCard />}
        {tab === "decision" && <DecisionEvidenceCard requestId={requestId} tab="decision" />}
        {tab === "execution" && <DecisionEvidenceCard requestId={requestId} tab="execution" />}
        {tab === "replay" && <ReplayCard requestId={requestId} />}
        {tab === "deviations" && <DeviationCard />}
      </div>
    </div>
  );
}
