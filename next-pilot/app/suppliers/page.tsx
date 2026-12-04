import Link from "next/link";

import { RenewOn401 } from "@/components/renew-on-401";
import { serverGet } from "@/lib/api";
import { formatDate } from "@/lib/datetime";
import type { SupplierOut } from "@/lib/generated/types.gen";

export const metadata = { title: "合格供应商" };

const PAGE_SIZE = 10; // 与 Vite 版同口径的前端分页

/** 合格供应商（登录可读；搜索 + 分页 + URL 状态 + 两种空结果）。
 *  与 Vite 版口径一致：接口只返回合格供应商，不做客户端再过滤；
 *  搜索/页码全部驱动 searchParams（服务端渲染），与 Vite 的组件内状态是刻意对比点。 */
export default async function SuppliersPage({
  searchParams,
}: {
  searchParams: Promise<{ q?: string; page?: string }>;
}) {
  const { q, page: pageParam } = await searchParams;
  const keyword = (q ?? "").trim();

  const res = await serverGet<SupplierOut[]>("/api/v1/suppliers");

  if (res.unauthorized) {
    return (
      <section className="card">
        <h2>合格供应商</h2>
        <p className="desc">此接口要求登录（2026-10-03 起）。</p>
        <RenewOn401 />
      </section>
    );
  }
  if (!res.ok) {
    return <div className="error-box">合格供应商读取失败（{res.status}）：{res.error}</div>;
  }

  const all = res.data;
  const filtered = keyword
    ? all.filter((s) => (s.code + s.name).toLowerCase().includes(keyword.toLowerCase()))
    : all;
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const page = Math.min(Math.max(1, Number(pageParam ?? "1") || 1), pageCount);
  const rows = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  const href = (p: number) => {
    const sp = new URLSearchParams();
    if (keyword) sp.set("q", keyword);
    if (p > 1) sp.set("page", String(p));
    const s = sp.toString();
    return "/suppliers" + (s ? `?${s}` : "");
  };

  return (
    <section className="card">
      <div className="row">
        <h2>合格供应商（{filtered.length}）</h2>
        <Link href="/">← 工作台</Link>
      </div>
      <p className="desc">只列出未停用且资质未过期（按接口口径）。搜索与页码在 URL 上，刷新/分享不丢状态。</p>

      <form method="get" action="/suppliers" className="row" style={{ margin: "10px 0", justifyContent: "flex-start" }}>
        <input name="q" defaultValue={keyword} placeholder="搜编码或名称" style={{ width: 240 }} />
        <button type="submit">搜索</button>
      </form>

      {all.length === 0 ? (
        <p className="muted">当前没有可选用的供应商，请联系采购部门维护合格供应商清单。</p>
      ) : filtered.length === 0 ? (
        <p className="muted">没有匹配「{keyword}」的供应商。换个词，或清空搜索看全部。</p>
      ) : (
        <>
          <table>
            <thead><tr><th>编码</th><th>名称</th><th>资质到期</th></tr></thead>
            <tbody>
              {rows.map((s) => {
                const until = formatDate(s.qualification_expires_at);
                const days = s.qualification_expires_at
                  ? Math.floor((new Date(s.qualification_expires_at).getTime() - Date.now()) / 86_400_000)
                  : null;
                return (
                  <tr key={s.id}>
                    <td>{s.code}</td>
                    <td>{s.name}</td>
                    <td>
                      <span className="muted">{until ?? "—"}</span>
                      {days !== null && days < 0 && <span className="badge">已过期</span>}
                      {days !== null && days >= 0 && days <= 30 && <span className="badge">{days} 天后到期</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {pageCount > 1 && (
            <p className="row" style={{ justifyContent: "flex-start", gap: 12 }}>
              {page > 1 && <Link href={href(page - 1)}>← 上一页</Link>}
              <span className="muted">第 {page} / {pageCount} 页</span>
              {page < pageCount && <Link href={href(page + 1)}>下一页 →</Link>}
            </p>
          )}
        </>
      )}
    </section>
  );
}
