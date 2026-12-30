/** 全局 409 版本冲突处理（2B.6 / #23，2026-12-22）。
 *
 * 两个标签页编辑同一草稿：后提交者拿到 409 CONFLICT 后，
 * 全局层失效查询（页面数据自动刷新）并亮"请重试"提示；
 * 幂等键冲突（IDEMPOTENCY_KEY_MISMATCH）不属于"数据旧了"，不触发。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { describe, expect, it } from "vitest";

import { ApiError } from "./api/client";
import { ConflictToastBridge, isVersionConflict } from "./App";
import { FeedbackProvider } from "./components/Feedback";

describe("isVersionConflict", () => {
  it("只认 409 + CONFLICT（乐观锁版本过期 / 状态已变化）", () => {
    expect(isVersionConflict(new ApiError("版本已过期", 409, "CONFLICT"))).toBe(true);
  });

  it("幂等键冲突不是版本冲突（该换键，不该刷页面）", () => {
    expect(
      isVersionConflict(
        new ApiError("同一个 Idempotency-Key 被用于不同的请求内容", 409, "IDEMPOTENCY_KEY_MISMATCH"),
      ),
    ).toBe(false);
  });

  it("其他错误都不是", () => {
    expect(isVersionConflict(new ApiError("参数错", 422))).toBe(false);
    expect(isVersionConflict(new ApiError("限流", 429))).toBe(false);
    expect(isVersionConflict(new ApiError("网络中断", 0))).toBe(false);
    expect(isVersionConflict(new Error("随便什么"))).toBe(false);
  });
});

describe("ConflictToastBridge", () => {
  it("收到版本冲突事件时亮提示（表单状态由页面自己保留）", async () => {
    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <FeedbackProvider>
          <ConflictToastBridge />
        </FeedbackProvider>
      </QueryClientProvider>,
    );

    // 等一拍再派发：useEffect 的监听器挂载晚于 render 返回；
    // 事件是发完即逝的，早于监听就永远错过。
    await new Promise((resolve) => setTimeout(resolve, 100));
    window.dispatchEvent(new CustomEvent("procurement:version-conflict"));

    await expect
      .element(page.getByText(/数据刚被他人更新：页面数据已自动刷新/))
      .toBeVisible();
    // 查询失效由全局处理器直接调模块内的 queryClient（不经过测试挂的实例），
    // 这条用例只验用户可见行为（提示）；失效逻辑在 handleGlobalConflict 里。
  });
});
