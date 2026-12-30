/** 履约工作台（M10）：询价定标 → 下单收货 → 收票匹配 → 付款归档。
 *
 * ============================ 为什么是"一个工作台 + 队列 + 折叠面板" ============================
 * M10 的后端是 17 条路由、四个子阶段、五种角色。如果把每一步做成一个独立页面，
 * 会有三个问题：
 *
 *   1. **采购专员走完一笔单子要点四五次菜单**，而这是每天重复几十遍的活；
 *   2. 每个页面都要重新查一次那张申请（多几次往返，也多几处不一致的机会）；
 *   3. **谁该看到哪一步** 这件事会散在四五个路由守卫里，早晚有一处漏。
 *
 * 所以这里是一页：上面三个队列（**按角色出现**，没那个角色就不查那个接口），
 * 下面一块折叠面板做完整条链。每一步都显示**当前状态与"下一步该谁做"** ——
 * 这条链的难点从来不是"怎么点"，而是"现在轮到谁"。
 *
 * ============================ 三条不肯让步的约定 ============================
 * 1. **按钮能不能点，由"后端给的状态"决定，不由前端猜**：
 *    `AWARDED` 才显示下单、`INVOICED` 才显示创建付款单……
 *    前端多放一个能点的按钮，用户点下去只会拿到 409。
 * 2. **`version` 一律取自最近一次读到的对象**，不自己加减 ——
 *    这个项目里乐观锁是靠"版本没变"判胜负的。
 * 3. **幂等键在发起动作前生成一把，重试复用**（`lib/idempotency.ts`）。
 */

import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { ApiError } from "../api/client";
import type { QueueItem, Quotation } from "../api/fulfillment";
import {
  useAddInvoice,
  useAddQuotation,
  useAward,
  useCloseRequest,
  useCompare,
  useCorrectPaidInvoice,
  useCorrectQuotation,
  useCreatePayment,
  useFailPayment,
  useInvoices,
  useMatch,
  useOrder,
  usePay,
  usePaymentQueue,
  usePayments,
  usePlaceOrder,
  useReceiptQueue,
  useReceive,
  useRefundPayment,
  useSourcingQueue,
  useVoidInvoice,
} from "../api/hooks/useFulfillment";
import { useMe } from "../api/hooks/useAuth";
import { useSuppliers } from "../api/hooks/useCatalog";
import { useConfirm, useToast } from "../components/Feedback";
import { Pagination } from "../components/Pagination";
import {
  Badge,
  Button,
  Card,
  Cell,
  Dialog,
  EmptyState,
  ErrorNote,
  Field,
  HintNote,
  Input,
  Loading,
  PageHeader,
  RequestStatusBadge,
  Row,
  SkeletonTable,
  Select,
  Table,
} from "../components/ui";
import { shouldRotateIdempotencyKey, useIdempotencyKey } from "../lib/idempotency";
import { formatDateTime } from "../lib/datetime";
import { formatFen, fenToYuan, yuanToFen } from "../lib/money";
import { PAYMENT_STATUS_LABEL, QUOTATION_STATUS_LABEL } from "../api/fulfillment";

/** 三个队列分别要的角色。**与后端 `require_roles` 同源**（抄一份就会漂）。 */
const QUEUE_ROLES = {
  sourcing: ["PROCUREMENT"],
  receipt: ["RECEIVER", "PROCUREMENT"],
  payment: ["FINANCE"],
} as const;
const QUEUE_PAGE_SIZE = 20;

function hasAny(roles: string[], wanted: readonly string[]): boolean {
  return roles.some((role) => wanted.includes(role));
}

export default function Fulfillment() {
  const me = useMe();
  const [params, setParams] = useSearchParams();
  const roles = me.data?.roles ?? [];

  // URL 上带 ?request=<id> 就能直接打开某一张单子（详情页跳过来时用）
  const [picked, setPicked] = useState<QueueItem | null>(null);
  const [sourcingPage, setSourcingPage] = useState(1);
  const [receiptPage, setReceiptPage] = useState(1);
  const [paymentPage, setPaymentPage] = useState(1);
  const pickedId = picked?.id ?? params.get("request") ?? null;

  const canSourcing = hasAny(roles, QUEUE_ROLES.sourcing);
  const canReceipt = hasAny(roles, QUEUE_ROLES.receipt);
  const canPayment = hasAny(roles, QUEUE_ROLES.payment);
  const anyQueue = canSourcing || canReceipt || canPayment;

  const sourcing = useSourcingQueue(canSourcing, (sourcingPage - 1) * QUEUE_PAGE_SIZE);
  const receipt = useReceiptQueue(canReceipt, (receiptPage - 1) * QUEUE_PAGE_SIZE);
  const payment = usePaymentQueue(canPayment, (paymentPage - 1) * QUEUE_PAGE_SIZE);

  // 点「打开」后面板在三张队列下面 —— 不滚过去，用户会以为没点上。
  const panelRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (pickedId) panelRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [pickedId]);

  return (
    <>
      <PageHeader
        title="履约工作台"
        description="审批通过之后怎么买：询价定标 → 下单收货 → 收票匹配 → 付款归档。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "履约工作台" }]}
      />

      {!anyQueue && (
        <Card>
          <h2 className="text-lg font-semibold text-ink">这个账号没有履约环节的角色</h2>
          <p className="mt-2 text-sm text-body">
            履约链按角色分工：<span className="font-mono">PROCUREMENT</span> 负责询价与下单、
            <span className="font-mono"> RECEIVER</span> 负责收货、
            <span className="font-mono"> FINANCE</span> 负责收票与付款。
            没有这些角色时这里没有可做的事 —— 审批与查看申请不受影响。
          </p>
          <div className="mt-3">
            <HintNote>
              内控要求这三件事由不同的人做（采购不能自己收货），所以角色是分开的。
              明细进度仍然可以在「我的申请」里逐张看到。
            </HintNote>
          </div>
        </Card>
      )}

      {canSourcing && (
        <QueueCard
          title="待询价"
          description="已通过审批，等着比价定标。"
          query={sourcing}
          page={sourcingPage}
          onPageChange={setSourcingPage}
          pickedId={pickedId}
          onPick={(item) => setPicked(item)}
          emptyText="没有待询价的单子。审批通过的单子会自动出现在这里。"
        />
      )}
      {canReceipt && (
        <QueueCard
          title="待收货"
          description="已下单，等着验收收货。"
          query={receipt}
          page={receiptPage}
          onPageChange={setReceiptPage}
          pickedId={pickedId}
          onPick={(item) => setPicked(item)}
          emptyText="没有待收货的单子。"
        />
      )}
      {canPayment && (
        <QueueCard
          title="待付款"
          description="已收票，等着付款。能不能付由三单匹配决定。"
          query={payment}
          page={paymentPage}
          onPageChange={setPaymentPage}
          pickedId={pickedId}
          onPick={(item) => setPicked(item)}
          emptyText="没有待付款的单子。"
        />
      )}

      {pickedId && (
        <div ref={panelRef} className="scroll-mt-24">
          <RequestFulfillment
            key={pickedId}
            requestId={pickedId}
            roles={roles}
            onClose={() => {
              setPicked(null);
              // URL 上的 ?request= 也要清：pickedId 的兜底来源是它，
              // 只清 picked 的话「收起」会立刻被 URL 参数重新顶回来，面板收不掉。
              if (params.get("request")) {
                const next = new URLSearchParams(params);
                next.delete("request");
                setParams(next, { replace: true });
              }
            }}
          />
        </div>
      )}
    </>
  );
}

// ------------------------------------------------------------------ 队列

