/** 审批任务详情：申请全貌 + 审批链 + 通过/驳回（M6）。
 *
 * 三件事必须出现在这一页上，缺一件审批人就做不了判断：
 *
 * 1. **申请全貌**（标题、品类、金额、加急、提交时间）；
 * 2. **审批链全貌**（前面谁批过了、我这一级是第几级、后面还有几级）；
 * 3. **通过 / 驳回**，且驳回**意见必填** —— 它是申请人唯一能看到的理由。
 *
 * ============================ 为什么改成"左内容 + 右决策" ============================
 * 原来决策区在正文中间，滚到下面才看得到按钮；而这一页唯一的目的就是"做个决定"。
 * 现在右栏粘着决策卡：滚到明细的哪一段，意见框和按钮都在手边。
 *
 * ============================ 权限不是这一页说了算 ============================
 * 界面只对"当前这一级"显示按钮，但**真正拦住越级审批的是后端**：
 * 决定接口会把 `step_order = current_step_order` 写进 `WHERE`，
 * 不属于当前级一律 403（可见但还没轮到 → 403；不在可见范围 → 404）。
 */

import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError } from "../../api/client";
import {
  useApproveTask,
  useClaimTask,
  useRejectTask,
  useTaskDetail,
} from "../../api/hooks/useApprovals";
import { ApprovalTimeline, roleLabel } from "../../components/ApprovalTimeline";
import { useConfirm, useToast } from "../../components/Feedback";
import {
  Button,
  Card,
  ErrorNote,
  Field,
  Loading,
  PageHeader,
  RequestStatusBadge,
  TaskStatusBadge,
} from "../../components/ui";
import { formatDateTime } from "../../lib/datetime";
import { formatFen } from "../../lib/money";

