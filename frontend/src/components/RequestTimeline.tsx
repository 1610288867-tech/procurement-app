/** 全生命周期事件时间线（M9）。
 *
 * ============================ 它和 ApprovalTimeline 不是一回事 ============================
 * 两个组件看起来都是时间轴，但**数据来源与回答的问题完全不同**：
 *
 * | 组件 | 数据来源 | 回答的问题 |
 * | --- | --- | --- |
 * | `ApprovalTimeline` | `approval_tasks` + `policy_snapshot` | 这笔申请**卡在谁那里**、还有几级没走 |
 * | `RequestTimeline`（本文件） | `request_events` | 这笔申请**经历过什么**（含上传附件、将来的询价/收货/付款） |
 *
 * 前者会随任务状态变化（是"当前进度视图"），后者**只追加**（是"历史流水"）。
 * 混成一个组件的话，M10 想加"付款完成"这种事件就无处安放 ——
 * 它不是审批链上的一级。所以这里各管各的。
 *
 * ============================ 顺序由后端保证 ============================
 * 后端按 `request_events.seq`（数据库发的单调序列）正序返回，**不按时间戳** ——
 * 同一事务里写的多条事件时间戳可能相同，按时间排会退化成随机顺序（M8 修过）。
 * 所以这里**就地渲染、不自己排序**：前端再排一次等于把这个保证复制一份，
 * 两份排序早晚会不一致。
 */

import type { RequestEvent } from "../api/client";
import { formatDateTime } from "../lib/datetime";
import { formatFen } from "../lib/money";

/** 事件类型 → 中文（词表在 `backend/app/domain/events.py`）。
 *
 * 认不出的一律**原样显示英文码**，不显示"未知事件"：
 * 排查问题时那个英文码才是线索（而且它同时说明"有人绕过了常量表"）。
 */
export const EVENT_LABEL: Record<string, string> = {
  REQUEST_CREATED: "创建草稿",
  REQUEST_UPDATED: "修改草稿",
  REQUEST_SUBMITTED: "提交",
  REQUEST_WITHDRAWN: "撤回",
  REQUEST_DISCARDED: "丢弃",
  // 终止（口径⑤，2026-12-21）：两步 —— 采购发起、财务确认关单
  REQUEST_TERMINATION_REQUESTED: "发起终止",
  REQUEST_TERMINATED: "终止",
  APPROVAL_STARTED: "生成审批链",
  APPROVAL_CLAIMED: "认领审批任务",
  APPROVAL_APPROVED: "审批通过",
  APPROVAL_REJECTED: "审批驳回",
  APPROVAL_COMPLETED: "审批全部通过",
  ATTACHMENT_ADDED: "上传附件",
  // 删除附件**也进时间线**：附件是审计证据，"曾经附过、后来删了"
  // 本身就是必须留痕的事实 —— 否则事后查"这份合同怎么没了"永远查不出来。
  ATTACHMENT_REMOVED: "删除附件",
  // ---- 履约链（M10 / M16，词表与 backend/app/domain/events.py 一一对应）----
  // 没有这些词条的话，履约/付款/退款事件在详情页原样显示英文码，
  // 审计证据链在界面上就断在收货之后。
  QUOTATION_ADDED: "登记报价",
  QUOTATION_AWARDED: "定标",
  ORDER_PLACED: "下单",
  GOODS_RECEIVED: "收货",
  INVOICE_ADDED: "登记发票",
  INVOICE_MATCH_FAILED: "三单匹配未通过",
  INVOICE_VOIDED: "作废发票",
  PAYMENT_CREATED: "创建付款单",
  PAYMENT_COMPLETED: "付款完成",
  PAYMENT_FAILED: "付款失败",
  REQUEST_CLOSED: "归档",
  REFUND_COMPLETED: "退款冲正",
};

const STATUS_LABEL: Record<string, string> = {
  DRAFT: "草稿",
  IN_APPROVAL: "审批中",
  SOURCING: "询价中",
  // M10 的三个履约状态（与 ui.tsx 的徽章文案保持一致 —— 同一个状态在时间线与徽章上
  // 显示成两个词，是最容易让人以为"这是两件事"的那种不一致）
  AWARDED: "已定标",
  ORDERED: "已下单",
  RECEIVED: "已收货",
  INVOICED: "已收票",
  PAID: "已付款",
  CLOSED: "已归档",
  REJECTED: "已驳回",
  WITHDRAWN: "已撤回",
  DISCARDED: "已丢弃",
  TERMINATED: "已终止",
};

function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status;
}

/** 时间统一由 `lib/datetime` 处理：后端给的是 UTC（带 Z），
 *  直接截字符串会显示成早 8 小时。 */
const formatTime = formatDateTime;

