/** 供应商绩效（管理端，阶段 6.1/6.2）。
 *
 * 三组数：交付（平均/P90 交货天数、承诺交期准时率、超期未收货）、
 * 验收（合格数量/下单数量）、价格（与同行报价单价的偏离度）。
 *
 * 这个页面只给采购/财务/管理员：里面有同行报价与中标价的差额，申请人看到等于摊开比价底牌。
 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { api, request } from "../../api/client";
import {
  Badge,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  Loading,
  PageHeader,
  Row,
  Select,
  Stat,
  Table,
} from "../../components/ui";
import { formatDate, formatDateTime } from "../../lib/datetime";
import { formatFen } from "../../lib/money";

type PerformanceOrder = {
  order_no: string;
  request_id: string;
  amount_fen: number;
  ordered_at: string;
  promised_on: string | null;
  received_at: string | null;
  delivery_days: number | null;
};

type Performance = {
  supplier_id: string;
  supplier_name: string;
  supplier_code: string;
  active: boolean;
  delivery: {
    order_count: number;
    delivered_count: number;
    avg_days: number | null;
    p90_days: number | null;
    undelivered_alert_count: number;
  };
  on_time_delivery_rate: number | null;
  promised_delivered_count: number;
  promised_overdue_open_count: number;
  acceptance_rate: number | null;
  accepted_quantity: number;
  ordered_quantity: number;
  price_deviation: number | null;
  peer_quote_count: number;
  qualification_expires_at: string | null;
  qualification_state: string;
  days_until_expiry: number | null;
  orders: PerformanceOrder[];
};

const QUALIFICATION_LABEL: Record<string, { text: string; tone: "success" | "warning" | "danger" | "neutral" }> = {
  OK: { text: "资质有效", tone: "success" },
  EXPIRING: { text: "即将到期", tone: "warning" },
  EXPIRED: { text: "已过期", tone: "danger" },
  UNKNOWN: { text: "未登记到期日", tone: "neutral" },
};

function days(value: number | null): string {
  return value === null ? "—" : `${value.toFixed(1)} 天`;
}

function percent(value: number | null): string {
  return value === null ? "—" : `${(value * 100).toFixed(1)}%`;
}

function deviation(value: number | null): string {
  // 负数是"比同行便宜"，正数是"贵"；0 也要显示成 0.0%，不能显示成"—"
  if (value === null) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${(value * 100).toFixed(1)}%`;
}

export default function AdminSupplierPerformance() {
  const [supplierId, setSupplierId] = useState<string>("");

  const suppliers = useQuery({
    queryKey: ["admin", "supplier-options"],
    // 用全量端点而不是公开的 /api/v1/suppliers（后者只返回合格供应商）：
    // 文案承诺「停用/资质过期的也在下拉里」—— 停用供应商的绩效是历史事实，
    // 采购恰恰要回看；公开端点会让他们"没搜到就是没有"。
    // 之前误用 `/api/v1/admin/suppliers`（仅管理员）：采购/财务打开页面 403，
    // 整页只剩错误条 —— 现走 `/api/v1/suppliers/all`（同一批三角色）。
    queryFn: () => api.listAllSuppliers(),
  });

  const selected = supplierId || suppliers.data?.[0]?.id || "";

  const performance = useQuery({
    queryKey: ["admin", "supplier-performance", selected],
    queryFn: () => request<Performance>(`/api/v1/suppliers/${selected}/performance`),
    enabled: selected !== "",
  });

  const data = performance.data;
  const qualification = data ? QUALIFICATION_LABEL[data.qualification_state] ?? QUALIFICATION_LABEL.UNKNOWN : null;

  return (
    <>
      <PageHeader
        title="供应商绩效"
        description="交付、验收、价格三组数；准时率只统计有承诺交期且已收货的订单。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "管理员" }, { label: "供应商绩效" }]}
      />

      <Card title="选择供应商" description="只看已下单过的供应商更省事，但下拉里给了全部，避免「没搜到就是没有」的误判。">
        {suppliers.isPending && <Loading />}
        <ErrorNote error={suppliers.error} />
        {suppliers.data && suppliers.data.length === 0 && <EmptyState>还没有供应商。</EmptyState>}
        {suppliers.data && suppliers.data.length > 0 && (
          <Select
            value={selected}
            onChange={(event) => setSupplierId(event.target.value)}
            aria-label="选择供应商"
            data-testid="supplier-performance-select"
          >
            {suppliers.data.map((supplier) => (
              <option key={supplier.id} value={supplier.id}>
                {supplier.code} · {supplier.name}
              </option>
            ))}
          </Select>
        )}
      </Card>

      <div data-testid="supplier-performance" className="mt-4 space-y-4">
        {performance.isPending && selected !== "" && <Loading label="正在算绩效…" />}
        <ErrorNote error={performance.error} />

        {data && (
          <>
            <Card
              title={`${data.supplier_code} · ${data.supplier_name}`}
              description={data.active ? "在合格清单里" : "已停用（历史订单仍计入统计）"}
              action={qualification && <Badge tone={qualification.tone}>{qualification.text}</Badge>}
            >
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Stat
                  label="平均交付"
                  value={days(data.delivery.avg_days)}
                  hint={`${data.delivery.delivered_count} 张已收货`}
                />
                <Stat
                  label="P90 交付"
                  value={days(data.delivery.p90_days)}
                  hint="九成订单在此天数内到货"
                />
                <Stat
                  label="准时交付率"
                  value={percent(data.on_time_delivery_rate)}
                  hint={`${data.promised_delivered_count} 张有承诺交期且已收货`}
                  tone={
                    data.on_time_delivery_rate !== null &&
                    data.on_time_delivery_rate < 0.9
                      ? "warning"
                      : "default"
                  }
                />
                <Stat
                  label="超承诺交期未收货"
                  value={String(data.promised_overdue_open_count)}
                  hint={`共 ${data.delivery.order_count} 张订单`}
                  tone={data.promised_overdue_open_count > 0 ? "warning" : "default"}
                />
                <Stat
                  label="验收合格率"
                  value={percent(data.acceptance_rate)}
                  hint={`${data.accepted_quantity} / ${data.ordered_quantity} 件`}
                />
                <Stat
                  label="报价偏离"
                  value={deviation(data.price_deviation)}
                  hint={
                    data.peer_quote_count > 0
                      ? `对比 ${data.peer_quote_count} 条同行报价`
                      : "同期没有同行报价可比"
                  }
                  tone={
                    data.price_deviation !== null && data.price_deviation > 0.05 ? "warning" : "default"
                  }
                />
                <Stat
                  label="资质到期"
                  value={formatDate(data.qualification_expires_at) ?? "—"}
                  hint={
                    data.days_until_expiry === null
                      ? "未登记到期日"
                      : data.days_until_expiry < 0
                        ? `已过期 ${Math.abs(data.days_until_expiry)} 天`
                        : `还剩 ${data.days_until_expiry} 天`
                  }
                  tone={
                    data.qualification_state === "EXPIRED"
                      ? "danger"
                      : data.qualification_state === "EXPIRING"
                        ? "warning"
                        : "default"
                  }
                />
              </div>
            </Card>

            <Card title="订单明细" description="点单号跳到申请详情；这里的金额是订单金额，不是发票金额。">
              {data.orders.length === 0 ? (
                <EmptyState>这家供应商还没有订单。</EmptyState>
              ) : (
                <Table
                  caption="供应商订单明细"
                  sticky
                  dense
                  head={[
                    "单号",
                    "订单号",
                    "金额",
                    "下单时间",
                    "承诺交期",
                    "收货时间",
                    "交付天数",
                  ]}
                >
                  {data.orders.map((order) => (
                    <Row key={order.order_no}>
                      <Cell>
                        <Link className="text-body hover:underline" to={`/requests/${order.request_id}`}>
                          查看
                        </Link>
                      </Cell>
                      <Cell className="font-mono text-muted">{order.order_no}</Cell>
                      <Cell align="right">{formatFen(order.amount_fen)}</Cell>
                      <Cell className="text-muted">{formatDateTime(order.ordered_at)}</Cell>
                      <Cell className="text-muted">{formatDate(order.promised_on) ?? "—"}</Cell>
                      <Cell className="text-muted">
                        {order.received_at ? formatDateTime(order.received_at) : "未收货"}
                      </Cell>
                      <Cell align="right">{days(order.delivery_days)}</Cell>
                    </Row>
                  ))}
                </Table>
              )}
            </Card>
          </>
        )}
      </div>
    </>
  );
}
