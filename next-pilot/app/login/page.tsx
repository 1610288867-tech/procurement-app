"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

// 登录：POST /api/v1/auth/login 经统一代理转发 FastAPI。
// 登录成功时 FastAPI 下发两条 Set-Cookie（access path=/ + refresh path=/api/v1/auth/refresh），
// 代理用 headers.getSetCookie() 逐条转发，属性原样保留。
export default function LoginPage() {
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true); setError("");
    const form = new FormData(e.currentTarget);
    const res = await fetch("/api/v1/auth/login", {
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
