"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

import { AUTH_RENEWED_EVENT } from "@/lib/auth-client";

/** 客户端路径续期成功后的 RSC 头部同步。
 *
 * 背景（2026-12-04 矩阵发现）：sendWithRenewal 在客户端静默续期后，数据请求
 * 全部重放成功，但 RSC 头部是旧渲染——账号区停留在「登录」，登出按钮不可见。
 * RSC（布局）无法监听客户端事件，所以这里放一个极小的客户端同步器：
 * auth-client 续期成功 → dispatch AUTH_RENEWED_EVENT → 本组件 router.refresh()
 * 让布局（含账号区）带着新 access 重渲染。
 */
export function AuthRefreshSync() {
  const router = useRouter();
  useEffect(() => {
    const onRenewed = () => {
      router.refresh();
    };
    window.addEventListener(AUTH_RENEWED_EVENT, onRenewed);
    return () => window.removeEventListener(AUTH_RENEWED_EVENT, onRenewed);
  }, [router]);
  return null;
}
