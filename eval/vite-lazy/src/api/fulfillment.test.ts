import { afterEach, describe, expect, it, vi } from "vitest";

import { fulfillmentApi } from "./fulfillment";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("退款请求的幂等键", () => {
  it("把调用方提供的一次动作键放进 Idempotency-Key 请求头", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      json(201, {
        payment: {
          id: "payment-1",
          request_id: "request-1",
          amount_fen: 1_000,
          status: "PAID",
          attempt_no: 1,
          failure_reason: null,
          created_by: "user-1",
          created_at: "2026-11-12T00:00:00Z",
          paid_at: "2026-11-12T00:00:00Z",
          refunded_fen: 200,
        },
        refund_id: "refund-1",
        amount_fen: 200,
        refunded_fen: 200,
        refundable_fen: 800,
        request_status: "PAID",
        request_version: 5,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await fulfillmentApi.refund(
      "payment-1",
      { amount_fen: 200, reason: "部分退货" },
      "refund-action-1",
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/v1/payments/payment-1/refunds");
    expect(new Headers(init.headers).get("Idempotency-Key")).toBe("refund-action-1");
  });
});
