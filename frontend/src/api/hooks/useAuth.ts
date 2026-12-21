/** 登录态相关的 hooks（M3）。
 *
 * 令牌全在 httpOnly Cookie 里，**前端拿不到也存不了** ——
 * 所以"我登录了吗"这个问题唯一的答案就是问后端 `GET /api/v1/auth/me`。
 * TanStack Query 顺手把答案缓存住，页面之间切换不用每次都问。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type Account } from "../client";

const ME = ["auth", "me"] as const;

export function useMe() {
  return useQuery({
    queryKey: ME,
    queryFn: api.me,
    // 401 是"没登录"，不是"网络抖动"，重试没有意义
    retry: false,
    // 一分钟内不重复问；刚登录时我们会直接写缓存，不会读到旧值
    staleTime: 60_000,
  });
}

export function useLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.login,
    // 先整库清空再写 ME：缓存的 key 里不含用户（["requests", …]），
    // 静默过期后**换一个账号**登录时，不清就会在 staleTime 内先渲染
    // 上一个账号的数据（logout 才清是不够的 —— 过期自动跳登录那条路不经过它）。
    onSuccess: (account: Account) => {
      client.clear();
      client.setQueryData(ME, account);
    },
  });
}

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    // 不能只删 /me：业务列表的缓存 key 里不含用户（["requests", ...] 之类），
    // 换账号登录会先闪一眼上一个人的待办与申请。整库清空最省事也最安全。
    onSuccess: () => client.clear(),
  });
}
