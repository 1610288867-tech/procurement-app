import type { UseQueryResult } from "@tanstack/react-query";

import type { SubmissionPreview } from "../api/client";
import { formatFen } from "../lib/money";
import { Badge, Button, Card, ErrorNote, SkeletonTable } from "./ui";

const AREA_LABEL = {
  REQUEST: "申请与明细",
  APPROVAL: "审批链",
  BUDGET: "预算",
} as const;

export function SubmissionPreview({
  query,
  onRefresh,
}: {
  query: UseQueryResult<SubmissionPreview, Error>;
  onRefresh: () => void;
}) {
  return (
    <Card
      title="提交前检查"
      id="section-preview"
      description="预演只是快照；最终结果由正式提交接口与数据库条件更新决定。"
      action={
        <Button size="sm" variant="ghost" onClick={onRefresh} disabled={query.isFetching}>
          {query.isFetching ? "检查中…" : "重新检查"}
        </Button>
      }
    >
      <div data-testid="submission-preview">
        <ErrorNote error={query.error} />
        {query.isPending && <SkeletonTable rows={3} />}
        {query.data && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={query.data.can_submit ? "success" : "warning"}>
                {query.data.can_submit ? "当前检查通过" : "存在待处理问题"}
              </Badge>
              <span className="text-xs text-muted">
                基于草稿第 {query.data.request_version} 版 · 策略第 {query.data.policy_version} 版
              </span>
            </div>

            <div>
              <h3 className="text-sm font-medium text-ink">审批链</h3>
              {query.data.approval_steps.length > 0 && (
                <ul className="mt-2 space-y-2">
                  {query.data.approval_steps.map((step) => (
                    <li
                      key={step.order}
                      className="rounded-lg border border-line bg-section/50 p-3 text-sm"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-ink">第 {step.order} 级</span>
                        <span className="text-body">{step.role}</span>
                        <Badge>{step.mode === "ALL" ? "会签" : "或签"}</Badge>
                        {step.source === "URGENCY" && <Badge tone="warning">加急追加</Badge>}
                      </div>
                      <p className="mt-1 text-xs text-muted">
                        {step.reason} · 候选 {step.candidate_count} 人 · 预计建{" "}
                        {step.planned_task_count} 条任务
                        {step.clause_key && (
                          <span className="font-mono"> · {step.clause_key}</span>
                        )}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {query.data.budget && (
              <div>
                <h3 className="text-sm font-medium text-ink">预算</h3>
                <dl className="mt-2 grid grid-cols-2 gap-3 text-sm md:grid-cols-3">
                  {[
                    ["总额", query.data.budget.total_fen],
                    ["已预留", query.data.budget.reserved_fen],
                    ["已花", query.data.budget.spent_fen],
                    ["可用", query.data.budget.available_fen],
                    ["本次需要", query.data.budget.required_fen],
                    ["预计余额", query.data.budget.projected_available_fen],
                  ].map(([label, value]) => (
                    <div key={label as string} className="rounded-lg bg-section/50 p-3">
                      <dt className="text-xs text-muted">{label as string}</dt>
                      <dd className="mt-1 font-medium tabular-nums text-ink">
                        {formatFen(value as number)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}

            <div>
              <h3 className="text-sm font-medium text-ink">问题清单</h3>
              {query.data.issues.length === 0 ? (
                <p className="mt-2 text-sm text-muted">没有发现阻止提交的问题。</p>
              ) : (
                <ul className="mt-2 space-y-2">
                  {query.data.issues.map((issue, index) => (
                    <li
                      key={`${issue.code}-${index}`}
                      role="alert"
                      className="rounded-lg border border-warning/30 bg-warning-bg p-3 text-sm text-warning"
                    >
                      <span className="font-medium">{AREA_LABEL[issue.area]}</span>
                      <span className="ml-2 font-mono text-xs">{issue.code}</span>
                      <p className="mt-1">{issue.message}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </div>
    </Card>
  );
}
