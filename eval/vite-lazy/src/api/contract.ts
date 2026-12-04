/** 把 hey-api 生成的客户端绑定到现有传输层。
 *
 * src/api/generated 是 OpenAPI 契约生成的 sdk 与类型；但它自带的 fetch 客户端
 * 不懂这个项目的横向语义：httpOnly Cookie、401 → 静默续期 → 重放、幂等键头。
 * 这些只活在 client.ts 里。所以这里不换架构，只换**底层 fetch**：
 * client.setConfig 把生成客户端的请求全部转发给 sendWithRenewal ——
 * 契约类型由 CI 漂移检查盯着，运行时行为与手写 api 同一条路。
 *
 * 两个实现事实（都实测踩过）：
 * 1. 运行时**总是**先 `new Request(url, init)` 再单参调用 fetch ——
 *    所以 baseUrl 必须是绝对地址（相对 URL 连 Request 都构造不出来），
 *    适配层再把 origin 剥掉，交给同源的 sendWithRenewal。
 * 2. Request 的 body 已经是流。直接转发会在浏览器 fetch 上触发
 *    "duplex option is required"；JSON 体读回文本再走 send() 最稳。
 *    multipart 上传不经过这里 —— 进度条需求让它留在 client.ts 的 XHR 路径。
 *
 * 业务模块改用生成 sdk 前，先 import 本文件一次（副作用即完成绑定）。
 */
import { sendWithRenewal } from "./client";
import { client } from "./generated/client.gen";

/** Request 需要绝对 URL；浏览器里用当前 origin，测试 / SSR 环境退到 localhost。 */
const ORIGIN: string =
  typeof window !== "undefined" ? window.location.origin : "http://localhost";

/** 生成的 URL 可能带 origin；同源部署剥到 path + query。 */
function toPath(raw: string): string {
  return /^https?:\/\//i.test(raw) ? new URL(raw).pathname + new URL(raw).search : raw;
}

/** 把 hey-api 构造好的 Request 反解成 send() 能吃的 RequestInit。 */
async function toInit(request: Request): Promise<RequestInit> {
  const body = request.body === null ? undefined : await request.clone().text();
  return { method: request.method, headers: request.headers, body };
}

async function generatedFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const request = input instanceof Request ? input : new Request(input, init);
  return sendWithRenewal(toPath(request.url), await toInit(request));
}

let boundOnce = false;

/** 幂等：多次 import / 多处调用只绑定一次。 */
export function bindGeneratedClient(): void {
  if (boundOnce) return;
  client.setConfig({ baseUrl: ORIGIN, fetch: generatedFetch });
  boundOnce = true;
}

bindGeneratedClient();
