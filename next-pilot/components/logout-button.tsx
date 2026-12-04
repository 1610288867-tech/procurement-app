"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** 登出：POST /api/v1/auth/logout 经代理转发，FastAPI 删两张 Cookie
 *  （access path=/ 与 refresh path=/api/v1/auth/refresh 的删除头都会经
 *  getSetCookie() 原样回传浏览器）。成功后回到登录页并刷新 RSC。 */
export function LogoutButton() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  async function onLogout() {
    setBusy(true);
    try {
      await fetch("/api/v1/auth/logout", { method: "POST", credentials: "same-origin" });
    } catch {
      // 网络失败也照样清本地状态回到登录页：登出不允许被网络错误卡住
    }
    setBusy(false);
    router.replace("/login");
    router.refresh();
  }

  return (
    <button className="linkbtn" onClick={onLogout} disabled={busy}>
      {busy ? "登出中…" : "登出"}
    </button>
  );
}
