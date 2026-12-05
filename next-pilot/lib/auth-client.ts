/** 浏览器侧认证工具：单飞续期 + 401 重放。
 *
 * 与 frontend/src/api/client.ts 的 sendWithRenewal 同一套语义：
 *   - 同一时刻只允许一次 /api/v1/auth/refresh 在飞（并发 401 合并）；
 *   - 只重放一次，续期失败就如实把 401 交给调用方；
 *   - login/refresh/logout 三个路径自己不参与续期（login 的 401 是密码错，
 *     refresh 的 401 说明刷新令牌也没了，logout 无论如何都该结束）。
 *
 * 唯一差异：请求路径就是本应用的 /api/v1/*（由 app/api/v1/[...path]/route.ts
 * 转发 FastAPI），不再经过 Vite 代理。
 */

/** 续期成功后广播的事件名：RSC 头部同步器（AuthRefreshSync）监听它刷新布局账号区。 */
export const AUTH_RENEWED_EVENT = "auth-renewed";

const AUTH_PATHS = new Set([
  "/api/v1/auth/login",
  "/api/v1/auth/refresh",
  "/api/v1/auth/logout",
]);

let refreshing: Promise<boolean> | null = null;

/** 换一张新的 access 令牌。失败一律返回 false，让调用方看到原本的 401。 */
export function refreshOnce(): Promise<boolean> {
  if (!refreshing) {
    const started = (async () => {
      try {
        const res = await fetch("/api/v1/auth/refresh", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
        });
        if (res.ok && typeof window !== "undefined") {
          // 客户端续期成功 → 通知 RSC 头部同步（没有这一步，账号区停留在旧渲染）
          window.dispatchEvent(new Event(AUTH_RENEWED_EVENT));
        }
        return res.ok;
      } catch {
        return false;
      }
    })();
    refreshing = started;
    void started.finally(() => {
      if (refreshing === started) refreshing = null;
    });
  }
  return refreshing;
}

/** 发一次请求并处理 401 → 单飞续期 → 重放一次，返回原始 Response。 */
export async function sendWithRenewal(path: string, init: RequestInit = {}): Promise<Response> {
  const doFetch = () =>
    fetch(path, {
      ...init,
      credentials: "same-origin",
      headers: init.headers,
    });

  let response = await doFetch();
  if (response.status === 401 && !AUTH_PATHS.has(path)) {
    if (await refreshOnce()) {
      response = await doFetch();
    }
  }
  return response;
}

/** 请求失败的统一错误形状（与后端错误体约定一致）。 */
export type ApiErrorBody = {
  error?: { code?: string; message?: string; request_id?: string };
};

/** 从 Response 解出错误消息；5xx 空体视为“后端不可达”。 */
export async function errorMessageOf(response: Response): Promise<string> {
  const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
  const unreachable = !body.error && [500, 502, 503, 504].includes(response.status);
  return (
    body.error?.message ??
    (unreachable
      ? `请求失败：${response.status} —— 后端可能没启动（确认 uvicorn 在 8000 端口）`
      : `请求失败：${response.status}`)
  );
}
