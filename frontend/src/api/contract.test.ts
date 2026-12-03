/** 生成契约路径的静默续期测试。
 *
 * contract.ts 把 hey-api 生成的 sdk 绑到 client.ts 的传输层；
 * 这里证明**生成的函数**同样享受 401 → 续期 → 重放，而不是只有手写 api 有。
 * 测法与 client.test.ts 相同：替换全局 fetch，断言真实的调用序列。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { bindGeneratedClient } from "./contract";
import { listSuppliersApiV1SuppliersGet } from "./generated/sdk.gen";

const REFRESH_PATH = "/api/v1/auth/refresh";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const UNAUTHORIZED = { error: { code: "UNAUTHORIZED", message: "未登录或登录已过期" } };

let fetchMock: ReturnType<typeof vi.fn>;

function calledPaths(): string[] {
  return fetchMock.mock.calls.map((call) => String(call[0]));
}

beforeEach(() => {
  bindGeneratedClient();
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("生成契约路径的静默续期", () => {
  it("生成的 sdk 收到 401 时先换令牌，再把原请求重放一次", async () => {
    fetchMock
      .mockResolvedValueOnce(json(401, UNAUTHORIZED)) // 原请求：令牌过期
      .mockResolvedValueOnce(json(200, { id: "u1" })) // 续期成功
      .mockResolvedValueOnce(json(200, [{ id: "s1" }])); // 重放

    const result = await listSuppliersApiV1SuppliersGet();

    expect(result.data).toEqual([{ id: "s1" }]);
    expect(result.error).toBeUndefined();
    expect(calledPaths()).toEqual([
      "/api/v1/suppliers",
      REFRESH_PATH,
      "/api/v1/suppliers",
    ]);
  });

  it("幂等键等自定义头原样穿过生成路径到达传输层", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { id: "r1", status: "IN_APPROVAL" }));

    await listSuppliersApiV1SuppliersGet({
      headers: { "Idempotency-Key": "contract-test-key" },
    });

    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    const headers = new Headers(init.headers);
    expect(headers.get("Idempotency-Key")).toBe("contract-test-key");
  });
});
