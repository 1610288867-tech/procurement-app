import { cookies, headers } from "next/headers";

// FastAPI 是唯一权威：权限、业务写入与事务都在 8000。试点页只做服务端直连读取，
// 不为读接口建任何转发层；唯一的例外是登录 POST（见 app/api/auth/login/route.ts，
// 因为浏览器 Cookie 必须由应用域下发）。
export const BACKEND = process.env.BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

export type FetchResult<T> = { ok: true; data: T } | { ok: false; status: number; error: string };

/** 服务端直读 FastAPI：cache no-store（数据权威在后端，试点不做缓存策略）。 */
export async function serverGet<T>(path: string, opts: { auth?: boolean } = {}): Promise<FetchResult<T>> {
  const h = await headers();
  const init: Record<string, string> = { accept: "application/json" };
  if (opts.auth) {
    const cookie = h.get("cookie");
    if (cookie) init.cookie = cookie;
  }
  try {
    const res = await fetch(BACKEND + path, { headers: init, cache: "no-store" });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      return { ok: false, status: res.status, error: body.slice(0, 160) || String(res.status) };
    }
    return { ok: true, data: (await res.json()) as T };
  } catch (e) {
    return { ok: false, status: 0, error: "后端不可达（确认 uvicorn 在 8000 端口）：" + String(e).slice(0, 100) };
  }
}

/** 只判“有没有会话 Cookie”（不猜 Cookie 名）；真实判权在 FastAPI（401 即未登录/过期）。 */
export async function hasSessionCookie(): Promise<boolean> {
  const h = await headers();
  return h.has("cookie");
}
