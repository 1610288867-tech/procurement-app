/** ReasonConfirmDialog 的真实浏览器交互测试。
 *
 * 这些行为 node 环境测不出真弹窗：原因必填、提交中禁止关闭与重复提交、
 * 后端报错留在弹窗里、Esc 关闭、焦点自动落位。
 * 用真实 Edge（channel msedge）驱动；render 是并发渲染，
 * **所有 DOM 断言都要等挂载完成**（vi.waitFor），不能查完立刻断言。
 */

import { page, userEvent } from "vitest/browser";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { render } from "vitest-browser-react";

import { ReasonConfirmDialog } from "./ui";

/** 父组件的真实形态：onConfirm 置 pending，请求回来后才关弹窗。 */
function Harness({ gate }: { gate: Promise<void>; }) {
  const [pending, setPending] = useState(false);
  const [open, setOpen] = useState(true);
  return (
    <ReasonConfirmDialog
      open={open}
      onOpenChange={(next) => {
        if (pending && !next) return; // 提交中不允许关
        setOpen(next);
      }}
      title="停用供应商"
      pending={pending}
      onConfirm={() => {
        setPending(true);
        gate.then(() => {
          setPending(false);
          setOpen(false);
        });
      }}
    />
  );
}

describe("ReasonConfirmDialog（浏览器）", () => {
  it("原因必填：没有原因时确认键禁用，输入后解锁", async () => {
    const onConfirm = vi.fn();
    render(
      <ReasonConfirmDialog
        open
        onOpenChange={() => {}}
        title="停用供应商"
        onConfirm={onConfirm}
      />,
    );

    await vi.waitFor(async () => {
      const btn = (await page.getByRole("button", { name: "确认" }).element()) as HTMLButtonElement;
      expect(btn.disabled).toBe(true);
    });

    await page.getByRole("textbox", { name: /原因/ }).fill("资质过期");
    await vi.waitFor(async () => {
      const btn = (await page.getByRole("button", { name: "确认" }).element()) as HTMLButtonElement;
      expect(btn.disabled).toBe(false);
    });
  });

  it("提交中：按钮禁用、Esc 与取消都关不掉；请求回来才关闭", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const onOpenChange = vi.fn();
    render(<Harness gate={gate} />);

    await vi.waitFor(async () => {
      const btn = (await page.getByRole("button", { name: "确认" }).element()) as HTMLButtonElement;
      expect(btn.disabled).toBe(true); // 挂载时原因必空 → 禁用
    });
    await page.getByRole("textbox", { name: /原因/ }).fill("审计原因");
    await page.getByRole("button", { name: "确认" }).click();

    // 进入提交中：确认键变文案并禁用，取消也禁用
    await vi.waitFor(async () => {
      const submitting = (await page.getByRole("button", { name: "提交中…" }).element()) as HTMLButtonElement;
      expect(submitting.disabled).toBe(true);
    });
    await vi.waitFor(async () => {
      const cancel = (await page.getByRole("button", { name: "取消" }).element()) as HTMLButtonElement;
      expect(cancel.disabled).toBe(true);
    });

    // Esc 的关闭请求被吞掉：标题仍在、onOpenChange 没收到 false
    await userEvent.keyboard("{Escape}");
    await vi.waitFor(async () => {
      expect(await page.getByText("停用供应商").element()).toBeTruthy();
      expect(onOpenChange).not.toHaveBeenCalledWith(false);
    });

    // 请求返回：弹窗关闭
    release();
    await vi.waitFor(() => {
      // .element() 是同步方法：元素不在时**同步抛错**，用 try/catch 判定"已不在"
      let gone = true;
      try { void page.getByText("停用供应商").element(); gone = false; } catch { /* 已不在 */ }
      expect(gone).toBe(true);
    });
  });

  it("后端报错留在弹窗里（role=alert），弹窗不自动关闭", async () => {
    render(
      <ReasonConfirmDialog
        open
        onOpenChange={() => {}}
        title="停用供应商"
        error="该供应商仍有未完结订单（409）"
        onConfirm={() => {}}
      />,
    );

    await vi.waitFor(() => {
      const alert = document.querySelector('[role="alert"]');
      expect(alert?.textContent).toContain("未完结订单");
    });
    expect(await page.getByText("停用供应商").element()).toBeTruthy();
  });

  it("非提交中按 Esc 会请求关闭（Radix 语义）", async () => {
    const onOpenChange = vi.fn();
    render(
      <ReasonConfirmDialog
        open
        onOpenChange={onOpenChange}
        title="停用供应商"
        onConfirm={() => {}}
      />,
    );

    // 等弹窗挂载完（焦点进 textarea）再按 Esc
    await vi.waitFor(() => {
      expect(document.activeElement?.tagName).toBe("TEXTAREA");
    });
    await userEvent.keyboard("{Escape}");
    await vi.waitFor(() => {
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });
  });

  it("打开后焦点自动落在原因输入框", async () => {
    render(
      <ReasonConfirmDialog
        open
        onOpenChange={() => {}}
        title="停用供应商"
        onConfirm={() => {}}
      />,
    );

    await vi.waitFor(() => {
      expect(document.activeElement?.tagName).toBe("TEXTAREA");
    });
  });
});
