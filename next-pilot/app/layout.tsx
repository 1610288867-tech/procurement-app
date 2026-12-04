import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

// Metadata：根布局统一定义，子页可覆盖（见 suppliers/page.tsx）。
export const metadata: Metadata = {
  title: { default: "采企业采购审批 · Next 试点", template: "%s · Next 试点" },
  description: "Next.js App Router 受控试点：工作台与合格供应商列表，数据直读 FastAPI。",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>
        <header>
          <strong>采企业采购审批</strong>
          <span className="muted" style={{ color: "rgba(247,250,248,.7)", fontSize: 12 }}>Next.js 受控试点</span>
          <Link href="/">工作台</Link>
          <Link href="/suppliers">合格供应商</Link>
          <Link href="/login">登录</Link>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
