/** D8 键轮换判定的口径测试（2B.7 / #24，2026-12-22）。
 *
 * 这条判定就是拍板那句话的实现：只有**确定性拒绝**换键；
 * 超时/网络中断/5xx/429 绝不换 —— 服务端可能已经执行，
 * 重试必须同键重放，换了键就等于放弃幂等保护。
 */
import { describe, expect, it } from "vitest";

import { ApiError } from "../api/client";
import { shouldRotateIdempotencyKey } from "./idempotency";

describe("shouldRotateIdempotencyKey", () => {
  it("确定性拒绝（4xx，除 429）换键", () => {
    expect(shouldRotateIdempotencyKey(new ApiError("改了主意", 409, "CONFLICT"))).toBe(true);
    expect(shouldRotateIdempotencyKey(new ApiError("参数错", 422))).toBe(true);
    expect(shouldRotateIdempotencyKey(new ApiError("没登录", 401))).toBe(true);
    expect(shouldRotateIdempotencyKey(new ApiError("没权限", 403))).toBe(true);
    expect(shouldRotateIdempotencyKey(new ApiError("不存在", 404))).toBe(true);
  });

  it("429 与 5xx、网络中断不换（服务端可能已执行，重试须同键重放）", () => {
    expect(shouldRotateIdempotencyKey(new ApiError("限流", 429))).toBe(false);
    expect(shouldRotateIdempotencyKey(new ApiError("后端炸了", 500))).toBe(false);
    expect(shouldRotateIdempotencyKey(new ApiError("网关炸了", 502))).toBe(false);
    expect(shouldRotateIdempotencyKey(new ApiError("网络中断", 0))).toBe(false);
  });

  it("非 ApiError（未知异常）保守起见不换", () => {
    expect(shouldRotateIdempotencyKey(new Error("随便什么"))).toBe(false);
    expect(shouldRotateIdempotencyKey(undefined)).toBe(false);
  });
});
