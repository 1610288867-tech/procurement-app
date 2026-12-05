import Link from "next/link";

import { ItemsEditor } from "@/components/items-editor";
import { RenewOn401 } from "@/components/renew-on-401";
import { SubmitAction } from "@/components/submit-action";
import { serverGet } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/datetime";
import { formatFen } from "@/lib/money";
import type { AttachmentOut, FlowOut, RequestDetailOut } from "@/lib/generated/types.gen";

export const metadata = { title: "申请详情" };

type FlowStep = { role: string; order: number; mode: string };

/** 申请详情（多分区 + 附件 + 权限错误 + 长内容）。
 *  分区：概要 / 明细 / 审批进度 / 附件 / 事件时间线；草稿态显示提交（写操作切片）。 */
export default async function RequestDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;

  const [detailRes, flowRes, attachmentsRes] = await Promise.all([
    serverGet<RequestDetailOut>(`/api/v1/requests/${id}`),
    serverGet<FlowOut>(`/api/v1/approvals/requests/${id}/flow`),
    serverGet<AttachmentOut[]>(`/api/v1/requests/${id}/attachments`),
  ]);

  if (detailRes.unauthorized) {
    return (
      <section className="card">
        <h2>申请详情</h2>
        <RenewOn401 />
      </section>
    );
  }
  if (!detailRes.ok) {
    return (
      <div className="error-box">
        {detailRes.status === 404
          ? "申请不存在或不在你的可见范围内（404）。范围外一律 404，不暴露存在性。"
          : `读取失败（${detailRes.status}）：${detailRes.error}`}
        {"  "}<Link href="/">返回工作台</Link>
      </div>
    );
  }

  const { request, items, timeline } = detailRes.data;
  const flow = flowRes.ok ? flowRes.data : null;
  const attachments = attachmentsRes.ok ? attachmentsRes.data : [];
  const steps: FlowStep[] = Array.isArray((flow?.policy_snapshot as { steps?: FlowStep[] } | undefined)?.steps)
    ? (flow!.policy_snapshot as { steps: FlowStep[] }).steps
    : [];

  return (
    <>
      <section className="card">
        <div className="row">
          <h2>{request.title}</h2>
          <span className="badge">{request.status}</span>
        </div>
        <p className="desc">
          {request.code} · 金额 {formatFen(request.amount_total_fen)} · 创建于 {formatDateTime(request.created_at)}
          {request.needed_on ? ` · 需要于 ${formatDate(request.needed_on)}` : ""}
        </p>
        {request.reason && (
          <p style={{ whiteSpace: "pre-wrap", marginTop: 8 }}>{request.reason}</p>
        )}
        {request.status === "DRAFT" && (
          <div style={{ marginTop: 10 }}>
            <SubmitAction requestId={request.id} version={request.version} />
            <p className="muted" style={{ marginBottom: 0 }}>
              先在下方「明细编辑」保存明细（金额会重算），再点提交。
            </p>
          </div>
        )}
      </section>

      {request.status === "DRAFT" && (
        <ItemsEditor requestId={request.id} version={request.version} initialItems={items} />
      )}

      {request.status !== "DRAFT" && (
      <section className="card">
        <h2>明细（{items.length}）</h2>
        <table>
          <thead><tr><th>#</th><th>名称</th><th>规格</th><th>数量</th><th>单位</th><th>单价</th><th>小计</th></tr></thead>
          <tbody>
            {items.map((it) => (
              <tr key={it.id}>
                <td>{it.line_no}</td><td>{it.name}</td><td>{it.spec ?? "—"}</td>
                <td>{it.quantity}</td><td>{it.unit}</td>
                <td>{formatFen(it.unit_price_fen)}</td><td>{formatFen(it.amount_fen)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      )}

      <section className="card">
        <h2>审批进度</h2>
        {flow ? (
          <>
            <p className="desc">
              当前级 {flow.current_step_order}
              {flow.completed_at ? ` · 已完成于 ${formatDateTime(flow.completed_at)}` : " · 审批中"}
            </p>
            {steps.length > 0 && (
              <p className="muted">链路：{steps.map((s) => `第${s.order}级 ${s.role}${s.mode === "ALL" ? "（会签）" : ""}`).join(" → ")}</p>
            )}
          </>
        ) : flowRes.ok ? (
          <p className="muted">暂无审批流数据。</p>
        ) : (
          <p className="muted">审批流读取失败（{flowRes.status}）。</p>
        )}
      </section>

      <section className="card">
        <h2>附件（{attachments.length}）</h2>
        {attachments.length === 0 ? <p className="muted">没有附件。</p> : (
          <table>
            <thead><tr><th>文件名</th><th>类型</th><th>上传时间</th><th></th></tr></thead>
            <tbody>
              {attachments.map((a) => (
                <tr key={a.id}>
                  <td>{a.original_filename}</td><td>{a.kind}</td>
                  <td className="muted">{formatDateTime(a.created_at)}</td>
                  <td><a href={`/api/v1/attachments/${a.id}/download`}>下载</a></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h2>时间线（{timeline.length}）</h2>
        {timeline.length === 0 ? <p className="muted">暂无事件。</p> : (
          <ul>
            {timeline.map((e) => (
              <li key={e.id}>
                <span className="badge">{e.event_type}</span>{" "}
                <span className="muted">{formatDateTime(e.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
