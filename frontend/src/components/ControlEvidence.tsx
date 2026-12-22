import type { ControlEvidence } from "../api/client";
import { useControlEvidence } from "../api/hooks/useControl";
import { downloadControlEvidence } from "../lib/evidenceExport";
import { formatDate } from "../lib/datetime";
import { formatFen } from "../lib/money";
import { Button, Card, ErrorNote, SkeletonTable } from "./ui";

import type { ReactNode } from "react";

const STATUS_LABEL = {
  OK: "",
  NOT_PRESENT: "当前阶段尚未产生",
  NOT_PERMITTED: "当前角色不可见",
  DETACHED: "历史单据，当前未关联预算行",
} as const;

/** 事件 payload 里挑一个金额上屏（审查添加项 9）：报价/定标/订单/发票/付款
 *  各有自己的键名，按优先级取第一个像金额的；没有就显示 "—"，不猜。 */
function releaseAmount(payload: Record<string, unknown> | null): string {
  const candidates = [
    "amount_fen",
    "deal_unit_price_fen",
    "request_amount_fen",
    "released_fen",
  ];
  for (const key of candidates) {
    const value = payload?.[key];
    if (typeof value === "number" && Number.isFinite(value) && value > 0) {
      return formatFen(value);
    }
  }
  return "—";
}

function Section({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <section className="rounded-lg border border-line bg-card p-4">
      <h3 className="text-sm font-medium text-ink">{title}</h3>
      <div className="mt-2 text-sm text-body">{children}</div>
    </section>
  );
}

function SectionData({
  title,
  section,
  render,
}: {
  title: string;
  section: { status: keyof typeof STATUS_LABEL; data: unknown };
  render?: (data: unknown) => ReactNode;
}) {
  return (
    <Section title={title}>
      {section.status !== "OK" && (
        <p className="text-muted">{STATUS_LABEL[section.status]}</p>
      )}
      {section.status === "OK" && (render ? render(section.data) : <p>数据已装载。</p>)}
      {section.status === "OK" && !render && <p>数据已装载。</p>}
    </Section>
  );
}

function renderRequest(data: unknown): ReactNode {
  const request = data as Record<string, unknown>;
  const items = request.items as Record<string, unknown>[];
  return (
    <div className="space-y-2">
      <p>{`${request.code} · ${request.title} · ${request.status}`}</p>
      <p className="text-xs text-muted">明细 {items?.length ?? 0} 行</p>
    </div>
  );
}

function renderApproval(data: unknown): ReactNode {
  const approval = data as Record<string, unknown>;
  const tasks = approval.tasks as Record<string, unknown>[];
  return (
    <div className="space-y-2">
      <p>{`策略第 ${approval.policy_version} 版 · ${approval.status}`}</p>
      <p className="text-xs text-muted">
        当前第 {String(approval.current_step_order)} 级 · 任务{" "}
        {String(tasks?.length ?? 0)} 条
      </p>
    </div>
  );
}

function renderSourcing(data: unknown): ReactNode {
  const sourcing = data as {
    quotation_count?: number;
    effective_quote_count?: number;
    lowest_effective_unit_price_fen?: number | null;
    selected?: { unit_price_fen?: number; selection_reason?: string | null } | null;
  };
  return (
    <div className="space-y-2">
      <p>
        全部报价 {sourcing.quotation_count ?? 0} 条 · 定标时有效{" "}
        {sourcing.effective_quote_count ?? 0} 家
      </p>
      {sourcing.lowest_effective_unit_price_fen != null && (
        <p className="text-xs text-muted">
          最低有效单价 {formatFen(sourcing.lowest_effective_unit_price_fen)}
        </p>
      )}
      {sourcing.selected && (
        <p className="text-xs text-muted">
          定标单价 {formatFen(sourcing.selected.unit_price_fen ?? 0)} · 理由：
          {sourcing.selected.selection_reason ?? "未填写"}
        </p>
      )}
    </div>
  );
}

