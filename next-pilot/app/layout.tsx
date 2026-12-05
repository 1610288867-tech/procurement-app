import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

import { AuthRefreshSync } from "@/components/auth-refresh-sync";
import { LogoutButton } from "@/components/logout-button";
import { getAccount } from "@/lib/api";

export const metadata: Metadata = {
  title: { default: "企业采购审批 · Next 试点", template: "%s · Next 试点" },
  description: "Next.js App Router 受控试点：与 Vite 主线同后端、同契约、同口径。",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // 每次导航都会重渲染 layout → 一次 /auth/me 读（这是 RSC 版真实多出的服务端开销，计入成本）
  const account = await getAccount();
  return (
    <html lang="zh-CN">
      <body>
        <AuthRefreshSync />
        <header>
          <strong>企业采购审批</strong>
          <span className="muted" style={{ color: "rgba(247,250,248,.7)", fontSize: 12 }}>Next 受控试点</span>
          <Link href="/">工作台</Link>
          <Link href="/suppliers">合格供应商</Link>
          <Link href="/requests/new">新建申请</Link>
          <Link href="/chat">制度助手</Link>
          <span style={{ marginLeft: "auto" }} />
          {account ? (
            <span className="account">
              {account.full_name || account.username}
              <span style={{ color: "rgba(247,250,248,.7)" }}>（{account.roles.join("/")}）</span>
              <LogoutButton />
            </span>
          ) : (
            <Link href="/login">登录</Link>
          )}
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
