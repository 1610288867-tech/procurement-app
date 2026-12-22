/** 采购申请的查询与写操作 hooks（M5）。
 *
 * 写操作成功后 `invalidateQueries` 会自动重拉列表 —— 页面里不用手写"刷新列表"。
 *
 * 一条与后端约定对齐的地方：**提交 / 撤回要带幂等键**。
 * 幂等键由 `lib/idempotency.ts` 生成（同一把 key 复用，重试不会被当成新请求）。
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  api,
  type ItemInput,
  type RequestStatus,
  type RequestUrgency,
} from "../client";

const REQUESTS = ["requests"] as const;

const requestKey = (id: string) => ["requests", id] as const;

/** 列表查询。分页参数**必须**一起进 queryKey —— 否则翻页后拿到的还是上一页的缓存。
 *
 * `placeholderData: keepPreviousData`：翻页时保留旧的一屏，只把数字换成"加载中"。
 * 直接清空会让表格高度塌一下再撑回来，翻页体验很差（主流后台都这么做）。
 */
export function useRequests({
  status,
  limit = 20,
  offset = 0,
  enabled = true,
}: {
  status?: RequestStatus;
  limit?: number;
  offset?: number;
  enabled?: boolean;
} = {}) {
  return useQuery({
    queryKey: [...REQUESTS, { status: status ?? null, limit, offset }],
    queryFn: () => api.listRequests({ status, limit, offset }),
    enabled,
    staleTime: 15_000,
    placeholderData: keepPreviousData,
  });
}

export function useRequestDetail(id: string | null) {
  return useQuery({
    queryKey: requestKey(id ?? "none"),
    queryFn: () => api.getRequest(id as string),
    // 没有 id 时不查（新建页在还没建草稿时就是这种状态）
    enabled: id !== null,
  });
}

/** 让列表与详情一起失效：任何写操作都会同时影响这两处。 */
function useInvalidateRequests() {
  const client = useQueryClient();
  return (id?: string) => {
    client.invalidateQueries({ queryKey: REQUESTS });
    if (id) client.invalidateQueries({ queryKey: requestKey(id) });
  };
}

export function useCreateRequest() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: api.createRequest,
    onSuccess: (created) => invalidate(created.id),
  });
}

export function usePatchRequest() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      ...body
    }: {
      id: string;
      version: number;
      title?: string;
      reason?: string | null;
      urgency?: RequestUrgency;
      form_data?: Record<string, unknown>;
      needed_on?: string | null;
    }) => api.patchRequest(id, body),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

export function useReplaceItems() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      version,
      items,
    }: {
      id: string;
      version: number;
      items: ItemInput[];
    }) => api.replaceItems(id, version, items),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

/** 合并保存草稿（2026-12-22）：题面 + 明细一次提交，不留半截草稿。 */
export function useSaveDraft() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      version,
      title,
      reason,
      urgency,
      form_data,
      needed_on,
      items,
    }: {
      id: string;
      version: number;
      title: string;
      reason: string | null;
      urgency: RequestUrgency;
      form_data: Record<string, unknown>;
      needed_on: string | null;
      items: ItemInput[];
    }) =>
      api.saveDraft(id, {
        version,
        title,
        reason,
        urgency,
        form_data,
        needed_on,
        items,
      }),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

export function useSubmitRequest() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    // 幂等键由**调用方**传入：一次用户动作生成一把，
    // 网络超时后的重试复用同一把 —— 这样服务端才认得出"这是同一件事"。
    // 在这里现生成的话，每次重试都是新键，幂等就名存实亡了。
    mutationFn: ({
      id,
      version,
      idempotencyKey,
    }: {
      id: string;
      version: number;
      idempotencyKey: string;
    }) => api.submitRequest(id, version, idempotencyKey),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

export function useWithdrawRequest() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      version,
      idempotencyKey,
    }: {
      id: string;
      version: number;
      idempotencyKey: string;
    }) => api.withdrawRequest(id, version, idempotencyKey),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

export function useDiscardRequest() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      api.discardRequest(id, version),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

/** 终止两步（口径⑤，2026-12-21）：发起（采购，不改状态）与确认（财务，关单+释放预留）。 */
export function useRequestTermination() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      reason,
      idempotencyKey,
    }: {
      id: string;
      reason: string;
      idempotencyKey: string;
    }) => api.requestTermination(id, reason, idempotencyKey),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

export function useConfirmTermination() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({
      id,
      version,
      idempotencyKey,
    }: {
      id: string;
      version: number;
      idempotencyKey: string;
    }) => api.confirmTermination(id, version, idempotencyKey),
    onSuccess: (updated) => invalidate(updated.id),
  });
}

/** 复制为新草稿（添加项 4）：返回新草稿，由调用方跳转。 */
export function useCopyAsDraft() {
  const invalidate = useInvalidateRequests();
  return useMutation({
    mutationFn: ({ id }: { id: string }) => api.copyAsDraft(id),
    onSuccess: (created) => invalidate(created.id),
  });
}
