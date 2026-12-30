/** 预算看板年度筛选（2B.5 / #22，2026-12-22，浏览器）。
 *
 * 种子了两个年度的预算时：默认只合计**当前业务年度**（Asia/Shanghai 口径，
 * 与后端 `resolve_budget_year` 一致），合计不再翻倍；
 * 切到其他年度或「全部年度」时合计跟着筛选走。
 *
 * 两个年度的金额刻意取互不相同的数（12,345 / 65,432 / 合计 77,777）：
 * 合计卡与表格行会渲染同一个数两次（总额 + 可用），
 * 金额撞车会让 getByText 严格模式分不清是"合计对了"还是"行还在"。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { describe, expect, it, vi } from "vitest";

import { FeedbackProvider } from "../../components/Feedback";
import BudgetBoard from "./BudgetBoard";

const CURRENT_YEAR = Number(
  new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Shanghai", year: "numeric" }).format(
    new Date(),
  ),
);
const PREVIOUS_YEAR = CURRENT_YEAR - 1;

const CURRENT_TOTAL_FEN = 1_234_500; // ¥12,345.00
const PREVIOUS_TOTAL_FEN = 6_543_200; // ¥65,432.00
// 「全部年度」合计 = 1_234_500 + 6_543_200 = ¥77,777.00（断言里写的是格式化后的字面量）

vi.mock("../../api/hooks/useCatalog", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/hooks/useCatalog")>();
  return {
    ...actual,
    useBoardBudgets: () => ({
      data: [
        budgetRow({ id: "b-current", year: CURRENT_YEAR, total: CURRENT_TOTAL_FEN }),
        budgetRow({ id: "b-previous", year: PREVIOUS_YEAR, total: PREVIOUS_TOTAL_FEN }),
      ],
      isPending: false,
      isError: false,
      error: null,
    }),
    useBudgetTransactions: () => ({
      data: [],
      isPending: false,
      isError: false,
      error: null,
    }),
  };
});

function budgetRow(partial: { id: string; year: number; total: number }) {
  return {
    id: partial.id,
    department_id: "d1",
    department_name: "行政部",
    category_id: "c1",
    category_name: "办公用品",
    year: partial.year,
    version: 1,
    amount_total_fen: partial.total,
    amount_reserved_fen: 0,
    amount_spent_fen: 0,
  };
}

function Harness() {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <FeedbackProvider>
          <BudgetBoard />
        </FeedbackProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("预算看板年度筛选（浏览器）", () => {
  it("默认只合计当前业务年度：两年种子时合计不翻倍，并提示还有其他年度", async () => {
    render(<Harness />);
    await expect.element(page.getByText("办公用品")).toBeInTheDocument();

    // 当前年度的总额 12,345 进合计；上一年的 65,432 不进（合计卡与表格行都不出现）
    await expect
      .element(page.getByText("¥12,345.00").first())
      .toBeInTheDocument();
    await expect.element(page.getByText("¥65,432.00")).not.toBeInTheDocument();
    await expect
      .element(page.getByText(new RegExp(`当前合计只含 ${CURRENT_YEAR} 年`)))
      .toBeInTheDocument();
  });

  it("切到「全部年度」合计把两行都算进来", async () => {
    render(<Harness />);
    await expect.element(page.getByText("办公用品")).toBeInTheDocument();

    await page.getByLabelText("预算年度筛选").selectOptions("all");

    await expect
      .element(page.getByText("¥77,777.00").first())
      .toBeInTheDocument();
    // 全量视图下两个年度的行都在
    await expect.element(page.getByText("¥65,432.00").first()).toBeInTheDocument();
  });

  it("切到上一年度只合计那一行", async () => {
    render(<Harness />);
    await expect.element(page.getByText("办公用品")).toBeInTheDocument();

    await page.getByLabelText("预算年度筛选").selectOptions(String(PREVIOUS_YEAR));

    await expect
      .element(page.getByText("¥65,432.00").first())
      .toBeInTheDocument();
    await expect.element(page.getByText("¥12,345.00")).not.toBeInTheDocument();
  });
});
