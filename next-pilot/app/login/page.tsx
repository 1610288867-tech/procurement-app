"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

// 登录是唯一的客户端交互：POST 到本应用域的 /api/auth/login（route handler
// 原样转发 FastAPI 的 Set-Cookie），成功后浏览器拿到与 Vite 版同一份会话 Cookie。
export default function LoginPage() {
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true); setError("");
    const form = new FormData(e.currentTarget);
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ username: String(form.get("username") ?? ""), password: String(form.get("password") ?? "") }),
    });
    setBusy(false);
    if (res.ok) { router.push("/"); router.refresh(); }
    else setError("登录失败（" + res.status + "）：核对演示账号或稍后再试。");
  }

  return (
    <section className="card" style={{ maxWidth: 420, margin: "0 auto" }}>
      <h2>登录</h2>
      <p className="desc">演示账号 admin / Dev-Passw0rd!（本地合成数据）。</p>
      <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, marginTop: 10 }}>
        <input name="username" placeholder="用户名，例如 admin" autoComplete="username" required />
        <input name="password" type="password" placeholder="密码" autoComplete="current-password" required />
        <button type="submit" disabled={busy}>{busy ? "登录中…" : "登录"}</button>
        {error && <p className="error-box">{error}</p>}
      </form>
    </section>
  );
}