function formatSize(bytes: unknown): string | null {
  if (typeof bytes !== "number" || bytes <= 0) return null;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** 事件附带的一句话说明（来自 `payload` 快照）。
 *
 * 事件表刻意**不设外键到明细**：明细会被覆盖式替换，事件必须留下当时的快照。
 * 这里读的就是那份快照，所以历史事件的说明不会随数据变化而改写 ——
 * 这正是"只追加"的价值。
 */
function describe(event: RequestEvent): string | null {
  const payload = event.payload ?? {};
  // 上传与删除都记了 `filename` / `size_bytes`：删除那条同样要显示文件名 ——
  // "哪一份被删了"正是留痕要回答的问题。
  if (event.event_type === "ATTACHMENT_ADDED" || event.event_type === "ATTACHMENT_REMOVED") {
    const name = typeof payload.filename === "string" ? payload.filename : "附件";
    const size = formatSize(payload.size_bytes);
    return size ? `${name}（${size}）` : name;
  }
  // 终止两步（口径⑤）：发起那条显示理由，确认那条显示释放了多少预留。
  if (event.event_type === "REQUEST_TERMINATION_REQUESTED") {
    return typeof payload.reason === "string" && payload.reason
      ? `理由：${payload.reason}`
      : null;
  }
  if (event.event_type === "REQUEST_TERMINATED") {
    const released = payload.released_fen;
    return typeof released === "number" && released > 0
      ? `已释放预留 ${formatFen(released)}`
      : null;
  }
  // ---- 金额上屏（审查添加项 9，2026-12-22）：金额就在 payload 里，
  // 页面只显示"N 条"等于让人对不上账。缺键或非数字时不显示（兜底往少显示）。
  const amount = (key: string): string | null => {
    const value = payload[key];
    return typeof value === "number" && Number.isFinite(value) && value > 0
      ? formatFen(value)
      : null;
  };
  if (event.event_type === "QUOTATION_ADDED") {
    const name = typeof payload.supplier_name === "string" ? payload.supplier_name : null;
    const quoted = amount("amount_fen");
    if (!quoted) return null;
    return name ? `${name} 报价 ${quoted}` : `报价 ${quoted}`;
  }
  if (event.event_type === "QUOTATION_AWARDED") {
    return amount("deal_unit_price_fen")
      ? `成交单价 ${amount("deal_unit_price_fen")}`
      : null;
  }
  if (event.event_type === "ORDER_PLACED") {
    return amount("amount_fen") ? `订单金额 ${amount("amount_fen")}` : null;
  }
  if (event.event_type === "INVOICE_ADDED") {
    const no = typeof payload.invoice_no === "string" ? payload.invoice_no : null;
    const invoiceAmount = amount("amount_fen");
    if (!invoiceAmount) return null;
    return no ? `${no} 金额 ${invoiceAmount}` : `金额 ${invoiceAmount}`;
  }
  if (event.event_type === "PAYMENT_CREATED") {
    return amount("amount_fen") ? `付款金额 ${amount("amount_fen")}` : null;
  }
  if (event.event_type === "PAYMENT_COMPLETED") {
    const paid = amount("amount_fen");
    const released = payload.released_fen;
    if (!paid) return null;
    return typeof released === "number" && released > 0
      ? `实付 ${paid}（释放差额 ${formatFen(released)}）`
      : `实付 ${paid}`;
  }
  return null;
}

export function RequestTimeline({
  events,
  /** 空列表时的说明。草稿与已提交的单子看到的空状态不一样，由调用方决定措辞。 */
  emptyHint = "还没有事件。",
}: {
  events: RequestEvent[];
  emptyHint?: string;
}) {
  if (events.length === 0) {
    return <p className="text-sm text-muted">{emptyHint}</p>;
  }

  return (
    <ol className="space-y-0" data-testid="request-timeline">
      {events.map((event, index) => {
        const changed = event.from_status !== event.to_status;
        const detail = describe(event);
        return (
          <li key={event.id} className="flex gap-3">
            {/* 左侧：圆点 + 连接线（最后一项不收线） */}
            <div className="flex flex-col items-center">
              <span
                className={
                  "mt-1 h-2 w-2 shrink-0 rounded-full " +
                  (changed ? "bg-primary" : "bg-line")
                }
                aria-hidden="true"
              />
              {index < events.length - 1 && (
                <span className="w-px flex-1 bg-line" aria-hidden="true" />
              )}
            </div>

            <div className="min-w-0 flex-1 pb-4">
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                <span className="text-sm text-ink">
                  {EVENT_LABEL[event.event_type] ?? event.event_type}
                </span>
                {/* 只有**真的**状态变化才显示 from → to。
                    APPROVAL_STARTED 与 ATTACHMENT_ADDED 的 from == to，
                    给它们画一个 "IN_APPROVAL → IN_APPROVAL" 只会让人困惑。 */}
                {changed && (
                  <span className="text-xs text-muted">
                    {event.from_status ? statusLabel(event.from_status) : "（初始）"}
                    {" → "}
                    {event.to_status ? statusLabel(event.to_status) : "（无）"}
                  </span>
                )}
              </div>
              {detail && <p className="mt-0.5 truncate text-xs text-body">{detail}</p>}
              <p className="mt-0.5 font-mono text-xs text-faint">
                {formatTime(event.created_at)}
              </p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
