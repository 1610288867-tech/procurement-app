import Link from "next/link";

import { RenewOn401 } from "@/components/renew-on-401";
import { getAccount, serverGet } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { formatFen } from "@/lib/money";
import type {
  BudgetBoardOut,
  RequestPageOut,
  RequestStatus,
  SupplierOut,
  TodoPageOut,
} from "@/lib/generated/types.gen";

export const metadata = { title: "工作台" };

const STATUS_CN: Record<RequestStatus, string> = {
  DRAFT: "草稿", IN_APPROVAL: "审批中", SOURCING: "询价中", AWARDED: "已定标", ORDERED: "已下单",
  RECEIVED: "已收货", INVOICED: "已收票", PAID: "已付款", CLOSED: "已归档", REJECTED: "已驳回",
  WITHDRAWN: "已撤回", DISCARDED: "已丢弃",
};

/** 工作台（多查询聚合 + 角色差异 + 加载失败）。
 *  与 Vite 版同口径：最近申请、我的待办、合格供应商、系统状态；
 *  预算看板只给 FINANCE/ADMIN（角色差异由服务端 me() 判定）。 */
export default async function Home() {
  const account = await getAccount();
  const canSeeBudgets =
    account?.roles.some((r) => r === "FINANCE" || r === "ADMIN") ?? false;

  const [requests, tasks, suppliers, ready, budgets] = await Promise.all([
    serverGet<RequestPageOut>("/api/v1/requests?limit=5"),
    account
      ? serverGet<TodoPageOut>("/api/v1/approvals/tasks?limit=5&offset=0")
      : Promise.resolve(null),
    serverGet<SupplierOut[]>("/api/v1/suppliers"),
    serverGet<{ status: string; components?: Record<string, string> }>("/health/ready", { auth: false }),
    canSeeBudgets
      ? serverGet<BudgetBoardOut[]>("/api/v1/budgets")
      : Promise.resolve(null),
  ]);

  return (
    <>
      {!account && (
        <div className="card">
          <h2>未登录</h2>
          <p className="desc">
            「最近申请」「我的待办」「预算看板」需要登录后由 FastAPI 按权限返回。合格供应商列表也要求登录。
            <Link href="/login"> 去登录 →</Link>
          </p>
        </div>
      )}

      <section className="card">
        <div className="row"><h2>最近申请</h2></div>
        {requests.ok ? (
          requests.data.items.length === 0 ? <p className="muted">还没有申请。</p> : (
            <table>
              <thead><tr><th>单号</th><th>标题</th><th>状态</th><th>金额</th><th>创建</th></tr></thead>
              <tbody>
                {requests.data.items.map((r) => (
                  <tr key={r.id}>
                    <td><Link href={`/requests/${r.id}`}>{r.code}</Link></td>
                    <td>{r.title}</td>
                    <td><span className="badge">{STATUS_CN[r.status] ?? r.status}</span></td>
                    <td>{formatFen(r.amount_total_fen)}</td>
                    <td className="muted">{formatDateTime(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        ) : requests.unauthorized ? (
          account ? <RenewOn401 /> : <p className="muted">登录后可见。</p>
        ) : (
          <p className="error-box">读取失败（{requests.status}）：{requests.error}</p>
        )}
      </section>

      {tasks && (
        <section className="card">
          <h2>我的待办（当前级审批）</h2>
          {tasks.ok ? (
            tasks.data.items.length === 0 ? <p className="muted">暂无轮到您的审批。</p> : (
              <table>
                <thead><tr><th>单号</th><th>标题</th><th>角色</th><th>级</th></tr></thead>
                <tbody>
                  {tasks.data.items.map(({ task, request }) => (
                    <tr key={task.id}>
                      <td><Link href={`/requests/${request.id}`}>{request.code}</Link></td>
                      <td>{request.title}</td>
                      <td>{task.role}</td>
                      <td>{task.step_order}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          ) : tasks.unauthorized ? <RenewOn401 /> : (
            <p className="error-box">读取失败（{tasks.status}）：{tasks.error}</p>
          )}
        </section>
      )}

      <section className="card">
        <div className="row"><h2>合格供应商</h2><Link href="/suppliers">查看全部 →</Link></div>
        {suppliers.ok ? (
          <>
            <p className="desc">共 {suppliers.data.length} 家（接口只返回未停用且资质未过期）。</p>
            <table>
              <thead><tr><th>编码</th><th>名称</th><th>资质到期</th></tr></thead>
              <tbody>{suppliers.data.slice(0, 5).map((s) => (
                <tr key={s.id}><td>{s.code}</td><td>{s.name}</td><td className="muted">{formatDate(s.qualification_expires_at) ?? "—"}</td></tr>
              ))}</tbody>
            </table>
          </>
        ) : suppliers.unauthorized ? <RenewOn401 /> : (
          <p className="error-box">读取失败（{suppliers.status}）：{suppliers.error}</p>
        )}
      </section>

      {budgets && (
        <section className="card">
          <h2>预算看板（FINANCE/ADMIN 可见）</h2>
          {budgets.ok ? (
            budgets.data.length === 0 ? <p className="muted">暂无预算行。</p> : (
              <table>
                <thead><tr><th>部门</th><th>品类</th><th>总额</th><th>已花</th><th>预留</th></tr></thead>
                <tbody>{budgets.data.slice(0, 5).map((b) => (
                  <tr key={b.id}>
                    <td>{b.department_id}</td><td>{b.category_name}</td>
                    <td>{formatFen(b.amount_total_fen)}</td>
                    <td>{formatFen(b.amount_spent_fen)}</td>
                    <td>{formatFen(b.amount_reserved_fen)}</td>
                  </tr>
                ))}</tbody>
              </table>
            )
          ) : budgets.unauthorized ? <RenewOn401 /> : (
            <p className="error-box">读取失败（{budgets.status}）：{budgets.error}</p>
          )}
        </section>
      )}

      <section className="card">
        <h2>系统状态</h2>
        {ready.ok ? (
          <p>
            <span className="badge">{ready.data.status}</span>
            <span className="muted">{" "}{Object.entries(ready.data.components ?? {}).map(([k, v]) => k + "=" + v).join(" · ")}</span>
          </p>
        ) : <p className="muted">读取失败：{ready.error}</p>}
      </section>
    </>
  );
}

function formatDate(value: string | null | undefined) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString().slice(0, 10);
}