export default function TaskDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const detail = useTaskDetail(id || null);
  const toast = useToast();
  const confirm = useConfirm();

  const claim = useClaimTask();
  const approve = useApproveTask();
  const reject = useRejectTask();

  const [comment, setComment] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);

  if (detail.isPending) return <Loading label="加载审批任务…" />;
  if (detail.error) {
    return (
      <>
        <PageHeader
          title="审批任务"
          breadcrumb={[
            { label: "首页", to: "/" },
            { label: "我的待办", to: "/approvals/tasks" },
            { label: "审批任务" },
          ]}
        />
        <Card>
          <ErrorNote error={detail.error} />
          <p className="mt-2 text-sm text-muted">
            {detail.error instanceof ApiError && detail.error.status === 403
              ? "这张单子还没轮到您这一级，或者任务不是分配给您的。等轮到时会出现在「我的待办」里。"
              : detail.error instanceof ApiError && detail.error.status === 404
                ? "没有找到这条待办 —— 可能已经被处理，或者申请人撤回了。"
                : "这条待办暂时打不开，可以回到列表重试。"}
          </p>
          <Link to="/approvals/tasks" className="mt-4 inline-block text-sm text-body hover:underline">
            ← 回到我的待办
          </Link>
        </Card>
      </>
    );
  }
  if (!detail.data) return null;

  const { task, request, steps, current_step_order, assignee_name } = detail.data;
  const isCurrentStep = task.step_order === current_step_order;
  const canDecide = isCurrentStep && task.status === "PENDING";
  const needsClaim = canDecide && task.assignee_id === null && task.mode === "SINGLE";
  // 2A.10（审查 #17，2026-12-22）：对人说"第几级"用**排序序号**（1..N），
  // 内部流程判定仍用 step_order（10/20 是策略里的间隔，不是级次）。
  const sortedSteps = [...steps].sort((a, b) => a.step_order - b.step_order);
  const stepRank = (order: number) =>
    sortedSteps.findIndex((step) => step.step_order === order) + 1;
  const totalSteps = sortedSteps.length;

  /** 409 = 别人抢先处理了（或版本过期）。提示刷新，不假装成功。 */
  function explain(error: unknown): string | null {
    if (!error) return null;
    if (error instanceof ApiError && error.status === 409) {
      return "这条任务刚刚被处理过了（可能是别人抢先一步）。请刷新后再看。";
    }
    if (error instanceof ApiError && error.status === 403) {
      return "这张单子还没轮到这一级，或不是分配给您的。";
    }
    if (error instanceof ApiError && error.status === 404) {
      return "这条待办已经不存在了，可能被撤回或撤销。";
    }
    return error instanceof Error ? error.message : "操作没有成功，请重试。";
  }

  async function onApprove() {
    setLocalError(null);
    // steps 是策略的级列表，order 通常按 10/20/30 间隔 —— `step_order + 1`
    // 永远匹配不到任何一级，确认框于是恒显示"这是最后一级"。
    // 下一步 = 排序后**严格大于当前级**的最近一级。
    const nextStep = [...steps]
      .sort((a, b) => a.step_order - b.step_order)
      .find((step) => step.step_order > task.step_order);
    const finished = !nextStep;
    const ok = await confirm({
      title: "通过这张申请？",
      description: (
        <>
          <p>
            {finished
              ? `这是最后一级（共 ${totalSteps} 级），通过后申请会进入履约流程。`
              : `通过后会转给下一级（第 ${stepRank(nextStep.step_order)} 级 · 共 ${totalSteps} 级 · ${roleLabel(nextStep.role)}）。`}
          </p>
          <p className="text-muted">
            意见{comment.trim() ? "：「" + comment.trim() + "」" : "留空，申请人只会看到「已通过」。"}
          </p>
        </>
      ),
      confirmLabel: "通过",
    });
    if (!ok) return;

    approve.mutate(
      {
        id: task.id,
        version: task.version,
        comment: comment.trim() || null,
        requestId: request.id,
      },
      {
        onSuccess: (result) => {
          toast.success(
            result.request_status === "IN_APPROVAL" ? "已通过，转给下一级" : "已通过，审批完成",
          );
          // 一级过完只是往下走；全部过完主单会离开 IN_APPROVAL
          if (result.request_status !== "IN_APPROVAL") {
            navigate(`/requests/${request.id}`);
          } else {
            navigate("/approvals/tasks");
          }
        },
        onError: (error) => {
          const message = explain(error);
          setLocalError(message);
          if (message) toast.error(message);
        },
      },
    );
  }

  async function onReject() {
    setLocalError(null);
    if (!comment.trim()) {
      setLocalError("驳回必须填写意见 —— 它是申请人唯一能看到的理由。");
      return;
    }
    const ok = await confirm({
      title: "驳回这张申请？",
      description: (
        <>
          <p>申请会停在您这一级，前面的审批记录保留，后面的级别不再继续。</p>
          <p className="rounded-sm bg-section px-2 py-1 text-ink">「{comment.trim()}」</p>
          <p className="text-muted">这段话申请人会看到，请写清依据。</p>
        </>
      ),
      confirmLabel: "驳回",
      danger: true,
    });
    if (!ok) return;

    reject.mutate(
      { id: task.id, version: task.version, comment: comment.trim(), requestId: request.id },
      {
        onSuccess: () => {
          toast.success("已驳回，申请人会看到您的意见");
          navigate("/approvals/tasks");
        },
        onError: (error) => {
          const message = explain(error);
          setLocalError(message);
          if (message) toast.error(message);
        },
      },
    );
  }

  function onClaim() {
    setLocalError(null);
    claim.mutate(
      { id: task.id, version: task.version, requestId: request.id },
      {
        onSuccess: () => toast.success("已认领，现在可以处理了"),
        onError: (error) => {
          const message = explain(error);
          setLocalError(message);
          if (message) toast.error(message);
        },
      },
    );
  }

  return (
    <>
      <PageHeader
        title={request.title}
        description={`${request.code} · ${request.category_name} · 提交于 ${
          request.submitted_at ? formatDateTime(request.submitted_at) : "—"
        }`}
        action={<RequestStatusBadge status={request.status} />}
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "我的待办", to: "/approvals/tasks" },
          { label: "审批任务" },
        ]}
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-6">
          <Card title="申请内容">
            <dl className="grid grid-cols-1 gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
              <div>
                <dt className="text-muted">品类</dt>
                <dd className="text-ink">{request.category_name}</dd>
              </div>
              <div>
                <dt className="text-muted">金额</dt>
                <dd className="font-mono text-ink">{formatFen(request.amount_total_fen)}</dd>
              </div>
              <div>
                <dt className="text-muted">紧急程度</dt>
                <dd className="text-ink">
                  {request.urgency === "URGENT" ? (
                    <span className="rounded-sm bg-danger-bg px-1.5 py-0.5 text-xs text-danger">
                      加急
                    </span>
                  ) : (
                    "普通"
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-muted">申请状态</dt>
                <dd>
                  <RequestStatusBadge status={request.status} />
                </dd>
              </div>
            </dl>
            <Link
              to={`/requests/${request.id}`}
              className="mt-4 inline-block text-sm text-body hover:underline"
            >
              查看完整申请（含明细与操作时间线）→
            </Link>
          </Card>

          <Card
            title="审批链"
            description="只有轮到这一级的任务会出现在待办里；未开始的级别不会提前可见。"
          >
            <ApprovalTimeline steps={steps} currentStepOrder={current_step_order} />
          </Card>
        </div>

        <div>
          <Card title="我的审批">
            <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
              <span className="font-medium text-ink">
                第 {stepRank(task.step_order)} 级（共 {totalSteps} 级） · {roleLabel(task.role)}
              </span>
              <TaskStatusBadge status={task.status} />
              {task.mode === "ALL" && (
                <span className="rounded-sm bg-section px-2 py-0.5 text-xs text-muted">
                  会签：本级所有人都要通过
                </span>
              )}
              {task.mode === "SINGLE" && (
                <span className="rounded-sm bg-section px-2 py-0.5 text-xs text-muted">
                  或签：本级任一人通过即可
                </span>
              )}
              {assignee_name && (
                <span className="text-xs text-muted">已由 {assignee_name} 认领</span>
              )}
            </div>

            {localError && (
              <p role="alert" className="mb-3 rounded-md bg-danger-bg px-3 py-2 text-sm text-danger">
                {localError}
              </p>
            )}
            <ErrorNote error={approve.error ?? reject.error ?? claim.error} />

            {!canDecide && (
              <p className="rounded-md bg-section px-3 py-2 text-sm text-muted">
                {isCurrentStep
                  ? `这条任务已经处理过了（${task.status}）。`
                  : `这张单子现在在第 ${stepRank(current_step_order)} 级，还没轮到第 ${stepRank(task.step_order)} 级 —— 所以现在不能处理。`}
              </p>
            )}

            {canDecide && (
              <div className="space-y-3">
                <Field label="审批意见" hint="通过时可以留空；驳回时必填，申请人会看到。">
                  <textarea
                    className="w-full rounded-md border border-line-strong bg-white px-3 py-2 text-sm text-ink transition-colors placeholder:text-faint hover:border-faint focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    rows={3}
                    value={comment}
                    onChange={(event) => setComment(event.target.value)}
                    maxLength={2000}
                    placeholder="写清依据，例如：比价材料齐全，同意采购。"
                  />
                </Field>

                {needsClaim ? (
                  <>
                    <Button block disabled={claim.isPending} onClick={onClaim}>
                      {claim.isPending ? "认领中…" : "认领这条任务"}
                    </Button>
                    <p className="text-xs text-muted">
                      或签任务先到先得：认领之后这条任务就归您，别人再点会被拒绝。
                    </p>
                  </>
                ) : (
                  <div className="flex flex-col gap-2">
                    <Button block disabled={approve.isPending} onClick={() => void onApprove()}>
                      {approve.isPending ? "提交中…" : "通过"}
                    </Button>
                    <Button
                      variant="danger"
                      block
                      disabled={reject.isPending}
                      onClick={() => void onReject()}
                    >
                      {reject.isPending ? "提交中…" : "驳回"}
                    </Button>
                  </div>
                )}
              </div>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}
