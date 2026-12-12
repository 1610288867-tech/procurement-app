/** 履约定标弹窗与已付款提示的条件显示（I-02 / I-05）。

用挂载的组件测真实交互；HTTP 层由后端 422/状态机守卫，前端只保证
理由始终绑定当前弹窗供应商、不提前替后端拒绝非最低价。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "vitest-browser-react";
import { page } from "vitest/browser";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ReactNode } from "react";

import type { Compare, MatchResult, Quotation } from "../api/fulfillment";
import { ComparePanel, MatchPanel } from "./Fulfillment";

const mocks = vi.hoisted(() => ({
  award: vi.fn(),
  add: vi.fn(),
  compareData: null as unknown,
  matchData: null as unknown,
}));

vi.mock("../api/hooks/useFulfillment", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/hooks/useFulfillment")>();
  return {
    ...actual,
    useAddQuotation: () => ({
      isPending: false,
      isError: false,
      mutate: mocks.add,
    }),
    useCompare: () => ({
      isPending: false,
      isError: false,
      data: mocks.compareData as Compare,
    }),
    useAward: () => ({ isPending: false, isError: false, mutate: mocks.award }),
    useMatch: () => ({
      isPending: false,
      isError: false,
      data: mocks.matchData as MatchResult,
    }),
  };
});

vi.mock("../api/hooks/useCatalog", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/hooks/useCatalog")>();
  return {
    ...actual,
    useSuppliers: () => ({
      data: [
        { id: "supplier-a", name: "供应商A" },
        { id: "supplier-b", name: "供应商B" },
      ],
      isPending: false,
      isError: false,
    }),
  };
});

const REQUEST_ID = "10000000-0000-4000-8000-000000000001";
const VERSION = 4;

function quotation(partial: {
  id: string;
  supplier_id: string;
  supplier_name: string;
  amount_fen: number;
}): Quotation {
  return {
    amount_fen: partial.amount_fen,
    attachment_id: null,
    created_at: "2026-12-12T10:00:00Z",
    created_by: "00000000-0000-4000-8000-000000000000",
    currency: "CNY",
    id: partial.id,
    request_id: REQUEST_ID,
    selection_reason: null,
    status: "SUBMITTED",
    supplier_id: partial.supplier_id,
    supplier_name: partial.supplier_name,
    valid_until: null,
  };
}

const COMPARE = {
  min_quotations: 0,
  problems: [],
  quotations: [
    quotation({ id: "quote-a", supplier_id: "supplier-a", supplier_name: "供应商A", amount_fen: 9_000 }),
    quotation({ id: "quote-b", supplier_id: "supplier-b", supplier_name: "供应商B", amount_fen: 12_000 }),
  ],
  request: {
    id: REQUEST_ID,
    code: "PR-2026-TEST",
    title: "定标弹窗测试",
    status: "SOURCING",
    version: VERSION,
    amount_total_fen: 20_000,
  },
  threshold_fen: 0,
} as unknown as Compare;

function matchFixture(status: "INVOICED" | "PAID"): MatchResult {
  return {
    all_suppliers_match: true,
    invoice_count: 1,
    invoice_total_fen: 9_000,
    invoices: [],
    issues: [],
    order: {
      amount_fen: 9_000,
      id: "order-1",
      line_count: 1,
      order_no: "PO-1",
      ordered_qty: 1,
      supplier_id: "supplier-a",
    },
    passed: true,
    receipt: { accepted_qty: 1, receipt_exists: true, receipt_id: "receipt-1" },
    request: {
      code: "PR-2026-TEST",
      id: REQUEST_ID,
      request_amount_fen: 20_000,
      status,
      title: "定标弹窗测试",
      version: VERSION,
    },
  };
}

function Harness({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      {children}
    </QueryClientProvider>
  );
}

beforeEach(() => {
  mocks.compareData = COMPARE;
  mocks.award.mockClear();
  mocks.add.mockClear();
});

describe("定标理由绑定（I-02）", () => {
  it("弹窗绑定行供应商，理由只发给这一行", async () => {
    render(
      <Harness>
        <ComparePanel requestId={REQUEST_ID} version={VERSION} canAward />
      </Harness>,
    );
    await expect
      .element(page.getByRole("cell", { name: "供应商A" }))
      .toBeInTheDocument();

    await page
      .getByRole("row", { name: /供应商A/ })
      .getByRole("button", { name: "定标" })
      .click();
    const dialog = page.getByRole("dialog");
    await expect.element(dialog.getByText("supplier-a")).toBeInTheDocument();
    await dialog
      .getByRole("textbox", { name: "定标理由" })
      .fill("A 交付周期与质保更符合需求");
    await dialog.getByRole("button", { name: "确认定标" }).click();

    await vi.waitFor(() => expect(mocks.award).toHaveBeenCalledTimes(1));
    const body = mocks.award.mock.calls[0]?.[0];
    expect(body).toMatchObject({
      supplier_id: "supplier-a",
      version: VERSION,
      selection_reason: "A 交付周期与质保更符合需求",
    });
  });

  it("取消 A 后打开 B，不会把 A 的理由发给 B", async () => {
    render(
      <Harness>
        <ComparePanel requestId={REQUEST_ID} version={VERSION} canAward />
      </Harness>,
    );
    await expect
      .element(page.getByRole("cell", { name: "供应商A" }))
      .toBeInTheDocument();

    await page
      .getByRole("row", { name: /供应商A/ })
      .getByRole("button", { name: "定标" })
      .click();
    await page
      .getByRole("dialog")
      .getByRole("textbox", { name: "定标理由" })
      .fill("A 的理由");
    await page.getByRole("button", { name: "取消" }).click();

    await page
      .getByRole("row", { name: /供应商B/ })
      .getByRole("button", { name: "定标" })
      .click();
    await page
      .getByRole("dialog")
      .getByRole("textbox", { name: "定标理由" })
      .fill("B 售后响应更快");
    await page.getByRole("button", { name: "确认定标" }).click();

    await vi.waitFor(() => expect(mocks.award).toHaveBeenCalledTimes(1));
    const body = mocks.award.mock.calls[0]?.[0];
    expect(body).toMatchObject({
      supplier_id: "supplier-b",
      selection_reason: "B 售后响应更快",
    });
    expect(body.selection_reason).not.toContain("A 的理由");
  });

  it("非最低价允许空理由提交，让后端保留 422 判定", async () => {
    render(
      <Harness>
        <ComparePanel requestId={REQUEST_ID} version={VERSION} canAward />
      </Harness>,
    );
    await expect
      .element(page.getByRole("cell", { name: "供应商B" }))
      .toBeInTheDocument();

    await page
      .getByRole("row", { name: /供应商B/ })
      .getByRole("button", { name: "定标" })
      .click();
    await expect
      .element(page.getByRole("button", { name: "确认定标" }))
      .toBeEnabled();
    await page.getByRole("button", { name: "确认定标" }).click();

    await vi.waitFor(() => expect(mocks.award).toHaveBeenCalledTimes(1));
    expect(mocks.award.mock.calls[0]?.[0]).toMatchObject({
      supplier_id: "supplier-b",
      selection_reason: null,
    });
  });
});

describe("已付款提示条件显示（I-05）", () => {
  it("INVOICED 且匹配通过时提示可以执行付款", async () => {
    mocks.matchData = matchFixture("INVOICED");
    render(
      <Harness>
        <MatchPanel
          requestId={REQUEST_ID}
          version={VERSION}
          canPay
          status="INVOICED"
        />
      </Harness>,
    );
    await expect
      .element(page.getByText(/可以执行付款/))
      .toBeInTheDocument();
  });

  it("PAID 且匹配通过时不再提示可以执行付款", async () => {
    mocks.matchData = matchFixture("PAID");
    render(
      <Harness>
        <MatchPanel
          requestId={REQUEST_ID}
          version={VERSION}
          canPay
          status="PAID"
        />
      </Harness>,
    );
    await expect
      .element(page.getByText("三单匹配"))
      .toBeInTheDocument();
    expect(document.body.textContent).not.toContain("可以执行付款");
  });
});
