/** 主数据相关的查询 hooks。
 *
 * 用 TanStack Query 包一层，把"请求状态 + 缓存 + 失效"都交给它：
 * 写操作成功后 invalidateQueries 会自动重拉，**永远不用手写"刷新列表"**。
 *
 * 公开列表与管理员列表用不同的 key —— 管理员列表含已停用项，
 * 写操作要同时让两边都失效。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type ApprovalPolicy } from "../client";

const SUPPLIERS = ["suppliers"] as const;
const ADMIN_SUPPLIERS = ["admin", "suppliers"] as const;
const DEPARTMENTS = ["departments"] as const;
const CATEGORIES = ["categories"] as const;
const ADMIN_CATEGORIES = ["admin", "categories"] as const;
const BUDGETS = ["admin", "budgets"] as const;
const BOARD_BUDGETS = ["budgets"] as const;
const BUDGET_TRANSACTIONS = ["budgets", "transactions"] as const;

// ------------------------------------------------------------------ 查询

export function useSuppliers() {
  return useQuery({ queryKey: SUPPLIERS, queryFn: api.listSuppliers });
}

export function useAdminSuppliers() {
  return useQuery({ queryKey: ADMIN_SUPPLIERS, queryFn: api.adminListSuppliers });
}

export function useDepartments() {
  return useQuery({ queryKey: DEPARTMENTS, queryFn: api.listDepartments });
}

/** 管理员品类列表（含已停用）。`enabled` 传 false 不发请求 ——
 * 非管理员调用 `/api/v1/admin/categories` 是必 403 的请求，还会写一条
 * "越权"进 denied_attempts（RequestNew 曾因此让每个申请人误触发一次）。 */
export function useAdminCategories(enabled = true) {
  return useQuery({
    queryKey: ADMIN_CATEGORIES,
    queryFn: api.adminListCategories,
    enabled,
  });
}

/** 公开的品类列表（只含启用的）。申请人在选品类时用它。 */
export function useCategories() {
  return useQuery({ queryKey: CATEGORIES, queryFn: api.listCategories });
}

export function useBudgets() {
  return useQuery({ queryKey: BUDGETS, queryFn: api.adminListBudgets });
}

/** 预算看板（财务 / 管理员）：全部部门 × 品类的预算。**只读**。 */
export function useBoardBudgets(year?: number, enabled = true) {
  return useQuery({
    queryKey: [...BOARD_BUDGETS, year ?? "all"],
    queryFn: () => api.listBudgets({ year }),
    enabled,
    staleTime: 30_000,
  });
}

/** 最近的预算流水（RESERVE / RELEASE / SPEND）。 */
export function useBudgetTransactions(limit = 50) {
  return useQuery({
    queryKey: [...BUDGET_TRANSACTIONS, limit],
    queryFn: () => api.listBudgetTransactions({ limit }),
  });
}

// ------------------------------------------------------------------ 写操作

export function useCreateSupplier() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.adminCreateSupplier,
    onSuccess: () => {
      // 管理员列表和公开列表都要失效 —— 新供应商两边都看得到
      client.invalidateQueries({ queryKey: ADMIN_SUPPLIERS });
      client.invalidateQueries({ queryKey: SUPPLIERS });
    },
  });
}

export function useDisableSupplier() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) =>
      api.adminDisableSupplier(id, reason),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ADMIN_SUPPLIERS });
      client.invalidateQueries({ queryKey: SUPPLIERS });
    },
  });
}

export function useCreateDepartment() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.adminCreateDepartment,
    onSuccess: () => client.invalidateQueries({ queryKey: DEPARTMENTS }),
  });
}

function invalidateCategories(client: ReturnType<typeof useQueryClient>) {
  client.invalidateQueries({ queryKey: ADMIN_CATEGORIES });
  client.invalidateQueries({ queryKey: CATEGORIES });
}

export function useCreateCategory() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.adminCreateCategory,
    onSuccess: () => invalidateCategories(client),
  });
}

export function useUpdateApprovalPolicy() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      policy,
      expectedVersion,
    }: {
      id: string;
      policy: ApprovalPolicy;
      expectedVersion: number;
    }) => api.adminUpdateApprovalPolicy(id, policy, expectedVersion),
    onSuccess: () => invalidateCategories(client),
  });
}

export function useSimulateApprovalPolicy() {
  return useMutation({
    mutationFn: ({ id, policy }: { id: string; policy: ApprovalPolicy }) =>
      api.simulateApprovalPolicy(id, policy),
  });
}

export function useCreateBudget() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.adminCreateBudget,
    onSuccess: () => client.invalidateQueries({ queryKey: BUDGETS }),
  });
}

/** 改预算总额。必须带 `expectedVersion`：服务端用它做条件更新的乐观锁。 */
export function useUpdateBudget() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      amountFen,
      expectedVersion,
    }: {
      id: string;
      amountFen: number;
      expectedVersion: number;
    }) =>
      api.adminUpdateBudget(id, {
        amount_fen: amountFen,
        expected_version: expectedVersion,
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: BUDGETS }),
  });
}
