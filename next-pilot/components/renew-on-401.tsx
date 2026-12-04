"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { refreshOnce } from "@/lib/auth-client";

/** RSC 遇到 401 时的浏览器侧续期入口。
 *
 * RSC 不能写 Cookie（Server Component 无此能力），而 refresh cookie 又被
 * Path 挡在页面请求之外 —— 所以“续期并重放原请求”只能这样走：
 *   1. 页面分区收到 401，渲染本组件；
 *   2. 本组件触发浏览器 POST /api/v1/auth/refresh（唯一携带 refresh cookie 的请求）；
 *   3. 成功 → router.refresh() 让 RSC 带着新 access cookie 重放原请求；
 *      并发的多个 401 分区共享同一个单飞 refresh；多个 router.refresh()
 *      会被 React 合并成一次重渲染。
 *   4. 失败 → 如实停在“请重新登录”，不假装已登录。
 */
export function RenewOn401() {
  const router = useRouter();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    refreshOnce().then((ok) => {
      if (!alive) return;
      if (ok) router.refresh();
      else setFailed(true);
    });
    return () => {
      alive = false;
    };
  }, [router]);

  if (failed) {
    return (
      <p className="error-box">
        登录状态已过期，自动恢复失败。<Link href="/login">重新登录 →</Link>
      </p>
    );
  }
  return <p className="muted">登录状态已过期，正在自动恢复…</p>;
}
