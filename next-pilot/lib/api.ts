import { cookies, headers } from "next/headers";

import type {
  AppBoundariesHttpAuthUserOut as Account,
} from "@/lib/generated/types.gen";

export const BACKEND = process.env.BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

export type FetchResult<T> =
  | { ok: true; data: T; unauthorized: false }
  | { ok: false; status: number; error: string; unauthorized: boolean };

/** 认证职责表（与 docs/底盘评估 的时序图同源）：
 *
 *   谁读 Cookie      → 本文件（RSC）。只能读到 access_token：refresh 的
 *                      Path=/api/v1/auth/refresh 让浏览器永远不会把它发给页面路由。
 *   谁刷新           → 浏览器。refresh cookie 只在浏览器 POST /api/v1/auth/refresh
 *                      时存在，RSC/中间件都拿不到它（这正是 Path 属性的安全价值）。
 *                      见 components/renew-on-401.tsx 与 lib/auth-client.ts。
 *   谁更新响应       → /api/v1 代理路由（getSetCookie() 逐条转发 Set-Cookie）。
 *   谁重放原请求     → 续期成功后的 router.refresh()（RSC 重渲染即重放），
 *                      客户端 fetch 由 sendWithRenewal 重放一次。
 */
export async function serverGet<T>(
  path: string,
  opts: { auth?: boolean } = {},
): Promise<FetchResult<T>> {
  const h = await headers();
  const init: Record<string, string> = { accept: "application/json" };
  if (opts.auth !== false) {
    const cookie = h.get("cookie");
    if (cookie) init.cookie = cookie;
  }
  try {
    const res = await fetch(BACKEND + path, { headers: init, cache: "no-store" });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      // 后端错误体不含令牌（契约保证）；截 200 字用于渲染，不进任何持久日志
      return {
        ok: false,
        status: res.status,
        error: body.slice(0, 200) || String(res.status),
        unauthorized: res.status === 401,
      };
    }
    return { ok: true, data: (await res.json()) as T, unauthorized: false };
  } catch (e) {
    return {
      ok: false,
      status: 0,
      error: "后端不可达（确认 uvicorn 在 8000 端口）：" + String(e).slice(0, 100),
      unauthorized: false,
    };
  }
}

/** 当前账号；401/网络错误一律返回 null（真实判权在 FastAPI）。 */
export async function getAccount(): Promise<Account | null> {
  const res = await serverGet<Account>("/api/v1/auth/me");
  return res.ok ? res.data : null;
}

/** 只判“有没有 access 会话 Cookie”（不猜别的）；真实判权在 FastAPI（401 即未登录/过期）。 */
export async function hasSessionCookie(): Promise<boolean> {
  const c = await cookies();
  return c.has("access_token");
}
