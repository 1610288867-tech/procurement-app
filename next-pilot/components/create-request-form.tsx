"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { errorMessageOf, sendWithRenewal } from "@/lib/auth-client";

type CreatedRequest = { id: string; code: string; status: string };

/** 建草稿（最小写操作表单）。无部门账号（如 admin）提交会得到后端 422
 *  NO_DEPARTMENT——这是权限边界的真实演示，不在前端伪装拦截。 */
export function CreateRequestForm({ categories }: { categories: { id: string; name: string }[] }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState("试点写操作验证-测试数据");
  const [reason, setReason] = useState("Next 试点写操作垂直切片验证（测试前缀数据，验证后按 RUNBOOK 清理）。");

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const form = new FormData(e.currentTarget);
    try {
      const res = await sendWithRenewal("/api/v1/requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          category_id: String(form.get("category_id") ?? categories[0]?.id ?? ""),
          title: String(form.get("title") ?? ""),
          reason: String(form.get("reason") ?? ""),
        }),
      });
      if (res.ok) {
        const created = (await res.json()) as CreatedRequest;
        router.push(`/requests/${created.id}`);
        router.refresh();
      } else {
        setError(`创建失败（${res.status}）：${await errorMessageOf(res)}`);
      }
    } catch {
      setError("创建失败：网络中断。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>新建采购申请</h2>
      <p className="desc">提交后进入详情页，用「提交审批」完成写操作切片（幂等键 + 401 续期 + 409/422）。</p>
      <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, marginTop: 10, maxWidth: 520 }}>
        <label>
          标题
          <input name="title" value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={80} style={{ width: "100%" }} />
        </label>
        <label>
          品类
          <select name="category_id" style={{ width: "100%" }}>
            {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label>
          事由
          <textarea name="reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} style={{ width: "100%" }} />
        </label>
        <button type="submit" disabled={busy}>{busy ? "创建中…" : "创建草稿"}</button>
        {error && <p className="error-box">{error}</p>}
      </form>
    </section>
  );
}