function QueueCard({
  title,
  description,
  query,
  page,
  onPageChange,
  pickedId,
  onPick,
  emptyText,
}: {
  title: string;
  description: string;
  query: {
    data?: { items: QueueItem[]; total: number; limit: number; offset: number };
    isPending: boolean;
    isError: boolean;
    error: unknown;
  };
  page: number;
  onPageChange: (next: number) => void;
  pickedId: string | null;
  onPick: (item: QueueItem) => void;
  emptyText: string;
}) {
  return (
    <Card title={title} description={description}>
      {query.isPending && <SkeletonTable rows={2} />}
      {query.isError && <ErrorNote error={query.error} />}
      {query.data && query.data.items.length === 0 && (
        <EmptyState>队列是空的 —— {emptyText}</EmptyState>
      )}
      {query.data && query.data.items.length > 0 && (
        <Table caption="我的履约任务" sticky dense head={["单号", "事由", "金额", "状态", ""]}>
          {query.data.items.map((item) => (
            <Row key={item.id} className={item.id === pickedId ? "bg-section/70" : ""}>
              <Cell>
                <span className="font-mono text-xs">{item.code}</span>
              </Cell>
              <Cell>{item.title}</Cell>
              <Cell>{formatFen(item.amount_total_fen)}</Cell>
              <Cell>
                <RequestStatusBadge status={item.status} />
              </Cell>
              <Cell>
                <Button size="sm" variant="ghost" onClick={() => onPick(item)}>
                  打开
                </Button>
              </Cell>
            </Row>
          ))}
        </Table>
      )}
      {query.data && (
        <>
          <p className="mt-2 text-xs text-faint">
            共 {query.data.total} 条，按你的可见范围过滤。
          </p>
          {query.data.total > QUEUE_PAGE_SIZE && (
            <Pagination
              page={page}
              pageSize={QUEUE_PAGE_SIZE}
              total={query.data.total}
              onChange={onPageChange}
            />
          )}
        </>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ 一张单子的全链

function RequestFulfillment({
  requestId,
  roles,
  onClose,
}: {
  requestId: string;
  roles: string[];
  onClose: () => void;
}) {
  const compare = useCompare(requestId);
  const order = useOrder(requestId);
  const invoices = useInvoices(requestId);
  // /match 只放行采购与财务：申请人不发起这个必 403 的请求
  //（每发一次就往 denied_attempts 写一条"越权"留痕；面板本来也只在
  // match.data 存在时渲染，申请人从来拿不到它）。
  const match = useMatch(requestId, hasAny(roles, ["FINANCE", "PROCUREMENT"]));
  const payments = usePayments(requestId);

  const status = compare.data?.request.status ?? order.data?.order.request_status ?? "";
  const version =
    order.data?.order.request_version ??
    compare.data?.request.version ??
    match.data?.request.version ??
    0;

  return (
    <>
      <Card
        title={`这笔单子的履约进度 · ${compare.data?.request.code ?? ""}`}
        description={compare.data?.request.title}
        action={
          <div className="flex items-center gap-2">
            <RequestStatusBadge status={status} />
            <Button size="sm" variant="ghost" onClick={onClose}>
              收起
            </Button>
          </div>
        }
      >
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Link className="text-primary hover:underline" to={`/requests/${requestId}`}>
            打开申请详情（含时间线）
          </Link>
          <span className="text-faint">|</span>
          <span className="text-muted">
            版本 {version} —— 每一步都用它做乐观锁
          </span>
        </div>
        <div className="mt-3">
          <ChainProgress status={status} />
        </div>
      </Card>

      {(status === "SOURCING" || (compare.data?.quotations.length ?? 0) > 0) && (
        <ComparePanel
          requestId={requestId}
          version={compare.data?.request.version ?? version}
          canAward={hasAny(roles, QUEUE_ROLES.sourcing) && status === "SOURCING"}
        />
      )}

      {(status === "AWARDED" || order.data) && (
        <OrderPanel
          requestId={requestId}
          version={order.data?.order.request_version ?? version}
          canPlace={hasAny(roles, QUEUE_ROLES.sourcing) && status === "AWARDED"}
          canReceive={hasAny(roles, QUEUE_ROLES.receipt) && status === "ORDERED"}
        />
      )}

      {order.data && (
        <InvoicePanel
          requestId={requestId}
          version={version}
          orderSupplierId={order.data.order.supplier_id}
          canWrite={hasAny(roles, ["FINANCE"])}
          status={status}
        />
      )}

      {order.data && match.data && (
        <MatchPanel
          requestId={requestId}
          version={version}
          canPay={hasAny(roles, ["FINANCE"])}
          status={status}
        />
      )}

      {match.data && (status === "INVOICED" || payments.data?.length) && (
        <PaymentPanel
          requestId={requestId}
          version={version}
          orderSupplierId={order.data?.order.supplier_id ?? ""}
          canWrite={hasAny(roles, ["FINANCE"])}
          status={status}
        />
      )}

      {invoices.isError && <ErrorNote error={invoices.error} />}
    </>
  );
}

/** 链路进度条：把"现在在哪一步"画出来。
 *
 * 这条链有九段，用户最容易迷路的正是"现在轮到谁"。所以每一步都标出
 * **已完成 / 当前 / 未开始**，而不是只显示一个状态字。
 */
function ChainProgress({ status }: { status: string }) {
  const steps = [
    { key: "APPROVED", label: "审批通过", at: ["SOURCING"] },
    { key: "AWARDED", label: "已定标", at: ["AWARDED"] },
    { key: "ORDERED", label: "已下单", at: ["ORDERED"] },
    { key: "RECEIVED", label: "已收货", at: ["RECEIVED"] },
    { key: "INVOICED", label: "已收票", at: ["INVOICED"] },
    { key: "PAID", label: "已付款", at: ["PAID"] },
    { key: "CLOSED", label: "已归档", at: ["CLOSED"] },
  ];
  const currentIndex = steps.findIndex((step) => step.at.includes(status));

  return (
    <ol className="flex flex-wrap items-center gap-x-1 gap-y-2 text-xs">
      {steps.map((step, index) => {
        const done = currentIndex >= 0 && index < currentIndex;
        const current = index === currentIndex;
        return (
          <li key={step.key} className="flex items-center gap-1">
            {index > 0 && <span className="text-faint">→</span>}
            <span
              className={
                "rounded-sm px-2 py-0.5 " +
                (current
                  ? "bg-primary text-primary-fg"
                  : done
                    ? "bg-success-bg text-success"
                    : "bg-section text-faint")
              }
            >
              {step.label}
            </span>
          </li>
        );
      })}
      {currentIndex < 0 && (
        <li className="text-muted">
          （当前状态 {status} 不在这条链上）
        </li>
      )}
    </ol>
  );
}

// ------------------------------------------------------------------ 比价与定标

export function ComparePanel({
  requestId,
  version,
  canAward,
}: {
  requestId: string;
  version: number;
  canAward: boolean;
}) {
  const compare = useCompare(requestId);
  const suppliers = useSuppliers();
  const add = useAddQuotation(requestId);
  const correct = useCorrectQuotation(requestId);
  const award = useAward(requestId);

  const [supplierId, setSupplierId] = useState("");
  const [amountYuan, setAmountYuan] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [awardTarget, setAwardTarget] = useState<Quotation | null>(null);
  const [awardReason, setAwardReason] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  // 更正报价（添加项 5）：按行弹窗，供应商不变，只改金额/有效期
  const [correctTarget, setCorrectTarget] = useState<Quotation | null>(null);
  const [correctAmountYuan, setCorrectAmountYuan] = useState("");
  const [correctValidUntil, setCorrectValidUntil] = useState("");

  // 定标的幂等键：**点下去之前生成一把**，重试复用；失败后轮换（见 useIdempotencyKey）
  const [awardKey, rotateAwardKey] = useIdempotencyKey();

  function submitQuotation() {
    setLocalError(null);
    let fen: number;
    try {
      fen = yuanToFen(amountYuan);
    } catch (error) {
      setLocalError((error as Error).message);
      return;
    }
    if (!supplierId) {
      setLocalError("先选一家供应商");
      return;
    }
    add.mutate(
      {
        supplier_id: supplierId,
        amount_fen: fen,
        // 「有效期至 12-31」含 12-31 全天：按本地时区的当天结束时刻发。
        // 旧写法 new Date("2026-12-31") 是 UTC 零点 = 北京时间 12-31 08:00，
        // 报价的最后一天大半已经"过期"。
        valid_until: validUntil
          ? new Date(`${validUntil}T23:59:59`).toISOString()
          : null,
      },
      {
        onSuccess: () => {
          setAmountYuan("");
          setValidUntil("");
        },
      },
    );
  }

  return (
    <Card
      title="比价与定标"
      description={`金额 ≥ ${formatFen(compare.data?.threshold_fen ?? 0)} 时需要至少 ${compare.data?.min_quotations ?? 3} 家有效报价。`}
    >
      {compare.isPending && <Loading label="读取比价表…" />}
      {compare.isError && <ErrorNote error={compare.error} />}

      {compare.data && (
        <>
          {compare.data.quotations.length === 0 ? (
            <EmptyState>还没有报价 —— 登记至少一家供应商的报价，然后才能定标。</EmptyState>
          ) : (
            <Table
              caption="供应商报价对比"
              dense
              head={["供应商", "报价单价", "状态", "有效期", "操作"]}
            >
              {compare.data.quotations.map((quotation) => (
                <Row key={quotation.id}>
                  <Cell>{quotation.supplier_name}</Cell>
                  <Cell>
                    {formatFen(quotation.amount_fen)}
                    {quotation.selection_reason && (
                      <span className="ml-2 text-xs text-muted">
                        理由：{quotation.selection_reason}
                      </span>
                    )}
                  </Cell>
                  <Cell>
                    <Badge
                      tone={
                        quotation.status === "SELECTED"
                          ? "success"
                          : quotation.status === "SUBMITTED"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {QUOTATION_STATUS_LABEL[quotation.status]}
                    </Badge>
                  </Cell>
                  <Cell>
                    {quotation.valid_until
                      ? new Date(quotation.valid_until).toLocaleDateString()
                      : "长期有效"}
                  </Cell>
                  <Cell>
                    {canAward && quotation.status === "SUBMITTED" && (
                      <span className="flex gap-1.5">
                        <Button
                          size="sm"
                          disabled={award.isPending}
                          onClick={() => {
                            setAwardReason("");
                            setAwardTarget(quotation);
                          }}
                        >
                          定标
                        </Button>
                        {/* 更正（添加项 5）：预填当前金额，供应商不变 */}
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={correct.isPending}
                          onClick={() => {
                            setCorrectAmountYuan(fenToYuan(quotation.amount_fen));
                            setCorrectValidUntil(
                              quotation.valid_until
                                ? quotation.valid_until.slice(0, 10)
                                : "",
                            );
                            setCorrectTarget(quotation);
                          }}
                        >
                          更正
                        </Button>
                      </span>
                    )}
                  </Cell>
                </Row>
              ))}
            </Table>
          )}

          {/* 理由必须绑定这一行的供应商：弹窗只承载“这一次定标”，不用全局输入。 */}
          {awardTarget && (
            <Dialog
              open
              onOpenChange={(next) => {
                if (!next && award.isPending) return;
                setAwardTarget(null);
                setAwardReason("");
              }}
              title={`定标给${awardTarget.supplier_name}？`}
              description={
                <>
                  <p>供应商：{awardTarget.supplier_name}</p>
                  <p className="font-mono text-xs">{awardTarget.supplier_id}</p>
                </>
              }
              footer={
                <>
                  <Button
                    variant="ghost"
                    disabled={award.isPending}
                    onClick={() => {
                      setAwardTarget(null);
                      setAwardReason("");
                    }}
                  >
                    取消
                  </Button>
                  <Button
                    loading={award.isPending}
                    disabled={award.isPending}
                    onClick={() =>
                      award.mutate(
                        {
                          supplier_id: awardTarget.supplier_id,
                          version,
                          selection_reason: awardReason.trim() || null,
                          idempotencyKey: awardKey,
                        },
                        // 确定性拒绝（409 同键异载荷 / 422 等）才换键 —— 下一次
                        // 点击是新的一次动作；超时/5xx/429 **不换**（D8）：
                        // 服务端可能已执行，重试必须同键重放。
                        {
                          onError: (error) => {
                            if (shouldRotateIdempotencyKey(error)) rotateAwardKey();
                          },
                          onSuccess: () => {
                            setAwardTarget(null);
                            setAwardReason("");
                          },
                        },
                      )
                    }
                  >
                    {award.isPending ? "提交中…" : "确认定标"}
                  </Button>
                </>
              }
            >
              <Field
                label="定标理由"
                hint="高于最低有效单价时必填；最低价可以留空"
              >
                <textarea
                  rows={3}
                  maxLength={2000}
                  value={awardReason}
                  onChange={(event) => setAwardReason(event.target.value)}
                  placeholder="例如：交付周期与质保更符合需求"
                  className="w-full rounded-lg border border-line-strong bg-white px-3 py-2 text-sm text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
              </Field>
              {award.isError && <ErrorNote error={award.error} />}
            </Dialog>
          )}

          {/* 更正报价（添加项 5）：旧行留档置 SUPERSEDED，挂新行顶替 ——
              对话框预填当前值，供应商不可改（换供应商 = 撤了重报，不是更正）。 */}
          {correctTarget && (
            <Dialog
              open
              onOpenChange={(next) => {
                if (!next && correct.isPending) return;
                setCorrectTarget(null);
              }}
              title={`更正${correctTarget.supplier_name}的报价？`}
              description={
                <p className="text-muted">
                  当前报价 {formatFen(correctTarget.amount_fen)}。旧报价会留档为
                  「已更正」，比价表只显示新报价。
                </p>
              }
              footer={
                <>
                  <Button
                    variant="ghost"
                    disabled={correct.isPending}
                    onClick={() => setCorrectTarget(null)}
                  >
                    取消
                  </Button>
                  <Button
                    loading={correct.isPending}
                    disabled={correct.isPending}
                    onClick={() => {
                      let fen: number;
                      try {
                        fen = yuanToFen(correctAmountYuan);
                      } catch (error) {
                        setLocalError((error as Error).message);
                        return;
                      }
                      correct.mutate(
                        {
                          quotationId: correctTarget.id,
                          amount_fen: fen,
                          valid_until: correctValidUntil
                            ? new Date(`${correctValidUntil}T23:59:59`).toISOString()
                            : null,
                        },
                        {
                          onSuccess: () => {
                            setCorrectTarget(null);
                            setLocalError(null);
                          },
                        },
                      );
                    }}
                  >
                    {correct.isPending ? "提交中…" : "确认更正"}
                  </Button>
                </>
              }
            >
              <Field label="报价单价（元，更正后）" hint="整数分入库，这里填元">
                <Input
                  data-testid="quotation-correct-amount"
                  value={correctAmountYuan}
                  onChange={(event) => setCorrectAmountYuan(event.target.value)}
                  placeholder="例如 1200.00"
                />
              </Field>
              <Field label="报价有效期" hint="留空 = 长期有效">
                <Input
                  type="date"
                  value={correctValidUntil}
                  onChange={(event) => setCorrectValidUntil(event.target.value)}
                />
              </Field>
              {localError && <ErrorNote error={localError} />}
              {correct.isError && <ErrorNote error={correct.error} />}
            </Dialog>
          )}

          {/* `problems` 是**当前还差什么**，不是错误 —— 所以用提示条而不是红框 */}
          {compare.data.problems.length > 0 && (
            <div className="mt-3">
              <HintNote>
                还不能定标：{compare.data.problems.join("；")}
              </HintNote>
            </div>
          )}

          {add.isError && (
            <div className="mt-3">
              <ErrorNote error={add.error} />
            </div>
          )}
          {award.isError && (
            <div className="mt-3">
              <ErrorNote error={award.error} />
            </div>
          )}

          {canAward && (
            <div className="mt-4 grid gap-3 border-t border-line pt-4 sm:grid-cols-4">
              <Field label="供应商">
                <Select
                  data-testid="quotation-supplier"
                  value={supplierId}
                  onChange={(event) => setSupplierId(event.target.value)}
                >
                  <option value="">请选择</option>
                  {(suppliers.data ?? []).map((supplier) => (
                    <option key={supplier.id} value={supplier.id}>
                      {supplier.name}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="报价单价（元）" hint="整数分入库，这里填元">
                <Input
                  data-testid="quotation-amount"
                  value={amountYuan}
                  onChange={(event) => setAmountYuan(event.target.value)}
                  placeholder="例如 1200.00"
                />
              </Field>
              <Field label="报价有效期" hint="留空 = 长期有效">
                <Input
                  data-testid="quotation-valid-until"
                  type="date"
                  value={validUntil}
                  onChange={(event) => setValidUntil(event.target.value)}
                />
              </Field>
              <div className="flex items-end">
                <Button
                  onClick={submitQuotation}
                  disabled={add.isPending}
                  className="w-full"
                >
                  {add.isPending ? "登记中…" : "登记报价"}
                </Button>
              </div>
              {localError && (
                <p className="text-sm text-danger sm:col-span-3">{localError}</p>
              )}
            </div>
          )}
        </>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ 订单与收货

function OrderPanel({
  requestId,
  version,
  canPlace,
  canReceive,
}: {
  requestId: string;
  version: number;
  canPlace: boolean;
  canReceive: boolean;
}) {
  const order = useOrder(requestId);
  const place = usePlaceOrder(requestId);
  const receive = useReceive(requestId);
  const [placeKey, rotatePlaceKey] = useIdempotencyKey();
  const [promisedOn, setPromisedOn] = useState("");
  const [receiveKey, rotateReceiveKey] = useIdempotencyKey();
  const [accepted, setAccepted] = useState<Record<string, number>>({});
  const [note, setNote] = useState("");

  const lines = order.data?.lines ?? [];
  const receipt = order.data?.receipt ?? null;

  return (
    <Card
      title="采购订单"
      description="订单明细是申请明细的**快照**，单价取定标成交单价 —— 所以订单金额通常小于申请金额。"
    >
      {order.isPending && <Loading label="读取订单…" />}
      {order.isError && <ErrorNote error={order.error} />}

      {order.data === null && (
        <>
          <EmptyState>还没下单 —— 定标之后才能生成订单（金额由后端按明细重算，不接受客户端传值）。</EmptyState>
          {canPlace && (
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <Field label="供应商承诺交期">
                <Input
                  type="date"
                  value={promisedOn}
                  onChange={(event) => setPromisedOn(event.target.value)}
                />
              </Field>
              <Button
                disabled={place.isPending}
                onClick={() =>
                  place.mutate(
                    { version, promisedOn: promisedOn || null, idempotencyKey: placeKey },
                    // 确定性拒绝才换键；超时/5xx/429 保持同键重放（D8）
                    {
                      onError: (error) => {
                        if (shouldRotateIdempotencyKey(error)) rotatePlaceKey();
                      },
                    },
                  )
                }
              >
                {place.isPending ? "生成中…" : "由定标结果生成订单"}
              </Button>
            </div>
          )}
        </>
      )}

      {order.data && (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
            <span className="font-mono text-xs">{order.data.order.order_no}</span>
            <Badge tone="success">{formatFen(order.data.order.amount_fen)}</Badge>
            <span className="text-muted">
              订单金额 = Σ(成交单价 × 数量)，与申请金额不同是正常的
            </span>
            <span className="text-muted">
              承诺交期：{order.data.order.promised_on ?? "—"}
            </span>
          </div>

          <Table caption="订单明细" dense head={["#", "名称", "数量", "单位", "单价", "金额"]}>
            {lines.map((line) => (
              <Row key={line.id}>
                <Cell>{line.line_no}</Cell>
                <Cell>
                  {line.name}
                  {line.spec && <span className="ml-1 text-xs text-faint">{line.spec}</span>}
                </Cell>
                <Cell>{line.quantity}</Cell>
                <Cell>{line.unit ?? "—"}</Cell>
                <Cell>{formatFen(line.unit_price_fen)}</Cell>
                <Cell>{formatFen(line.amount_fen)}</Cell>
              </Row>
            ))}
          </Table>

          {receipt ? (
            <div className="mt-3">
              <HintNote>
                已收货（{formatDateTime(receipt.received_at)}）
                {receipt.note ? ` · 备注：${receipt.note}` : ""}
                {" · "}
                {receipt.fully_received ? "整单收齐" : "未收齐"}
              </HintNote>
            </div>
          ) : (
            canReceive && (
              <div className="mt-4 border-t border-line pt-4">
                <p className="mb-3 text-sm text-body">
                  <strong className="text-ink">整单收货</strong>：逐行填实收数量，
                  <strong>每一行都要收齐</strong>才能登记（第一版不支持部分收货 ——
                  收一半会被拒绝并列出差哪几行）。
                </p>
                <Table caption="收货明细" dense head={["名称", "订单数量", "实收数量"]}>
                  {lines.map((line) => (
                    <Row key={line.id}>
                      <Cell>{line.name}</Cell>
                      <Cell>{line.quantity}</Cell>
                      <Cell>
                        <Input
                          type="number"
                          min={0}
                          max={line.quantity}
                          className="w-24"
                          value={accepted[line.id] ?? line.quantity}
                          onChange={(event) =>
                            setAccepted((prev) => ({
                              ...prev,
                              [line.id]: Number(event.target.value),
                            }))
                          }
                        />
                      </Cell>
                    </Row>
                  ))}
                </Table>
                <div className="mt-3 grid gap-3 sm:grid-cols-3">
                  <Field label="备注" className="sm:col-span-2">
                    <Input
                      value={note}
                      onChange={(event) => setNote(event.target.value)}
                      placeholder="选填，例如「外箱轻微破损，内部完好」"
                    />
                  </Field>
                  <div className="flex items-end">
                    <Button
                      className="w-full"
                      disabled={receive.isPending}
                      onClick={() =>
                        receive.mutate(
                          {
                            accepted: Object.fromEntries(
                              lines.map((line) => [
                                line.id,
                                accepted[line.id] ?? line.quantity,
                              ]),
                            ),
                            note: note || null,
                            version,
                            idempotencyKey: receiveKey,
                          },
                          // 失败（例如"没齐，差订书机 1 件"= 422 确定拒绝）之后换键：
                          // 用户改完数量再提交是新的一次动作，不该复用旧键。
                          // 超时/5xx/429 不换 —— 服务端可能已登记收货（D8）
                          {
                            onError: (error) => {
                              if (shouldRotateIdempotencyKey(error)) rotateReceiveKey();
                            },
                          },
                        )
                      }
                    >
                      {receive.isPending ? "登记中…" : "登记收货"}
                    </Button>
                  </div>
                </div>
              </div>
            )
          )}

          {place.isError && (
            <div className="mt-3">
              <ErrorNote error={place.error} />
            </div>
          )}
          {receive.isError && (
            <div className="mt-3">
              <ErrorNote error={receive.error} />
            </div>
          )}
        </>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ 发票

function InvoicePanel({
  requestId,
  version,
  orderSupplierId,
  canWrite,
  status,
}: {
  requestId: string;
  version: number;
  orderSupplierId: string;
  canWrite: boolean;
  status: string;
}) {
  const invoices = useInvoices(requestId);
  const add = useAddInvoice(requestId);
  const voidInvoice = useVoidInvoice(requestId);
  const [invoiceNo, setInvoiceNo] = useState("");
  const [amountYuan, setAmountYuan] = useState("");
  const [taxYuan, setTaxYuan] = useState("");
  const [issuedOn, setIssuedOn] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const [addKey, rotateAddKey] = useIdempotencyKey();
  const toast = useToast();
  // 作废是"要做一次解释"的动作：原因写在页面里，比塞进 prompt 更好回看
  const [voidTarget, setVoidTarget] = useState<{ id: string; invoice_no: string } | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [voidError, setVoidError] = useState<string | null>(null);

  function submit() {
    setLocalError(null);
    let amount: number;
    let tax: number;
    try {
      amount = yuanToFen(amountYuan);
      tax = taxYuan === "" ? 0 : yuanToFen(taxYuan);
    } catch (error) {
      setLocalError((error as Error).message);
      return;
    }
    if (!invoiceNo.trim()) {
      setLocalError("发票号不能为空");
      return;
    }
    add.mutate(
      {
        supplier_id: orderSupplierId,
        invoice_no: invoiceNo.trim(),
        amount_fen: amount,
        tax_amount_fen: tax,
        issued_on: issuedOn === "" ? null : issuedOn,
        version,
        idempotencyKey: addKey,
      },
      {
        onSuccess: () => {
          setInvoiceNo("");
          setAmountYuan("");
          setTaxYuan("");
          setIssuedOn("");
          // 下一次登记是一张**新票**，所以要换一把新键 ——
          // 复用同一把会被服务端判成「同键不同载荷」（409 改了主意）。
          rotateAddKey();
        },
        onError: (error) => {
          // 4xx 确定拒绝换键（改了票面再点，同一把键必撞 409）；
          // 超时/5xx/429 不换，同键重放（D8）。顺便把失败亮出来。
          if (shouldRotateIdempotencyKey(error)) rotateAddKey();
          setLocalError((error as Error).message);
        },
      },
    );
  }

  const canWriteNow = canWrite && ["RECEIVED", "INVOICED"].includes(status);

  return (
    <Card
      title="发票"
      description="可以登记多张（分批开票），三单匹配用的是「有效发票之和」；作废的票不参与求和。"
    >
      {invoices.isPending && <Loading label="读取发票…" />}
      {invoices.isError && <ErrorNote error={invoices.error} />}

      {invoices.data && invoices.data.length === 0 && (
        <EmptyState>还没登记发票 —— 收货之后才能登记发票。</EmptyState>
      )}

      {invoices.data && invoices.data.length > 0 && (
        <Table caption="发票列表" sticky dense head={["发票号", "金额", "税额", "开票日期", "状态", "操作"]}>
          {invoices.data.map((invoice) => (
            <Row key={invoice.id}>
              <Cell>
                <span className="font-mono text-xs">{invoice.invoice_no}</span>
              </Cell>
              <Cell>{formatFen(invoice.amount_fen)}</Cell>
              <Cell>{formatFen(invoice.tax_amount_fen)}</Cell>
              <Cell>{invoice.issued_on ?? "—"}</Cell>
              <Cell>
                {/* 作废票必须**显式标出来**：它在列表里，但不参与求和 ——
                    不标的话用户会以为那张票还能拿去付款。 */}
                <Badge tone={invoice.status === "ACTIVE" ? "success" : "neutral"}>
                  {invoice.status === "ACTIVE" ? "有效" : "已作废"}
                </Badge>
              </Cell>
              <Cell>
                {canWriteNow && invoice.status === "ACTIVE" && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={voidInvoice.isPending}
                    onClick={() => {
                      setVoidError(null);
                      setVoidReason("重复开票");
                      setVoidTarget({ id: invoice.id, invoice_no: invoice.invoice_no });
                    }}
                  >
                    作废
                  </Button>
                )}
              </Cell>
            </Row>
          ))}
        </Table>
      )}

      {voidTarget && (
        <div className="mt-3 rounded-md border border-line bg-section/60 p-3">
          <p className="text-sm">
            作废发票 <span className="font-mono text-xs">{voidTarget.invoice_no}</span>
          </p>
          <div className="mt-2 flex flex-wrap items-end gap-3">
            <Field label="作废原因" className="min-w-56 flex-1" hint="会写进时间线，之后谁看都能对上。">
              <Input
                value={voidReason}
                onChange={(event) => setVoidReason(event.target.value)}
                maxLength={500}
                placeholder="例如：重复开票"
              />
            </Field>
          </div>
          {voidError && (
            <p role="alert" className="mt-2 text-sm text-danger">
              {voidError}
            </p>
          )}
          <div className="mt-3 flex items-center gap-3">
            <Button
              disabled={voidInvoice.isPending}
              onClick={() => {
                if (!voidReason.trim()) {
                  setVoidError("作废原因不能为空");
                  return;
                }
                voidInvoice.mutate(
                  { invoiceId: voidTarget.id, reason: voidReason.trim() },
                  {
                    onSuccess: () => {
                      setVoidTarget(null);
                      toast.success("发票已作废，不再参与匹配");
                    },
                    onError: (error) => {
                      setVoidError((error as Error).message);
                      toast.error((error as Error).message);
                    },
                  },
                );
              }}
            >
              {voidInvoice.isPending ? "作废中…" : "确认作废"}
            </Button>
            <button
              type="button"
              className="text-sm text-muted hover:underline"
              onClick={() => setVoidTarget(null)}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {voidInvoice.isError && (
        <div className="mt-3">
          <ErrorNote error={voidInvoice.error} />
        </div>
      )}
      {add.isError && (
        <div className="mt-3">
          <ErrorNote error={add.error} />
        </div>
      )}

      {canWriteNow ? (
        <div className="mt-4 grid gap-3 border-t border-line pt-4 sm:grid-cols-4">
          <Field label="发票号">
            <Input
              data-testid="invoice-no"
              value={invoiceNo}
              onChange={(event) => setInvoiceNo(event.target.value)}
              placeholder="例如 04412"
            />
          </Field>
          <Field label="金额（元）" hint="含税总额，匹配比的就是它">
            <Input
              data-testid="invoice-amount"
              value={amountYuan}
              onChange={(event) => setAmountYuan(event.target.value)}
            />
          </Field>
          <Field label="税额（元）" hint="只记录，不参与匹配">
            <Input
              data-testid="invoice-tax"
              value={taxYuan}
              onChange={(event) => setTaxYuan(event.target.value)}
            />
          </Field>
          <Field label="开票日期（可选）">
            <Input
              type="date"
              value={issuedOn}
              onChange={(event) => setIssuedOn(event.target.value)}
            />
          </Field>
          <div className="flex items-end">
            <Button className="w-full" disabled={add.isPending} onClick={submit}>
              {add.isPending ? "登记中…" : "登记发票"}
            </Button>
          </div>
          {localError && (
            <p className="text-sm text-danger sm:col-span-4">{localError}</p>
          )}
        </div>
      ) : (
        canWrite && (
          <div className="mt-3">
            <HintNote>
              当前状态 {status} 不能登记发票 —— 需要先收货（没收货就收票等于跳过验收）。
            </HintNote>
          </div>
        )
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ 三单匹配

export function MatchPanel({
  requestId,
  version,
  canPay,
  status,
}: {
  requestId: string;
  version: number;
  canPay: boolean;
  status: string;
}) {
  const match = useMatch(requestId);

  return (
    <Card
      title="三单匹配"
      description="订单 / 收货 / 发票三列对比。这里**只读**，真正的拦截点在「执行付款」那一刻。"
    >
      {match.isPending && <Loading label="跑匹配…" />}
      {match.isError && <ErrorNote error={match.error} />}

      {match.data && (
        <>
          <Table caption="三单匹配结果" dense head={["匹配项", "采购订单", "收货单", "发票", "结论"]}>
            <Row>
              <Cell>数量</Cell>
              <Cell>{match.data.order ? match.data.order.ordered_qty : "—"}</Cell>
              <Cell>{match.data.receipt.receipt_exists ? match.data.receipt.accepted_qty : "—"}</Cell>
              <Cell>—</Cell>
              <Cell>
                <IssueCell
                  issues={match.data.issues}
                  code="OVER_RECEIPT"
                  okText="实收 ≤ 订单"
                />
              </Cell>
            </Row>
            <Row>
              <Cell>金额</Cell>
              <Cell>{match.data.order ? formatFen(match.data.order.amount_fen) : "—"}</Cell>
              <Cell>—</Cell>
              <Cell>{formatFen(match.data.invoice_total_fen)}</Cell>
              <Cell>
                <IssueCell
                  issues={match.data.issues}
                  code="AMOUNT_MISMATCH"
                  okText="在容差内"
                />
              </Cell>
            </Row>
            <Row>
              <Cell>供应商</Cell>
              <Cell>
                <span className="font-mono text-xs">
                  {match.data.order ? match.data.order.supplier_id.slice(0, 8) : "—"}
                </span>
              </Cell>
              <Cell>—</Cell>
              <Cell>
                <span className="font-mono text-xs">
                  {match.data.all_suppliers_match ? "全部一致" : "有不一致"}
                </span>
              </Cell>
              <Cell>
                <IssueCell
                  issues={match.data.issues}
                  code="SUPPLIER_MISMATCH"
                  okText="一致"
                />
              </Cell>
            </Row>
            <Row>
              <Cell>张数</Cell>
              <Cell>{match.data.order ? `${match.data.order.line_count} 行` : "—"}</Cell>
              <Cell>—</Cell>
              <Cell>{match.data.invoice_count} 张有效</Cell>
              <Cell>
                {match.data.invoice_count === 0 && (
                  <Badge tone="danger">{ISSUE_FALLBACK.NO_INVOICE}</Badge>
                )}
              </Cell>
            </Row>
          </Table>

          {match.data.passed && status === "INVOICED" ? (
            <div className="mt-3">
              <HintNote>
                ✅ 三单匹配通过 —— 可以执行付款（付款那一刻会**再算一次**，
                因为发票可能在那之后被改）。
              </HintNote>
            </div>
          ) : (
            <div className="mt-3 space-y-2">
              {match.data.issues.map((issue) => (
                <div
                  key={issue.code + String(issue.expected) + String(issue.actual)}
                  className="rounded-md border border-danger/40 bg-danger-bg px-3 py-2 text-sm text-danger"
                >
                  <span className="font-mono text-xs">{issue.code}</span> {issue.message}
                  {typeof issue.expected === "number" && typeof issue.actual === "number" && (
                    <span className="ml-1">
                      （应为 {formatFen(issue.expected)}，实际 {formatFen(issue.actual)}）
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}

          <p className="mt-3 text-xs text-faint">
            申请金额 {formatFen(match.data.request.request_amount_fen)} —— **它不是匹配基准**。
            比的是订单金额，两者不同是正常的（询价压价，差额由预算显式释放）。
          </p>

          {!canPay && (
            <div className="mt-3">
              <HintNote>
                执行付款需要 <span className="font-mono">FINANCE</span> 角色。
                这一步会真的动预算（写 `SPEND` 与 `RELEASE` 两笔流水）。
              </HintNote>
            </div>
          )}
          <input type="hidden" value={version} readOnly />
        </>
      )}
    </Card>
  );
}

/** 「没有订单 / 没有发票」这两个码没有对应的一列，单独给文案。 */
const ISSUE_FALLBACK = {
  NO_INVOICE: "没有有效发票",
  NO_ORDER: "还没有订单",
} as const;

function IssueCell({
  issues,
  code,
  okText,
}: {
  issues: { code: string }[];
  code: string;
  okText: string;
}) {
  const hit = issues.some((issue) => issue.code === code);
  return hit ? <Badge tone="danger">不通过</Badge> : <Badge tone="success">{okText}</Badge>;
}

// ------------------------------------------------------------------ 付款与归档

function PaymentPanel({
  requestId,
  version,
  orderSupplierId,
  canWrite,
  status,
}: {
  requestId: string;
  version: number;
  orderSupplierId: string;
  canWrite: boolean;
  status: string;
}) {
  const payments = usePayments(requestId);
  const create = useCreatePayment(requestId);
  const pay = usePay(requestId);
  const fail = useFailPayment(requestId);
  const refund = useRefundPayment(requestId);
  const correct = useCorrectPaidInvoice(requestId);
  const close = useCloseRequest(requestId);
  const [createKey, rotateCreateKey] = useIdempotencyKey();
  const [payKey, rotatePayKey] = useIdempotencyKey();
  const [refundKey, rotateRefundKey] = useIdempotencyKey();
  const [correctKey, rotateCorrectKey] = useIdempotencyKey();
  const toast = useToast();
  const confirm = useConfirm();

  /** 退款 / 标记失败这两个低频但"说错一句话就出事"的动作改用内联表单：
   *  `window.prompt` 看不到可退上限、没法校验、也没法回看自己填了什么。 */
  const [mode, setMode] = useState<null | "refund" | "fail" | "correction">(null);
  const [refundYuan, setRefundYuan] = useState("");
  const [refundReason, setRefundReason] = useState("");
  const [failReason, setFailReason] = useState("银行退回");
  const [correctInvoiceNo, setCorrectInvoiceNo] = useState("");
  const [correctAmountYuan, setCorrectAmountYuan] = useState("");
  const [correctTaxYuan, setCorrectTaxYuan] = useState("");
  const [correctIssuedOn, setCorrectIssuedOn] = useState("");
  const [formError, setFormError] = useState<string | null>(null);

  const active = payments.data?.find((payment) => payment.status !== "FAILED") ?? null;
  const lastPaid = payments.data?.find((payment) => payment.status === "PAID") ?? null;
  // 退款 / 纠错对象是"付过款且还没被退满"的那一张：部分退仍是 PAID，退满变 REFUNDED。
  // 纠错之后列表是 [REFUNDED(旧), PAID(新)]（后端按 attempt_no 升序返回）——
  // 必须先找 PAID 再兜底 REFUNDED；反过来的话会选中旧单，可退算成 0，
  // 新付款单的退款按钮就消失了（实测踩到）。
  const paidOne =
    payments.data?.find((payment) => payment.status === "PAID") ??
    payments.data?.find((payment) => payment.status === "REFUNDED") ??
    null;
  const refundable = paidOne ? paidOne.amount_fen - paidOne.refunded_fen : 0;
  // 纠错只允许从"未冲正过的 PAID"开始（后端同样校验）；退过的单子只能走普通退款。
  const correctable = paidOne !== null && paidOne.status === "PAID" && paidOne.refunded_fen === 0;

  return (
    <Card
      title="付款与归档"
      description="付款与退款会真正动钱：金额、发票与预算都在服务端复核，界面只是发起动作。"
    >
      {payments.isPending && <Loading label="读取付款单…" />}
      {payments.isError && <ErrorNote error={payments.error} />}

      {payments.data && (
        <>
          {payments.data.length === 0 ? (
            <EmptyState>还没创建付款单 —— 创建付款单只校验「已收票 + 有有效发票」；三单匹配在付款那一刻才跑。</EmptyState>
          ) : (
            <Table caption="付款与退款记录" dense head={["第几次", "金额", "已退", "状态", "创建时间", "付款时间", "失败原因"]}>
              {payments.data.map((payment) => (
                <Row key={payment.id}>
                  <Cell>第 {payment.attempt_no} 次</Cell>
                  <Cell>{formatFen(payment.amount_fen)}</Cell>
                  <Cell>
                    {payment.refunded_fen > 0
                      ? `${formatFen(payment.refunded_fen)}（可退 ${formatFen(
                          payment.amount_fen - payment.refunded_fen,
                        )}）`
                      : "—"}
                  </Cell>
                  <Cell>
                    <Badge
                      tone={
                        payment.status === "PAID"
                          ? "success"
                          : payment.status === "FAILED"
                            ? "danger"
                            : payment.status === "REFUNDED"
                              ? "neutral"
                              : "warning"
                      }
                    >
                      {PAYMENT_STATUS_LABEL[payment.status]}
                    </Badge>
                  </Cell>
                  <Cell>{formatDateTime(payment.created_at)}</Cell>
                  <Cell>
                    {payment.paid_at ? formatDateTime(payment.paid_at) : "—"}
                  </Cell>
                  <Cell>{payment.failure_reason ?? "—"}</Cell>
                </Row>
              ))}
            </Table>
          )}

          <div className="mt-4 flex flex-wrap gap-2 border-t border-line pt-4">
            {canWrite && status === "INVOICED" && !active && (
              <Button
                disabled={create.isPending}
                onClick={() =>
                  create.mutate(createKey, {
                    // 成功后换一把新键：下一张付款单是新动作。
                    // 超时/5xx/429 失败**不换** —— 重试必须复用同一把，才叫幂等；
                    // 确定性拒绝（4xx）换掉，别让用户带旧键撞同一堵墙（D8）。
                    onSuccess: () => {
                      rotateCreateKey();
                      toast.success("付款单已创建，可以执行付款");
                    },
                    onError: (error) => {
                      if (shouldRotateIdempotencyKey(error)) rotateCreateKey();
                      toast.error((error as Error).message);
                    },
                  })
                }
              >
                {create.isPending ? "创建中…" : "创建付款单"}
              </Button>
            )}

            {canWrite && status === "INVOICED" && active && active.status === "PENDING" && (
              <>
                <Button
                  disabled={pay.isPending}
                  onClick={async () => {
                    const ok = await confirm({
                      title: `执行付款 ${formatFen(active.amount_fen)}？`,
                      description: (
                        <>
                          <p>付款会占用预算：先确认三单匹配通过，再点这里。</p>
                          <p className="text-muted">
                            金额与收款方以发票为准；服务端付款那一刻还会再复核一次。
                          </p>
                        </>
                      ),
                      confirmLabel: "确认付款",
                    });
                    if (!ok) return;
                    pay.mutate(
                      { paymentId: active.id, version, idempotencyKey: payKey },
                      {
                        // 成功后换一把：下一笔付款是新动作。超时/5xx/429 保持同一把，
                        // 超时重试才会被服务端认成"同一件事"；确定性拒绝（4xx）换掉（D8）。
                        onSuccess: () => {
                          rotatePayKey();
                          toast.success("付款完成，预留差额已释放");
                        },
                        onError: (error) => {
                          if (shouldRotateIdempotencyKey(error)) rotatePayKey();
                          toast.error(
                            error instanceof ApiError &&
                              error.code === "PAYMENT_AMOUNT_STALE"
                              ? "付款单金额已过期：请先标记本次付款失败，再按当前有效发票重新创建付款单。"
                              : (error as Error).message,
                          );
                        },
                      },
                    );
                  }}
                >
                  {pay.isPending ? "付款中…" : `执行付款（${formatFen(active.amount_fen)}）`}
                </Button>
                <Button
                  variant="ghost"
                  disabled={fail.isPending}
                  onClick={() => {
                    setFormError(null);
                    setFailReason("银行退回");
                    setMode("fail");
                  }}
                >
                  标记付款失败
                </Button>
              </>
            )}

            {canWrite && status === "PAID" && paidOne && refundable > 0 && (
              <Button
                variant="ghost"
                disabled={refund.isPending}
                onClick={() => {
                  setFormError(null);
                  setRefundYuan(fenToYuan(refundable));
                  setRefundReason("");
                  setMode("refund");
                }}
              >
                退款（可退 {formatFen(refundable)}）
              </Button>
            )}

            {canWrite && status === "PAID" && correctable && (
              <Button
                variant="ghost"
                disabled={correct.isPending}
                onClick={() => {
                  setFormError(null);
                  setCorrectInvoiceNo("");
                  setCorrectAmountYuan("");
                  setCorrectTaxYuan("");
                  setCorrectIssuedOn("");
                  setMode("correction");
                }}
              >
                错票纠错（全额退款后换票重付）
              </Button>
            )}

            {canWrite && status === "PAID" && (
              <Button
                variant="ghost"
                disabled={close.isPending}
                onClick={async () => {
                  const ok = await confirm({
                    title: "归档这笔申请？",
                    description: (
                      <>
                        <p>归档后这笔单子进入终态，不能再付款、退款或改动。</p>
                        <p className="text-muted">预算与流水都已经落账，归档只是收尾。</p>
                      </>
                    ),
                    confirmLabel: "归档",
                  });
                  if (!ok) return;
                  close.mutate(
                    { version },
                    {
                      onSuccess: () => toast.success("已归档"),
                      onError: (error) => toast.error((error as Error).message),
                    },
                  );
                }}
              >
                {close.isPending ? "归档中…" : "归档（终态）"}
              </Button>
            )}

            {!canWrite && (
              <span className="text-xs text-muted">付款与归档由财务角色操作。</span>
            )}
          </div>

          {/* 退款：金额与原因写在页面里，可退上限就在旁边；确认对话框再复述一遍数字 */}
          {mode === "refund" && paidOne && (
            <div className="mt-3 rounded-md border border-line bg-section/60 p-3">
              <div className="flex flex-wrap items-end gap-3">
                <Field label="退款金额（元）" className="w-40">
                  <Input
                    className="text-right"
                    inputMode="decimal"
                    value={refundYuan}
                    onChange={(event) => setRefundYuan(event.target.value)}
                  />
                </Field>
                <Field label="退款原因" className="min-w-56 flex-1" hint="可留空；会写进流水。">
                  <Input
                    value={refundReason}
                    onChange={(event) => setRefundReason(event.target.value)}
                    maxLength={500}
                    placeholder="例如：数量少发 2 件"
                  />
                </Field>
              </div>
              <p className="mt-2 text-xs text-muted">
                可退上限 {formatFen(refundable)}；退款会冲正已花预算，不能撤销。
              </p>
              {formError && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  {formError}
                </p>
              )}
              <div className="mt-3 flex items-center gap-3">
                <Button
                  disabled={refund.isPending}
                  onClick={async () => {
                    setFormError(null);
                    let amount: number;
                    try {
                      amount = yuanToFen(refundYuan);
                    } catch {
                      setFormError("金额格式不对：最多两位小数");
                      return;
                    }
                    if (amount <= 0) {
                      setFormError("退款金额必须大于 0");
                      return;
                    }
                    if (amount > refundable) {
                      setFormError(`最多可退 ${fenToYuan(refundable)} 元`);
                      return;
                    }
                    const ok = await confirm({
                      title: `确认退款 ${formatFen(amount)}？`,
                      description: (
                        <>
                          <p>这笔钱会从已花预算里冲正，流水会记一条退款。</p>
                          <p className="text-muted">
                            退回之后还可退 {formatFen(refundable - amount)}。
                          </p>
                        </>
                      ),
                      confirmLabel: "确认退款",
                      danger: true,
                    });
                    if (!ok) return;
                    refund.mutate(
                      {
                        paymentId: paidOne.id,
                        amount_fen: amount,
                        reason: refundReason.trim() || null,
                        idempotencyKey: refundKey,
                      },
                      {
                        onSuccess: (result) => {
                          rotateRefundKey();
                          setMode(null);
                          toast.success(`已退款 ${formatFen(result.amount_fen)}`);
                        },
                        onError: (error) => {
                          // 4xx 确定拒绝换键（比如改成别的金额再点，同一把键必撞
                          // 「同键异载荷」409）；超时/5xx/429 不换，同键重放（D8）
                          if (shouldRotateIdempotencyKey(error)) rotateRefundKey();
                          setFormError((error as Error).message);
                          toast.error((error as Error).message);
                        },
                      },
                    );
                  }}
                >
                  {refund.isPending ? "退款中…" : "确认退款"}
                </Button>
                <button
                  type="button"
                  className="text-sm text-muted hover:underline"
                  onClick={() => setMode(null)}
                >
                  取消
                </button>
              </div>
            </div>
          )}

          {/* 标记失败：原因要能写清楚，不能塞进一个 prompt 里 */}
          {mode === "fail" && active && (
            <div className="mt-3 rounded-md border border-line bg-section/60 p-3">
              <Field label="失败原因" hint="会显示在付款记录里，也会写进审计。">
                <Input
                  value={failReason}
                  onChange={(event) => setFailReason(event.target.value)}
                  maxLength={500}
                />
              </Field>
              {formError && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  {formError}
                </p>
              )}
              <div className="mt-3 flex items-center gap-3">
                <Button
                  disabled={fail.isPending}
                  onClick={() => {
                    if (!failReason.trim()) {
                      setFormError("失败原因不能为空");
                      return;
                    }
                    fail.mutate(
                      { paymentId: active.id, reason: failReason.trim() },
                      {
                        onSuccess: () => {
                          setMode(null);
                          toast.success("已标记为付款失败，可以重新发起");
                        },
                        onError: (error) => toast.error((error as Error).message),
                      },
                    );
                  }}
                >
                  {fail.isPending ? "提交中…" : "确认失败"}
                </Button>
                <button
                  type="button"
                  className="text-sm text-muted hover:underline"
                  onClick={() => setMode(null)}
                >
                  取消
                </button>
              </div>
            </div>
          )}

          {/* 错票纠错：一条原子资金链（全额退款 → 作废旧票 → 登记新票 → 再付款），
              任一步失败整体回滚；金额与供应商仍由服务端按三单匹配复核。 */}
          {mode === "correction" && paidOne && (
            <div className="mt-3 rounded-md border border-line bg-section/60 p-3">
              <div className="flex flex-wrap items-end gap-3">
                <Field label="新票发票号" className="w-44">
                  <Input
                    value={correctInvoiceNo}
                    onChange={(event) => setCorrectInvoiceNo(event.target.value)}
                    maxLength={64}
                    placeholder="替换票的号码"
                  />
                </Field>
                <Field label="新票金额（元）" className="w-40" hint="含税总额">
                  <Input
                    className="text-right"
                    inputMode="decimal"
                    value={correctAmountYuan}
                    onChange={(event) => setCorrectAmountYuan(event.target.value)}
                  />
                </Field>
                <Field label="税额（元）" className="w-32" hint="只记录，不参与匹配">
                  <Input
                    className="text-right"
                    inputMode="decimal"
                    value={correctTaxYuan}
                    onChange={(event) => setCorrectTaxYuan(event.target.value)}
                  />
                </Field>
                <Field label="开票日期（可选）" className="w-40">
                  <Input
                    type="date"
                    value={correctIssuedOn}
                    onChange={(event) => setCorrectIssuedOn(event.target.value)}
                  />
                </Field>
              </div>
              <p className="mt-2 text-xs text-muted">
                供应商固定为订单供应商（{orderSupplierId.slice(0, 8)}…）；
                旧票款 {formatFen(paidOne.amount_fen)} 会全额退回预算，再按新票金额重新付款。
              </p>
              {formError && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  {formError}
                </p>
              )}
              <div className="mt-3 flex items-center gap-3">
                <Button
                  disabled={correct.isPending}
                  onClick={async () => {
                    setFormError(null);
                    let amount: number;
                    let tax: number;
                    try {
                      amount = yuanToFen(correctAmountYuan);
                      tax = correctTaxYuan === "" ? 0 : yuanToFen(correctTaxYuan);
                    } catch {
                      setFormError("金额格式不对：最多两位小数");
                      return;
                    }
                    if (!correctInvoiceNo.trim()) {
                      setFormError("新票发票号不能为空");
                      return;
                    }
                    if (amount <= 0) {
                      setFormError("新票金额必须大于 0");
                      return;
                    }
                    if (tax > amount) {
                      setFormError("税额不能大于新票金额");
                      return;
                    }
                    const ok = await confirm({
                      title: "确认执行错票纠错？",
                      description: (
                        <>
                          <p>
                            这是一条原子资金链：全额退款{" "}
                            {formatFen(paidOne.amount_fen)} → 作废旧票 → 登记新票 →
                            按新票重新付款。
                          </p>
                          <p className="text-muted">
                            任一步失败都会整体回滚；成功后旧付款单转「已全额退款」。
                          </p>
                        </>
                      ),
                      confirmLabel: "确认纠错",
                      danger: true,
                    });
                    if (!ok) return;
                    correct.mutate(
                      {
                        paymentId: paidOne.id,
                        supplier_id: orderSupplierId,
                        invoice_no: correctInvoiceNo.trim(),
                        amount_fen: amount,
                        tax_amount_fen: tax,
                        issued_on: correctIssuedOn === "" ? null : correctIssuedOn,
                        version,
                        idempotencyKey: correctKey,
                      },
                      {
                        onSuccess: (result) => {
                          rotateCorrectKey();
                          setMode(null);
                          toast.success(
                            `纠错完成：旧单已全额退款，新单已付款 ${formatFen(
                              result.second_payment_amount_fen,
                            )}`,
                          );
                        },
                        onError: (error) => {
                          // 4xx 确定拒绝换键；超时/5xx/429 不换，同键重放（D8）
                          if (shouldRotateIdempotencyKey(error)) rotateCorrectKey();
                          setFormError((error as Error).message);
                          toast.error((error as Error).message);
                        },
                      },
                    );
                  }}
                >
                  {correct.isPending ? "纠错中…" : "确认纠错"}
                </Button>
                <button
                  type="button"
                  className="text-sm text-muted hover:underline"
                  onClick={() => setMode(null)}
                >
                  取消
                </button>
              </div>
            </div>
          )}

          {pay.isSuccess && (
            <div className="mt-3">
              <HintNote>
                付款完成：实付 {formatFen(pay.data.amount_fen)}，
                释放预留差额 {formatFen(pay.data.released_fen)}。
                两笔流水都已写入（`SPEND` 与 `RELEASE`）。
              </HintNote>
            </div>
          )}
          {refund.isError && (
            <div className="mt-3">
              <ErrorNote error={refund.error} />
            </div>
          )}
          {refund.isSuccess && (
            <div className="mt-3">
              <HintNote>
                退款完成：本次退 {formatFen(refund.data.amount_fen)}，累计已退{" "}
                {formatFen(refund.data.refunded_fen)}，还可退{" "}
                {formatFen(refund.data.refundable_fen)}。
                {refund.data.refundable_fen === 0
                  ? " 已退满，付款单转为「已全额退款」，预算同时冲正。"
                  : " 部分退款：付款单仍是「已付款」，预算已按本次退款冲正。"}
              </HintNote>
            </div>
          )}
          {correct.isSuccess && (
            <div className="mt-3">
              <HintNote>
                纠错完成：退款 {formatFen(correct.data.refund_amount_fen)}，作废旧票{" "}
                {correct.data.voided_invoice_ids.length} 张，新单已付款{" "}
                {formatFen(correct.data.second_payment_amount_fen)}。
                预算按退款冲正、再按新票金额入账，两笔都有流水。
              </HintNote>
            </div>
          )}
          {lastPaid && !pay.isSuccess && (
            <div className="mt-3">
              <HintNote>
                已于 {formatDateTime(lastPaid.paid_at ?? lastPaid.created_at)} 付款
                {formatFen(lastPaid.amount_fen)}。
              </HintNote>
            </div>
          )}

          {create.isError && (
            <div className="mt-3">
              <ErrorNote error={create.error} />
            </div>
          )}
          {pay.isError && (
            <div className="mt-3">
              <ErrorNote error={pay.error} />
            </div>
          )}
          {fail.isError && (
            <div className="mt-3">
              <ErrorNote error={fail.error} />
            </div>
          )}
          {close.isError && (
            <div className="mt-3">
              <ErrorNote error={close.error} />
            </div>
          )}
        </>
      )}
    </Card>
  );
}

/** 把 ApiError 的 message 提出来给 window.prompt 之外的地方用（保留给将来）。 */
export function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error);
}