function renderFulfillment(data: unknown): ReactNode {
  const fulfillment = data as {
    order?: { order_no?: string; promised_on?: string | null } | null;
    lines?: unknown[];
    receipt?: { received_at?: string | null } | null;
  };
  return (
    <div className="space-y-2">
      <p>
        {fulfillment.order?.order_no ?? "—"} · 明细 {fulfillment.lines?.length ?? 0} 行
      </p>
      <p className="text-xs text-muted">
        承诺交期 {fulfillment.order?.promised_on ?? "—"} · 收货{" "}
        {fulfillment.receipt ? "已登记" : "未登记"}
      </p>
    </div>
  );
}

function renderList(label: string) {
  return (data: unknown): ReactNode => {
    const rows = data as unknown[];
    return <p className="text-xs text-muted">{label} {rows.length} 条</p>;
  };
}

function renderMatch(data: unknown): ReactNode {
  const match = data as { passed?: boolean; issues?: unknown[] };
  return (
    <p className={match.passed ? "text-success" : "text-warning"}>
      {match.passed ? "三单匹配通过" : `三单匹配问题 ${match.issues?.length ?? 0} 条`}
    </p>
  );
}

function renderBudget(data: unknown): ReactNode {
  const budget = data as {
    snapshot?: { total_fen: number; reserved_fen: number; spent_fen: number } | null;
    transactions?: unknown[];
    checks?: { code: string; passed: boolean }[];
    message?: string | null;
  };
  return (
    <div className="space-y-2">
      {budget.message && <p className="text-warning">{budget.message}</p>}
      <p className="text-xs text-muted">
        流水 {budget.transactions?.length ?? 0} 条 · 对账检查{" "}
        {budget.checks?.filter((check) => check.passed).length ?? 0}/
        {budget.checks?.length ?? 0} 项通过
      </p>
    </div>
  );
}

export function ControlEvidence({
  requestId,
  requestCode,
  open,
}: {
  requestId: string;
  requestCode: string;
  open: boolean;
}) {
  const query = useControlEvidence(requestId, open);

  return (
    <Card
      title="内控证据"
      id="section-evidence"
      description="按当前角色提供可见子集；只读聚合，不修改任何业务记录。"
      action={
        query.data && (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => downloadControlEvidence(query.data, requestCode)}
          >
            导出 JSON
          </Button>
        )
      }
    >
      <div data-testid="control-evidence">
        <ErrorNote error={query.error} />
        {query.isPending && <SkeletonTable rows={3} />}
        {query.data && (
          <div className="grid gap-3 xl:grid-cols-2">
            <SectionData
              title="申请"
              section={query.data.record.request}
              render={renderRequest}
            />
            <SectionData
              title="审批"
              section={query.data.record.approval}
              render={renderApproval}
            />
            <SectionData
              title="定标"
              section={query.data.record.sourcing}
              render={renderSourcing}
            />
            <SectionData
              title="订单与收货"
              section={query.data.record.fulfillment}
              render={renderFulfillment}
            />
            <SectionData
              title="附件"
              section={query.data.record.attachments}
              render={renderList("有效附件")}
            />
            <SectionData
              title="发票"
              section={query.data.record.invoices}
              render={renderList("发票")}
            />
            <SectionData
              title="付款"
              section={query.data.record.payments}
              render={renderList("付款尝试")}
            />
            <SectionData
              title="退款"
              section={query.data.record.refunds}
              render={renderList("退款明细")}
            />
            <SectionData
              title="三单匹配"
              section={query.data.record.match}
              render={renderMatch}
            />
            <SectionData
              title="预算对账"
              section={query.data.record.budget}
              render={renderBudget}
            />
            <Section title="事件 Releases">
              <p className="text-xs text-muted">
                {query.data.releases.length} 条只追加事件 · schema {query.data.schema_version}
              </p>
              {query.data.releases.length > 0 && (
                <table className="mt-2 w-full text-left text-xs">
                  <thead>
                    <tr className="text-muted">
                      <th className="py-1 pr-3 font-normal">事件</th>
                      <th className="py-1 pr-3 font-normal">金额</th>
                      <th className="py-1 font-normal">时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {query.data.releases.map((release) => (
                      <tr key={release.id} className="border-t border-line">
                        <td className="py-1 pr-3 font-mono">{release.event_type}</td>
                        <td className="py-1 pr-3 font-mono">{releaseAmount(release.payload)}</td>
                        <td className="py-1">{formatDate(release.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Section>
          </div>
        )}
      </div>
    </Card>
  );
}
