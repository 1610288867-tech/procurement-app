/** 幂等键的生成（M5）。
 *
 * 服务端要求 `Idempotency-Key`：同一个键重复提交**只会执行一次**，
 * 之后每次重放都返回第一次的响应。键由客户端生成，所以"什么时候换一把新的"
 * 是决定性的一件事：
 *
 *   - 一次用户动作（点一次"提交"）= 一把新键；
 *   - **同一个动作的重试必须复用同一把键** —— 网络超时后重试，服务端才认得出
 *     "这是同一件事"。每次请求都新生成一把，就等于没有幂等：重试会变成第二次提交。
 *
 * 所以键在**发起动作之前**生成一次，成功之后才丢弃；用 `lib/idempotency.ts`
 * 的 `newIdempotencyKey()` 产生。
 */
import { useState } from "react";

import { ApiError } from "../api/client";

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** 这次失败该不该把幂等键换掉？（D8 拍板，2026-12-22）
 *
 * 只对**确定性拒绝**换键：服务端明确回答了"这把键 + 这份载荷不会成功"
 * （同键异载荷的 409、422 等 4xx）—— 留着旧键只会一次次撞同一堵墙。
 *
 * 这些情况**绝不换**（服务端可能已经执行，重试必须同键重放）：
 *   - 网络中断 / 超时（`ApiError` status 0）
 *   - 5xx（后端在执行路上挂了，结果未知）
 *   - 429（限流是暂时的，重试同一把键语义不变）
 */
export function shouldRotateIdempotencyKey(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 429
  );
}

/** 给「会改变结果」的动作配一把**会随动作轮换**的幂等键（React hook）。
 *
 * 键在动作发起前生成一次，成功后才轮换；请求失败时保留同一把：
 * 服务端可能已经提交但响应丢失，下一次重试必须让它认成同一件事。
 * 每次渲染/重试都新生成一把则等于没有幂等。
 *
 * 以前这个 hook 只在 Fulfillment.tsx 里有一份本地拷贝，
 * AgentTasks 又自己写了一份 `crypto.randomUUID()`（非安全上下文直接抛）——
 * 两份口径会漂，收拢到这里一处。
 */
export function useIdempotencyKey(): [string, () => void] {
  const [key, setKey] = useState(() => newIdempotencyKey());
  return [key, () => setKey(newIdempotencyKey())];
}
