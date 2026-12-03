/** 列表工具栏 + 分页 + 空状态的组合行为测试（真实浏览器）。
 *
 * 组合方式与各列表页一致（搜索变更 → 页码重置为 1）。
 * 覆盖验收清单：搜索无结果、页码重置、键盘可达。
 */

import { page, userEvent } from "vitest/browser";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { render } from "vitest-browser-react";

import { Pagination } from "./Pagination";
import { EmptyState, ListToolbar } from "./ui";

const ROWS = ["打印机", "投影仪", "白板"];

/** 与各列表页相同的接线：搜索变化把页码拉回第 1 页。 */
function ListHarness() {
  const [search, setSearch] = useState("");
  const [pageNo, setPageNo] = useState(1);
  const filtered = ROWS.filter((r) => r.includes(search.trim()));
  const pageSize = 2;
  const visible = filtered.slice((pageNo - 1) * pageSize, pageNo * pageSize);
  return (
    <section>
      <ListToolbar
        searchValue={search}
        onSearchChange={(value) => {
          setSearch(value);
          setPageNo(1); // 搜索变化 → 页码重置
        }}
        searchPlaceholder="搜索物品"
        resultInfo={"共 " + filtered.length + " 条"}
      />
      {visible.length === 0 ? (
        <EmptyState>没有匹配的结果，换个关键词试试</EmptyState>
      ) : (
        <ul>
          {visible.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      <Pagination page={pageNo} pageSize={pageSize} total={filtered.length} onChange={setPageNo} unit="条" />
    </section>
  );
}

describe("ListToolbar + Pagination（浏览器）", () => {
  it("翻到第 2 页后再搜索，页码重置回第 1 页", async () => {
    render(<ListHarness />);
    await vi.waitFor(async () => {
      expect(await page.getByText("打印机").element()).toBeTruthy();
    });

    // 3 行 × 每页 2 行 = 2 页；先翻到第 2 页
    await page.getByRole("button", { name: "下一页" }).click();
    await vi.waitFor(async () => {
      expect(await page.getByText("第 2 / 2 页").element()).toBeTruthy();
    });

    // 搜索 → 页码重置：若停在第 2 页，唯一命中"投影仪"的
    // 第 1 页切片会是空态 —— 它可见本身就证明页码回到了 1。
    // 只剩 1 页时分页条按设计收起（无"第 x / y 页"）。
    await page.getByRole("searchbox", { name: "搜索" }).fill("投影");
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("投影仪");
      expect(document.body.textContent).toContain("共 1 条");
    });
    await vi.waitFor(() => {
      let gone = true;
      try { void page.getByText("第 2 / 2 页").element(); gone = false; } catch { /* 已不在 */ }
      expect(gone).toBe(true);
    });
  });

  it("搜索无结果：显示空态与“共 0 条”", async () => {
    render(<ListHarness />);
    await vi.waitFor(async () => {
      expect(await page.getByText("打印机").element()).toBeTruthy();
    });

    await page.getByRole("searchbox", { name: "搜索" }).fill("不存在的物品");
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("没有匹配的结果");
      expect(document.body.textContent).toContain("共 0 条");
    });
  });

  it("键盘可达：第一个 Tab 落在搜索框，输入即过滤", async () => {
    render(<ListHarness />);
    await vi.waitFor(async () => {
      expect(await page.getByText("打印机").element()).toBeTruthy();
    });

    await userEvent.keyboard("{Tab}");
    await vi.waitFor(() => {
      const active = document.activeElement as HTMLInputElement | null;
      expect(active?.getAttribute("aria-label")).toBe("搜索");
    });

    await userEvent.keyboard("白板");
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("白板");
      expect(document.body.textContent).toContain("共 1 条");
    });
  });
});
