import Link from "next/link";
import { hasSessionCookie, serverGet } from "@/lib/api";
import { formatFen } from "@/lib/money";

export const metadata = { title: "工作台" };

type ReqItem = { id: string; code: string; title: string; status: string; amount_total_fen: number };
type TaskItem = { task: { id: string; role: string; step_order: number }; request: { code: string; title: string } };
type Supplier = { id: string; code: string; name: string; active: boolean };
type Ready = { status: string; components?: Record<string, string> };

const STATUS_CN: Record<string, string> = {
  DRAFT: "草稿", IN_APPROVAL: "审批中", SOURCING: "询价中", AWARDED: "已定标", ORDERED: "已下单",
  RECEIVED: "已收货", INVOICED: "已收票", PAID: "已付款", CLOSED: "已归档", REJECTED: "已驳回",
  WITHDRAWN: "已撤回", DISCARDED: "已丢弃",
};

export default async function Home() {
  const authed = await hasSessionCookie();
  const [requests, tasks, suppliers, ready] = await Promise.all([
    serverGet<{ items: ReqItem[]; total: number }>("/api/v1/requests?limit=5", { auth: true }),
    authed ? serverGet<{ items: { task: TaskItem["task"]; request: TaskItem["request"] }[]; total: number }>("/api/v1/approvals/tasks?limit=5&offset=0", { auth: true }) : Promise.resolve(null),
    serverGet<Supplier[]>("/api/v1/suppliers", { auth: true }),
    serverGet<Ready>("/health/ready"),
  ]);

  return (
    <>
      {!authed && (
        <div className="card">
          <h2>未登录</h2>
          <p className="desc">「最近申请」「我的待办」需要登录后由 FastAPI 按权限返回。合格供应商是公开页，无需登录。
            <Link href="/login"> 去登录 →</Link></p>
        </div>
      )}
      <section className="card">
        <h2>最近申请</h2>
        {requests.ok ? (
          <table>
            <thead><tr><th>单号</th><th>标题</th><th>状态</th><th>金额</th></tr></thead>
            <tbody>
              {requests.data.items.map((r) => (
                <tr key={r.id}>
                  <td>{r.code}</td><td>{r.title}</td>
                  <td><span className="badge">{STATUS_CN[r.status] ?? r.status}</span></td>
                  <td>{formatFen(r.amount_total_fen)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">{authed ? "读取失败：" + requests.error : "登录后可见。"}</p>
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
                    <tr key={task.id}><td>{request.code}</td><td>{request.title}</td><td>{task.role}</td><td>{task.step_order}</td></tr>
                  ))}
                </tbody>
              </table>
            )
          ) : <p className="muted">读取失败：{tasks.error}</p>}
        </section>
      )}
      <section className="card">
        <div className="row"><h2>合格供应商</h2><Link href="/suppliers">查看全部 →</Link></div>
        {suppliers.ok ? (
          <>
            <p className="desc">共 {suppliers.data.length} 家（只含未停用且资质未过期）。</p>
            <table>
              <thead><tr><th>编码</th><th>名称</th></tr></thead>
              <tbody>{suppliers.data.slice(0, 5).map((s) => (<tr key={s.id}><td>{s.code}</td><td>{s.name}</td></tr>))}</tbody>
            </table>
          </>
        ) : <p className="muted">读取失败：{suppliers.error}</p>}
      </section>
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
