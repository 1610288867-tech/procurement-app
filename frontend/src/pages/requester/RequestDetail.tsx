/** 申请详情：内容 + 明细 + 审批进度 + 附件 + 时间线（M5；M9 起加附件与事件流水）。
 *
 * 三个按钮的出现条件是**状态决定的**（草稿可改可提交，审批中只能撤回）——
 * 但真正拦住的永远是后端：前端藏按钮只是别让人点了白点。
 *
 * ============================ M9：两个时间轴是分开的 ============================
 * 「审批进度」读 `approval_tasks`（卡片 + `ApprovalTimeline`，回答"卡在谁那里"）；
 * 「时间线」读 `request_events`（`RequestTimeline`，回答"经历过什么"）。
 * 数据来源不同、语义不同，所以是两个组件、两个分区 —— 详见 `RequestTimeline` 的文件头。
 *
 * ============================ 版式：主栏 + 右栏 ============================
 * 改之前是「正文 + 180px 只有目录」。问题是**用户来这一页最想看的四件事**
 * （多少钱、到哪一步了、我该做什么、什么时候提交的）散在正文各处，
 * 要滚到中间才凑齐。现在右栏给一张固定的「概要 + 操作」卡：
 * 金额与状态在第一屏就完整，提交/撤回就在旁边 —— 这是主流详情页的常见结构。
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../../api/client";
import type { Category, ItemInput } from "../../api/client";
import { useRequestFlow } from "../../api/hooks/useApprovals";
import { useSubmissionPreview } from "../../api/hooks/useControl";
import { useCategories } from "../../api/hooks/useCatalog";
import { useMe } from "../../api/hooks/useAuth";
import { useRequestDetail } from "../../api/hooks/useRequests";
import {
  useConfirmTermination,
  useCopyAsDraft,
  useDiscardRequest,
  useRequestTermination,
  useSaveDraft,
  useSubmitRequest,
  useWithdrawRequest,
} from "../../api/hooks/useRequests";
import { formatDate, formatDateTime } from "../../lib/datetime";
import { fenToYuan, formatFen, yuanToFen } from "../../lib/money";
import { newIdempotencyKey } from "../../lib/idempotency";
import { useConfirm, useToast } from "../../components/Feedback";
import { ApprovalTimeline } from "../../components/ApprovalTimeline";
import { AttachmentSection } from "../../components/AttachmentSection";
import { ControlEvidence } from "../../components/ControlEvidence";
import { DecisionSnapshot } from "../../components/DecisionSnapshot";
import { RequestTimeline } from "../../components/RequestTimeline";
import { TrackingStages } from "../../components/TrackingStages";
import { SubmissionPreview } from "../../components/SubmissionPreview";
import {
  Button,
  Card,
  Cell,
  ErrorNote,
  Field,
  HintNote,
  Input,
  Loading,
  PageHeader,
  PageToc,
  RequestStatusBadge,
  Row,
  Table,
} from "../../components/ui";

/** 履约链上的状态（M10）：这些情况下这张单子已经进了"审批通过之后"的流程，
 *  详情页要给一个跳去履约工作台的入口。**与后端状态机同源** ——
 *  `SOURCING` 之前的单子没有履约可做，给入口只会让人点进去看到空工作台。 */
const FULFILLMENT_STATUSES = [
  "SOURCING",
  "AWARDED",
  "ORDERED",
  "RECEIVED",
  "INVOICED",
  "PAID",
  "CLOSED",
];

type LineRow = {
  name: string;
  spec: string;
  quantity: string;
  unit: string;
  unitPriceYuan: string;
};

type FormSchema = {
  properties?: Record<string, { type?: string; title?: string; format?: string }>;
};

/** 动态表单值 → 人能扫的一行字。
 *
 * 改之前这里直接 `<pre>{JSON.stringify(form_data, null, 2)}</pre>`：
 * 审批人看到的是 `{"delivery_weeks": 4, "site": "总部"}`。
 * 值本身没错，但"要不要批"这件事不该靠读 JSON 来判断。
 */
function formatFormValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") return String(value);
  if (typeof value === "string") {
    // 日期字段（`type: "date"`）后端存的是 ISO 字符串
    if (/^\d{4}-\d{2}-\d{2}/.test(value)) return formatDate(value);
    return value;
  }
  return JSON.stringify(value);
}

export default function RequestDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const detail = useRequestDetail(id || null);
  const me = useMe();
  // 审批进度（M6）：草稿没有审批流，所以这个查询会 404 —— 由 useRequestFlow 关掉重试
  const flow = useRequestFlow(id || null);
  const trackingQuery = useQuery({
      queryKey: ["tracking", id],
      queryFn: () => api.tracking(id),
      enabled: id !== undefined,
    });
  // 品类只用来把 `form_data` 的 key 翻成人话（字段标题在 `form_schema` 里）
  const categoriesQuery = useCategories();
  const toast = useToast();
  const confirm = useConfirm();

  const saveDraft = useSaveDraft();
  const submit = useSubmitRequest();
  const withdraw = useWithdrawRequest();
  const discard = useDiscardRequest();
  const termination = useRequestTermination();
  const confirmTermination = useConfirmTermination();
  const copyAsDraft = useCopyAsDraft();

  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState("");
  const [reason, setReason] = useState("");
  const [neededOn, setNeededOn] = useState("");
  const [lines, setLines] = useState<LineRow[]>([]);
  const [showTermination, setShowTermination] = useState(false);
  const [terminationReason, setTerminationReason] = useState("");
  // 幂等键**不能整页复用**：保存修改会把 version +1，同一个键再提交就是
  // "同键不同载荷"（409），这张单子从此提交不了。保存成功与提交成功之后都换一把新的。
  const [submitKey, setSubmitKey] = useState(() => newIdempotencyKey());
  const [localError, setLocalError] = useState<string | null>(null);
  const [showPreview, setShowPreview] = useState(false);
  const [showEvidence, setShowEvidence] = useState(false);

  const request = detail.data?.request;
  const preview = useSubmissionPreview(
    request?.id ?? null,
    request?.version ?? null,
    request?.status === "DRAFT" && showPreview,
  );
  const categories: Category[] = categoriesQuery.data ?? [];
  const category = request
    ? categories.find((item) => item.id === request.category_id)
    : undefined;

  function startEditing() {
    if (!detail.data) return;
    setTitle(detail.data.request.title);
    setReason(detail.data.request.reason ?? "");
    setNeededOn(detail.data.request.needed_on ?? "");
    setLines(
      detail.data.items.map((item) => ({
        name: item.name,
        spec: item.spec ?? "",
        quantity: String(item.quantity),
        unit: item.unit ?? "",
        unitPriceYuan: fenToYuan(item.unit_price_fen),
      })),
    );
    setLocalError(null);
    setEditing(true);
  }

  async function saveEdits() {
    if (!request) return;
    setLocalError(null);
    // 空标题在**发请求之前**就拦下：明细校验通过而标题为空时，
    // 旧顺序会先落一次主单再在明细上失败，留下"题面已改、明细没改"的半截草稿。
    if (!title.trim()) {
      setLocalError("标题不能为空");
      return;
    }

    let items: ItemInput[];
    try {
      items = lines.map((line, index) => {
        const quantity = Number(line.quantity);
        if (!Number.isInteger(quantity) || quantity < 1) {
          throw new Error(`第 ${index + 1} 行：数量必须是 ≥ 1 的整数`);
        }
        const unit = line.unit.trim();
        if (!unit) {
          throw new Error(`第 ${index + 1} 行：单位不能为空`);
        }
        return {
          name: line.name.trim(),
          spec: line.spec.trim() || null,
          quantity,
          unit,
          unit_price_fen: yuanToFen(line.unitPriceYuan),
        };
      });
    } catch (error) {
      setLocalError((error as Error).message);
      return;
    }

    // **合并保存**（2026-12-22）：题面与明细一次提交，后端同一个事务——
    // 任何一处不合法时什么都没写，"先存哪个"的顺序问题从根上消失。
    try {
      await saveDraft.mutateAsync({
        id: request.id,
        version: request.version,
        title: title.trim(),
        reason: reason.trim() || null,
        urgency: request.urgency,
        form_data: request.form_data ?? {},
        needed_on: neededOn || null,
        items,
      });
      setEditing(false);
      setSubmitKey(newIdempotencyKey());
      // 旧预演对应旧金额；保存后必须重新检查，不能让用户按旧快照提交。
      setShowPreview(false);
      toast.success("修改已保存");
    } catch {
      // 失败即整体未动，错误原文已由 ErrorNote 展示
    }
  }

  function onSubmit() {
    if (!request) return;
    submit.mutate(
      { id: request.id, version: request.version, idempotencyKey: submitKey },
      {
        onSuccess: () => {
          setSubmitKey(newIdempotencyKey());
            setShowEvidence(true);
          toast.success("已提交，接下来由审批人处理");
        },
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  async function onWithdraw() {
    if (!request) return;
    const ok = await confirm({
      title: "撤回这张申请？",
      description: (
        <>
          <p>{request.code} 会退出审批，已经审过的记录仍留在时间线里。</p>
          <p className="text-muted">
            撤回是终态：这张申请不能再修改、也不能重新提交；如需采购请重新创建一张申请。
          </p>
        </>
      ),
      confirmLabel: "撤回申请",
    });
    if (!ok) return;

    withdraw.mutate(
      { id: request.id, version: request.version, idempotencyKey: newIdempotencyKey() },
      {
        onSuccess: () => toast.success("已撤回（终态）；如需采购请重新创建申请"),
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  async function onDiscard() {
    if (!request) return;
    const ok = await confirm({
      title: "丢弃这张申请？",
      description: (
        <>
          <p>{request.code} 会被移入「已丢弃」，不再出现在审批里。</p>
          <p className="text-muted">
            它不是物理删除 —— 之后在筛选里选「已丢弃」还能查看，但不能找回或重新提交。
          </p>
        </>
      ),
      confirmLabel: "丢弃这张申请",
      danger: true,
    });
    if (!ok) return;

    discard.mutate(
      { id: request.id, version: request.version },
      {
        onSuccess: () => {
          toast.success("已移入「已丢弃」");
          navigate("/requests");
        },
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  /** 终止两步（口径⑤）：发起不改状态、只挂终止意愿；财务确认才关单并释放预留。 */
  async function onRequestTermination() {
    if (!request) return;
    const trimmed = terminationReason.trim();
    if (!trimmed) {
      setLocalError("发起终止必须写明理由");
      return;
    }
    const ok = await confirm({
      title: "发起终止这张申请？",
      description: (
        <>
          <p>{request.code} 会被挂起一笔待财务确认的终止记录。</p>
          <p className="text-muted">
            发起不改变状态：财务确认后才正式终止并释放预算预留。
          </p>
        </>
      ),
      confirmLabel: "发起终止",
    });
    if (!ok) return;

    termination.mutate(
      { id: request.id, reason: trimmed, idempotencyKey: newIdempotencyKey() },
      {
        onSuccess: () => {
          setShowTermination(false);
          setTerminationReason("");
          toast.success("已发起终止，等待财务确认");
        },
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  async function onConfirmTermination() {
    if (!request) return;
    const ok = await confirm({
      title: "确认终止这张申请？",
      description: (
        <>
          <p>{request.code} 会推进到「已终止」（终态），预算预留同时释放。</p>
          <p className="text-muted">
            这一步不可撤销：询价、定标、下单都不会再进行。
          </p>
        </>
      ),
      confirmLabel: "确认终止",
      danger: true,
    });
    if (!ok) return;

    confirmTermination.mutate(
      { id: request.id, version: request.version, idempotencyKey: newIdempotencyKey() },
      {
        onSuccess: () => toast.success("已终止，预算预留已释放"),
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  /** 复制为新草稿（添加项 4）：带品类/加急/题面/明细，不带附件与审批历史。 */
  async function onCopyAsDraft() {
    if (!request) return;
    const ok = await confirm({
      title: "复制为新草稿？",
      description: (
        <>
          <p>会基于 {request.code} 创建一张新草稿，带入品类、加急与明细。</p>
          <p className="text-muted">
            附件、审批记录与预算归属不会带入；原申请保持不变。
          </p>
        </>
      ),
      confirmLabel: "复制为新草稿",
    });
    if (!ok) return;

    copyAsDraft.mutate(
      { id: request.id },
      {
        onSuccess: (created) => {
          toast.success("已创建新草稿");
          navigate(`/requests/${created.id}`);
        },
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  if (detail.isPending) {
    return (
      <Card>
        <Loading />
      </Card>
    );
  }

  if (detail.isError || !detail.data || !request) {
    return (
      <Card>
        <ErrorNote error={detail.error} />
        <p className="text-sm text-muted">
          看不到这张申请（可能不存在，或者不在你的可见范围内）。
        </p>
        <Link to="/requests" className="mt-3 inline-block text-sm text-body hover:underline">
          ← 回到列表
        </Link>
      </Card>
    );
  }

  const formEntries = Object.entries(request.form_data ?? {}).filter(
    ([key]) => key !== "expected_date",
  );
  const properties = (category?.form_schema as FormSchema | undefined)?.properties ?? {};

  // ---- 终止（口径⑤）：入口由「角色 × 状态 × 是否已有挂起的发起」共同决定 ----
  // 前端藏按钮只是别让人点了白点，真正的拦截在后端（require_roles + 状态机 + 事件守卫）。
  const roles = me.data?.roles ?? [];
  // 2A.6（审查 #14，2026-12-22）：提交/撤回/复制等**属主动作**只对属主渲染 ——
  // 之前任何可见者都看得到按钮，点了才吃 403 留痕（留痕是兜底，不是交互设计）。
  const isOwner = request.requester_id === me.data?.id;
  const terminable = request.status === "SOURCING" || request.status === "AWARDED";
  const pendingTermination =
    detail.data.timeline.some((event) => event.event_type === "REQUEST_TERMINATION_REQUESTED") &&
    !detail.data.timeline.some((event) => event.event_type === "REQUEST_TERMINATED");
  const canInitiateTermination =
    terminable &&
    !pendingTermination &&
    (roles.includes("PROCUREMENT") || roles.includes("ADMIN"));
  const canConfirmTermination =
    terminable &&
    pendingTermination &&
    (roles.includes("FINANCE") || roles.includes("ADMIN"));
  // 已结束的单子可以复制为新草稿（添加项 4）—— 后端仍有状态与属主闸
  const copyable =
    isOwner &&
    ["WITHDRAWN", "REJECTED", "DISCARDED", "TERMINATED"].includes(request.status);

  return (
    <>
      <PageHeader
        title={request.title}
        description={`${request.code} · ${formatFen(request.amount_total_fen)}`}
        action={<RequestStatusBadge status={request.status} />}
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "我的申请", to: "/requests" },
          { label: "申请详情" },
        ]}
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_260px]">
        <div className="min-w-0 space-y-6">
          <Card title="申请内容" id="section-content">
            {!editing ? (
              <div className="space-y-4">
                <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm">
                  <Detail label="紧急程度" value={request.urgency === "URGENT" ? "加急" : "普通"} />
                  <Detail label="金额" value={formatFen(request.amount_total_fen)} mono />
                  <Detail
                    label="需求日期"
                    value={request.needed_on ? formatDate(request.needed_on) : "—"}
                  />
                  <Detail label="创建时间" value={formatDateTime(request.created_at)} />
                  <Detail
                    label="提交时间"
                    value={request.submitted_at ? formatDateTime(request.submitted_at) : "—"}
                  />
                </dl>
                {request.reason && (
                  <div className="text-sm">
                    <p className="text-muted">说明</p>
                    <p className="mt-0.5 whitespace-pre-wrap text-body">{request.reason}</p>
                  </div>
                )}
                {formEntries.length > 0 && (
                  <div className="text-sm">
                    <p className="text-muted">品类表单</p>
                    <dl className="mt-1 grid gap-x-6 gap-y-2 rounded-md bg-section p-3 sm:grid-cols-2">
                      {formEntries.map(([key, value]) => (
                        <div key={key}>
                          <dt className="text-xs text-muted">{properties[key]?.title ?? key}</dt>
                          <dd className="text-body">{formatFormValue(value)}</dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-4">
                <Field label="标题">
                  <Input
                    value={title}
                    onChange={(event) => setTitle(event.target.value)}
                    required
                    maxLength={200}
                  />
                </Field>
                <Field label="说明">
                  <textarea
                    className="rounded-md border border-line-strong bg-white px-3 py-2 text-sm text-ink transition-colors placeholder:text-faint hover:border-faint focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    rows={2}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                    maxLength={2000}
                  />
                </Field>
                <Field label="需求日期">
                  <Input
                    type="date"
                    value={neededOn}
                    onChange={(event) => setNeededOn(event.target.value)}
                  />
                </Field>

                <div>
                  <p className="text-sm font-medium text-body">明细</p>
                  <div className="mt-2 space-y-2">
                    {lines.map((line, index) => (
                      <div key={index} className="flex flex-wrap items-end gap-2">
                        <Field label="名称" className="min-w-40 flex-1">
                          <Input
                            value={line.name}
                            onChange={(event) =>
                              setLines((current) =>
                                current.map((item, i) =>
                                  i === index ? { ...item, name: event.target.value } : item,
                                ),
                              )
                            }
                            required
                          />
                        </Field>
                        <Field label="规格" className="min-w-32">
                          <Input
                            value={line.spec}
                            onChange={(event) =>
                              setLines((current) =>
                                current.map((item, i) =>
                                  i === index ? { ...item, spec: event.target.value } : item,
                                ),
                              )
                            }
                          />
                        </Field>
                        <Field label="数量" className="w-24">
                          <Input
                            className="text-right"
                            type="number"
                            min={1}
                            step={1}
                            value={line.quantity}
                            onChange={(event) =>
                              setLines((current) =>
                                current.map((item, i) =>
                                  i === index
                                    ? { ...item, quantity: event.target.value }
                                    : item,
                                ),
                              )
                            }
                            required
                          />
                        </Field>
                        <Field label="单位" className="w-24">
                          <Input
                            value={line.unit}
                            onChange={(event) =>
                              setLines((current) =>
                                current.map((item, i) =>
                                  i === index ? { ...item, unit: event.target.value } : item,
                                ),
                              )
                            }
                            placeholder="台 / 件"
                            required
                            maxLength={20}
                          />
                        </Field>
                        <Field label="单价（元）" className="w-32">
                          <Input
                            className="text-right"
                            inputMode="decimal"
                            value={line.unitPriceYuan}
                            onChange={(event) =>
                              setLines((current) =>
                                current.map((item, i) =>
                                  i === index
                                    ? { ...item, unitPriceYuan: event.target.value }
                                    : item,
                                ),
                              )
                            }
                            required
                          />
                        </Field>
                        <button
                          type="button"
                          disabled={lines.length === 1}
                          onClick={() =>
                            setLines((current) => current.filter((_, i) => i !== index))
                          }
                          className="pb-2 text-xs text-muted hover:text-danger disabled:opacity-30"
                        >
                          删除
                        </button>
                      </div>
                    ))}
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      setLines([
                        ...lines,
                        {
                          name: "",
                          spec: "",
                          quantity: "1",
                          unit: "",
                          unitPriceYuan: "",
                        },
                      ])
                    }
                    className="mt-3 text-sm text-body hover:underline"
                  >
                    + 加一行
                  </button>
                </div>

                <div className="flex items-center gap-3">
                  <Button
                    onClick={saveEdits}
                    disabled={saveDraft.isPending}
                  >
                    {saveDraft.isPending ? "保存中…" : "保存"}
                  </Button>
                  <button
                    type="button"
                    onClick={() => setEditing(false)}
                    className="text-sm text-muted hover:underline"
                  >
                    取消
                  </button>
                </div>
              </div>
            )}

            {localError && (
              <p
                role="alert"
                className="mt-3 whitespace-pre-wrap rounded-md border border-danger/30 bg-danger-bg px-3 py-2 text-sm text-danger"
              >
                {localError}
              </p>
            )}
            <ErrorNote
              error={
                saveDraft.error ??
                submit.error ??
                withdraw.error ??
                discard.error ??
                termination.error ??
                confirmTermination.error ??
                copyAsDraft.error
              }
            />
          </Card>

          {request.status === "DRAFT" && showPreview && (
            <SubmissionPreview
              query={preview}
              onRefresh={() => void preview.refetch()}
            />
          )}

          <Card
            title="明细"
            id="section-items"
            description={`共 ${detail.data.items.length} 行；合计金额由系统按明细计算。`}
          >
            <Table
              caption="申请明细"
              dense
              head={["#", "名称", "规格", "数量", "单位", "单价", "金额"]}
            >
              {detail.data.items.map((item) => (
                <Row key={item.id}>
                  <Cell className="text-muted">{item.line_no}</Cell>
                  <Cell>{item.name}</Cell>
                  <Cell className="text-muted">{item.spec ?? "—"}</Cell>
                  <Cell className="text-right font-mono">{item.quantity}</Cell>
                  <Cell>{item.unit ?? "—"}</Cell>
                  <Cell className="text-right font-mono">{formatFen(item.unit_price_fen)}</Cell>
                  <Cell className="text-right font-mono">{formatFen(item.amount_fen)}</Cell>
                </Row>
              ))}
            </Table>
            {detail.data.items.length === 0 && (
              <p className="text-sm text-muted">还没有明细，点「编辑草稿」加几行。</p>
            )}
          </Card>

          {/* 审批链进度（M6）：申请人也看得到 —— "卡在谁那里"是申请人最想知道的一件事。
              草稿还没有审批流，后端会 404，所以只在提交过之后才查（见 useRequestFlow 的 retry:false）。 */}
          {request.status !== "DRAFT" && (
            <Card
              title="审批进度"
              id="section-approval"
              description="按提交时的审批策略执行；之后改策略不会影响这张单。"
            >
              {flow.data ? (
                <ApprovalTimeline
                  steps={flow.data.steps}
                  currentStepOrder={flow.data.current_step_order}
                />
              ) : (
                <p className="text-sm text-muted">
                  {flow.isPending ? "加载中…" : "还没有审批链。"}
                </p>
              )}
              {flow.data && (
                <p className="mt-3 text-xs text-faint">
                  这一版策略是第 {flow.data.policy_version} 版。
                </p>
              )}
            </Card>
          )}

          {request.status !== "DRAFT" && (
            <DecisionSnapshot
              requestId={request.id}
              isAdmin={me.data?.roles.includes("ADMIN") === true}
            />
          )}

          {/* 履约链（M10）：审批通过之后这张单子会走到询价 / 订单 / 收货 / 发票 / 付款。
              这里只放一个**跳转入口**，不把整条链嵌进详情页 ——
              履约的每一步都有它自己的表单与角色（采购 / 收货 / 财务），
              嵌进来会让"谁能操作哪一步"在同一个页面里说不清。
              `?request=<id>` 让工作台一进去就展开这一张。 */}
          {FULFILLMENT_STATUSES.includes(request.status) && (
            <Card
              title="履约进度"
              id="section-fulfillment"
              description="询价定标 → 下单收货 → 收票匹配 → 付款归档，都在履约工作台里做。"
            >
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <RequestStatusBadge status={request.status} />
                <Link
                  className="text-primary hover:underline"
                  to={`/fulfillment?request=${request.id}`}
                >
                  在履约工作台里打开这笔单子 →
                </Link>
              </div>
              <div className="mt-3">
                <HintNote>
                  能不能操作某一步取决于你的角色（采购 / 收货 / 财务），
                  以及这张单子当前走到哪一步。后端每一步都会独立校验，
                  这里只是把入口放在顺手的地方。
                </HintNote>
              </div>
            </Card>
          )}

          {/* 附件（M9）：报价单、合同、发票。草稿阶段也能传 —— 报价单往往
              在提交前就先拿到了，没有理由卡到提交之后。 */}
          <Card
            title="附件"
            id="section-attachments"
            description="PDF / JPG / PNG，单个不超过 10 MB。文件名与内容都会校验，改扩展名没有用。"
          >
            <AttachmentSection requestId={request.id} />
          </Card>

          <Card
            title="时间线"
            id="section-timeline"
            description={`${detail.data.timeline.length} 条事件 · 只追加，永不修改`}
          >
            <RequestTimeline events={detail.data.timeline} />
          </Card>

          <Card
            title="全链路"
            id="section-tracking"
            description="申请 → 审批 → 询价定标 → 订单 → 收货 → 发票 → 付款（只读汇总，后端统一派生）"
          >
            {trackingQuery.isError ? (
              <ErrorNote error={trackingQuery.error} />
            ) : trackingQuery.data ? (
              <TrackingStages stages={trackingQuery.data.stages} />
            ) : (
              <Loading />
            )}
          </Card>

          {showEvidence && (
            <ControlEvidence
              requestId={request.id}
              requestCode={request.code}
              open={showEvidence}
            />
          )}
        </div>

        {/* 右栏：概要 + 操作（第一屏给全"多少钱 / 到哪一步 / 我该做什么"），
            下面是本页导航。窄屏时右栏落到正文之后，导航不占首屏。 */}
        <div className="space-y-4">
          <Card title="概要">
            <dl className="space-y-3 text-sm">
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted">状态</dt>
                <dd>
                  <RequestStatusBadge status={request.status} />
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">金额</dt>
                <dd className="font-mono text-ink">{formatFen(request.amount_total_fen)}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">紧急程度</dt>
                <dd className="text-body">
                  {request.urgency === "URGENT" ? "加急" : "普通"}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">创建</dt>
                <dd className="text-body">{formatDate(request.created_at)}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3">
                <dt className="text-muted">提交</dt>
                <dd className="text-body">
                  {request.submitted_at ? formatDate(request.submitted_at) : "—"}
                </dd>
              </div>
            </dl>

            {!editing && (
              <div className="mt-4 flex flex-col gap-2 border-t border-line pt-4">
                <Button
                  variant="ghost"
                  block
                  onClick={() => setShowEvidence((visible) => !visible)}
                >
                  {showEvidence ? "关闭内控证据" : "展开内控证据"}
                </Button>
                {request.status === "DRAFT" && isOwner && (
                  <>
                    <Button
                      block
                      disabled={submit.isPending}
                      onClick={onSubmit}
                    >
                      {submit.isPending ? "提交中…" : "提交审批"}
                    </Button>
                    <Button
                      variant="ghost"
                      block
                      onClick={() => setShowPreview((visible) => !visible)}
                    >
                      {showPreview ? "关闭提交前检查" : "提交前检查"}
                    </Button>
                    <Button variant="ghost" block onClick={startEditing}>
                      编辑草稿
                    </Button>
                    <button
                      type="button"
                      className="mt-1 self-center text-xs text-muted hover:text-danger"
                      disabled={discard.isPending}
                      onClick={() => void onDiscard()}
                    >
                      丢弃这张申请
                    </button>
                  </>
                )}
                {request.status === "IN_APPROVAL" && isOwner && (
                  <Button
                    variant="ghost"
                    block
                    disabled={withdraw.isPending}
                    onClick={() => void onWithdraw()}
                  >
                    {withdraw.isPending ? "撤回中…" : "撤回"}
                  </Button>
                )}
                {canInitiateTermination && !showTermination && (
                  <Button variant="ghost" block onClick={() => setShowTermination(true)}>
                    发起终止
                  </Button>
                )}
                {canInitiateTermination && showTermination && (
                  <div className="space-y-2">
                    <Field label="终止理由">
                      <textarea
                        className="rounded-md border border-line-strong bg-white px-3 py-2 text-sm text-ink transition-colors placeholder:text-faint hover:border-faint focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                        rows={2}
                        value={terminationReason}
                        onChange={(event) => setTerminationReason(event.target.value)}
                        maxLength={2000}
                        required
                      />
                    </Field>
                    <div className="flex items-center gap-2">
                      <Button
                        block
                        disabled={termination.isPending || !terminationReason.trim()}
                        onClick={() => void onRequestTermination()}
                      >
                        {termination.isPending ? "发起中…" : "发起终止"}
                      </Button>
                      <button
                        type="button"
                        onClick={() => setShowTermination(false)}
                        className="text-sm text-muted hover:underline"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                )}
                {terminable && pendingTermination && !canConfirmTermination && (
                  <p className="text-xs text-muted">已发起终止，等待财务确认。</p>
                )}
                {canConfirmTermination && (
                  <Button
                    variant="ghost"
                    block
                    disabled={confirmTermination.isPending}
                    onClick={() => void onConfirmTermination()}
                  >
                    {confirmTermination.isPending ? "确认中…" : "确认终止并释放预留"}
                  </Button>
                )}
                {request.status === "TERMINATED" && (
                  <p className="text-xs text-muted">
                    这张申请已终止（终态），预算预留已释放；如需采购请重新创建申请。
                  </p>
                )}
                {(request.status === "WITHDRAWN" || request.status === "DISCARDED") && (
                  <p className="text-xs text-muted">这张申请已经结束，不能再改动。</p>
                )}
                {copyable && (
                  <Button
                    variant="ghost"
                    block
                    disabled={copyAsDraft.isPending}
                    onClick={() => void onCopyAsDraft()}
                  >
                    {copyAsDraft.isPending ? "复制中…" : "复制为新草稿"}
                  </Button>
                )}
              </div>
            )}
          </Card>

          <PageToc
            items={[
              { id: "section-content", label: "申请内容" },
              { id: "section-items", label: `明细（${detail.data.items.length}）` },
              ...(request.status === "DRAFT"
                ? []
                : [{ id: "section-approval", label: "审批进度" }]),
              ...(request.status === "DRAFT"
                ? []
                : [{ id: "section-decision", label: "决策快照" }]),
              ...(request.status === "DRAFT" && showPreview
                ? [{ id: "section-preview", label: "提交前检查" }]
                : []),
              // 履约进度只在已经进链的单子上出现 —— 目录里挂一个点了没反应的条目
              // 比不给更糟（用户会以为页面坏了）
              ...(FULFILLMENT_STATUSES.includes(request.status)
                ? [{ id: "section-fulfillment", label: "履约进度" }]
                : []),
              { id: "section-tracking", label: "全链路" },
              { id: "section-attachments", label: "附件" },
              { id: "section-timeline", label: `时间线（${detail.data.timeline.length}）` },
              ...(showEvidence
                ? [{ id: "section-evidence", label: "内控证据" }]
                : []),
            ]}
          />
        </div>
      </div>
    </>
  );
}

function Detail({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div>
      <dt className="text-muted">{label}</dt>
      <dd className={mono ? "font-mono text-ink" : "text-ink"}>{value}</dd>
    </div>
  );
}
