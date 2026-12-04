import Link from "next/link";
import { serverGet } from "@/lib/api";

// Metadata：页面级覆盖根模板（本页标题 → “合格供应商 · Next 试点”）。
export const metadata = { title: "合格供应商" };

type Supplier = {
  id: string; code: string; name: string; active: boolean;
  qualification_valid_until?: string | null; contact?: string;
};

// 合格供应商是公开页：数据无需登录；上游接口不收搜索参数，
// 与 Vite 版一致，过滤在页面层完成（searchParams 直接驱动服务端渲染）。
export default async function SuppliersPage({ searchParams }: { searchParams: Promise<{ q?: string }> }) {
  const { q } = await searchParams;
  const keyword = (q ?? "").trim();
  const res = await serverGet<Supplier[]>("/api/v1/suppliers", { auth: true });
  if (!res.ok) {
    return <div className="error-box">合格供应商读取失败：{res.error}</div>;
  }
  const all = res.data.filter((s) => s.active);
  const list = keyword
    ? all.filter((s) => (s.code + s.name).toLowerCase().includes(keyword.toLowerCase()))
    : all;
  return (
    <>
      <section className="card">
        <div className="row">
          <h2>合格供应商（{list.length}）</h2>
          <Link href="/">← 工作台</Link>
        </div>
        <p className="desc">只列出未停用且资质未过期（按接口口径）的供应商。搜索在页面层过滤，与 Vite 版一致。</p>
        <form method="get" action="/suppliers" className="row" style={{ margin: "10px 0", justifyContent: "flex-start" }}>
          <input name="q" defaultValue={keyword} placeholder="搜编码或名称" style={{ width: 240 }} />
          <button type="submit">搜索</button>
        </form>
        <table>
          <thead><tr><th>编码</th><th>名称</th><th>资质有效期</th></tr></thead>
          <tbody>
            {list.length === 0 ? (
              <tr><td colSpan={3} className="muted">没有匹配的供应商。</td></tr>
            ) : (
              list.map((s) => (
                <tr key={s.id}><td>{s.code}</td><td>{s.name}</td><td>{s.qualification_valid_until ?? "—"}</td></tr>
              ))
            )}
          </tbody>
        </table>
      </section>
    </>
  );
}
