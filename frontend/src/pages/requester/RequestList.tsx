/** 我的采购申请：列表 + 状态筛选 + 分页（M5 建，阶段 6 重排）。
 *
 * 列表能看见哪些行**由后端按可见范围决定**（写进 WHERE）：
 * REQUESTER 只看得到自己的，部门角色看本部门含子部门，采购/财务/GM/管理员看全公司。
 * 前端这里不做任何过滤 —— 藏起来不等于没权限。
 *
 * ============================ 页面构成 ============================
 *   标题 + 说明 + 主操作（新建）
 *   ┌ 工具条：状态筛选 · 清除筛选 · 共 N 条 · 导出 ┐
 *   ├ 表格（单号 / 标题 / 金额 / 状态 / 提交时间 / 操作）
 *   └ 分页脚：共 N 条 · 第 a–b 条 ｜ 上一页 第 x/y 页 下一页
 *
 * 三个"人性化"的具体做法：
 * 1. **筛选与页码写进 URL**。刷新、收藏、从详情页返回都停在原地；
 *    之前筛选是组件 state，点进详情再返回就回到"全部"。
 * 2. **破坏性动作先确认，并说清代价**。「丢弃」不是删除，只是移到
 *    「已丢弃」（之后还能筛出来），确认框要写这件事，而不是只问"确定吗"。
 * 3. **每个写操作都有结果回应**：成功一条轻提示，失败留在原地（ErrorNote 原样显示后端文案）。
 */

import { useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";

import type { RequestStatus } from "../../api/client";
import {
  useDiscardRequest,
  useRequests,
  useSubmitRequest,
  useWithdrawRequest,
} from "../../api/hooks/useRequests";
import { formatDateTime } from "../../lib/datetime";
import { formatFen, fenToYuan } from "../../lib/money";
import { downloadCsv, toCsv } from "../../lib/csv";
import { newIdempotencyKey } from "../../lib/idempotency";
import { useConfirm, useToast } from "../../components/Feedback";
import { Pagination } from "../../components/Pagination";
import {
  Button,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  PageHeader,
  RequestStatusBadge,
  Row,
  SkeletonTable,
  Select,
  Table,
} from "../../components/ui";

const PAGE_SIZE = 20;

const STATUS_FILTERS: { value: RequestStatus | ""; label: string }[] = [
  { value: "", label: "全部" },
  { value: "DRAFT", label: "草稿" },
  { value: "IN_APPROVAL", label: "审批中" },
  { value: "SOURCING", label: "询价中" },
  // 履约链的六个状态：词表与 RequestTimeline 的 STATUS_LABEL 同源 ——
  // 缺了它们，走到履约阶段的单子在筛选里"凭空消失"（只能看"全部"翻页找）。
  { value: "AWARDED", label: "已定标" },
  { value: "ORDERED", label: "已下单" },
  { value: "RECEIVED", label: "已收货" },
  { value: "INVOICED", label: "已收票" },
  { value: "PAID", label: "已付款" },
  { value: "CLOSED", label: "已归档" },
  { value: "REJECTED", label: "已驳回" },
  { value: "WITHDRAWN", label: "已撤回" },
  { value: "DISCARDED", label: "已丢弃" },
  { value: "TERMINATED", label: "已终止" },
];

export default function RequestList() {
  const [params, setParams] = useSearchParams();
  const toast = useToast();
  const confirm = useConfirm();

  const status = (params.get("status") ?? "") as RequestStatus | "";
  const page = Math.max(1, Number(params.get("page") ?? "1") || 1);

  const requests = useRequests({
    status: status || undefined,
    limit: PAGE_SIZE,
    offset: (page - 1) * PAGE_SIZE,
  });
  const submit = useSubmitRequest();
  const withdraw = useWithdrawRequest();
  const discard = useDiscardRequest();

  const rows = requests.data?.items ?? [];
  const total = requests.data?.total ?? 0;

  function setStatus(next: RequestStatus | "") {
    const nextParams = new URLSearchParams(params);
    if (next) nextParams.set("status", next);
    else nextParams.delete("status");
    // 换筛选条件一定回到第 1 页：停在第 3 页会看到一个空列表，像是"没有数据"。
    nextParams.delete("page");
    setParams(nextParams, { replace: true });
  }

  function setPage(next: number) {
    const nextParams = new URLSearchParams(params);
    if (next <= 1) nextParams.delete("page");
    else nextParams.set("page", String(next));
    setParams(nextParams, { replace: true });
  }

  // 数据变少（例如最后一页的唯一一条被撤回）时，页码可能越界 —— 拉回到最后一页，
  // 而不是让用户对着一个"第 4 / 3 页"的空表格发呆。
  useEffect(() => {
    if (!requests.data) return;
    const pageCount = Math.max(1, Math.ceil(requests.data.total / PAGE_SIZE));
    if (page > pageCount) setPage(pageCount);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requests.data, page]);

  // 状态的中文名与筛选下拉**同一份**（`STATUS_FILTERS`），导出时不另写一张表，
  // 否则下拉改了、CSV 里还是旧叫法。
  const statusLabel = (value: RequestStatus) =>
    STATUS_FILTERS.find((option) => option.value === value)?.label ?? value;

  const exportCsv = () => {
    const header = ["单号", "标题", "金额（元）", "状态", "加急", "提交时间"];
    const body = rows.map((request) => [
      request.code,
      request.title,
      fenToYuan(request.amount_total_fen),
      statusLabel(request.status),
      request.urgency === "URGENT" ? "是" : "否",
      request.submitted_at ? formatDateTime(request.submitted_at) : "",
    ]);
    const stamp = new Date().toISOString().slice(0, 10);
    downloadCsv(`我的采购申请-${stamp}.csv`, toCsv([header, ...body]));
    toast.info(`已导出当前这 ${rows.length} 条（共 ${total} 条）`);
  };

  async function onDiscard(request: { id: string; version: number; code: string }) {
    const ok = await confirm({
      title: "丢弃这张申请？",
      description: (
        <>
          <p>
            {request.code} 会被移入「已丢弃」，不再出现在审批里。
          </p>
          <p className="text-muted">
            它不是物理删除 —— 之后在筛选里选「已丢弃」还能查看，但不能找回或重新提交。
          </p>
        </>
      ),
      confirmLabel: "丢弃这张申请",
      danger: true,
    });
    if (!ok) return;

    discard.mutate(
      { id: request.id, version: request.version },
      {
        onSuccess: () => toast.success("已移入「已丢弃」（只能查看）"),
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  async function onWithdraw(request: { id: string; version: number; code: string }) {
    const ok = await confirm({
      title: "撤回这张申请？",
      description: (
        <>
          <p>{request.code} 会退出审批，已经审过的记录仍留在时间线里。</p>
          <p className="text-muted">
            撤回是终态：这张申请不能再修改、也不能重新提交；如需采购请重新创建一张申请。
          </p>
        </>
      ),
      confirmLabel: "撤回申请",
    });
    if (!ok) return;

    withdraw.mutate(
      // 一次用户动作 = 一把新键：网络重试复用同一把，服务端才认得出"这是同一件事"
      { id: request.id, version: request.version, idempotencyKey: newIdempotencyKey() },
      {
        onSuccess: () => toast.success("已撤回（终态）；如需采购请重新创建申请"),
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  function onSubmit(request: { id: string; version: number }) {
    submit.mutate(
      { id: request.id, version: request.version, idempotencyKey: newIdempotencyKey() },
      {
        onSuccess: () => toast.success("已提交，接下来由审批人处理"),
        onError: (error) => toast.error((error as Error).message),
      },
    );
  }

  return (
    <>
      <PageHeader
        title="我的采购申请"
        description="草稿可以改；提交后进入审批，不能再改，但可以撤回。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "我的申请" }]}
        action={
          <Link
            to="/requests/new"
            className="inline-block rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-fg transition-colors hover:bg-primary-hover"
          >
            新建申请
          </Link>
        }
      />

      <Card>
        {/* 工具条：左边"看哪一类"，右边"有多少、能不能带走"。
            之前这四样全挤在卡片标题右侧，状态一多就换行得很尴尬。 */}
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={status}
              onChange={(event) => setStatus(event.target.value as RequestStatus | "")}
              aria-label="按状态筛选"
              className="w-auto"
            >
              {STATUS_FILTERS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </Select>
            {status !== "" && (
              <button
                type="button"
                onClick={() => setStatus("")}
                className="text-xs text-muted underline-offset-2 hover:text-ink hover:underline"
              >
                清除筛选
              </button>
            )}
          </div>
          <div className="flex items-center gap-3 text-xs text-muted">
            <span>
              共 {total} 条
              {total > PAGE_SIZE && (
                <span className="text-faint"> · 分 {Math.ceil(total / PAGE_SIZE)} 页</span>
              )}
            </span>
            <Button
              variant="ghost"
              size="sm"
              onClick={exportCsv}
              disabled={rows.length === 0}
            >
              导出当前页 CSV
            </Button>
          </div>
        </div>

        <ErrorNote error={requests.error} />
        {requests.isPending && <SkeletonTable />}

        {requests.data && rows.length === 0 && (
          <EmptyState
            action={
              status === "" ? (
                <Link
                  to="/requests/new"
                  className="text-sm text-primary hover:underline"
                >
                  新建一张申请
                </Link>
              ) : (
                <button
                  type="button"
                  onClick={() => setStatus("")}
                  className="text-sm text-primary hover:underline"
                >
                  查看全部申请
                </button>
              )
            }
          >
            {status === ""
              ? "还没有申请。标书、设备、耗材，都可以从这里发起。"
              : `这个状态下没有申请。`}
          </EmptyState>
        )}

        {rows.length > 0 && (
          <Table
            caption="我的采购申请列表"
            sticky
            dense
            head={["单号", "标题", "金额", "状态", "提交时间", "操作"]}
          >
            {rows.map((request) => (
              <Row key={request.id}>
                <Cell className="font-mono text-xs text-muted">{request.code}</Cell>
                <Cell>
                  <Link
                    to={`/requests/${request.id}`}
                    className="text-body hover:underline"
                  >
                    {request.title}
                  </Link>
                  {request.urgency === "URGENT" && (
                    <span className="ml-2 rounded-sm bg-danger-bg px-1.5 py-0.5 text-xs text-danger">
                      加急
                    </span>
                  )}
                </Cell>
                <Cell align="right" className="font-mono">
                  {formatFen(request.amount_total_fen)}
                </Cell>
                <Cell>
                  <RequestStatusBadge status={request.status} />
                </Cell>
                <Cell className="whitespace-nowrap text-xs text-muted">
                  {request.submitted_at ? formatDateTime(request.submitted_at) : "—"}
                </Cell>
                <Cell>
                  <div className="flex items-center gap-2">
                    {request.status === "DRAFT" && (
                      <>
                        <Link
                          to={`/requests/${request.id}`}
                          className="text-sm text-body hover:underline"
                        >
                          继续编辑
                        </Link>
                        <Button
                          className="px-2 py-1 text-xs"
                          disabled={submit.isPending}
                          onClick={() => onSubmit(request)}
                        >
                          提交
                        </Button>
                        <button
                          type="button"
                          className="text-xs text-muted hover:text-danger"
                          disabled={discard.isPending}
                          onClick={() => void onDiscard(request)}
                        >
                          丢弃
                        </button>
                      </>
                    )}
                    {request.status === "IN_APPROVAL" && (
                      <button
                        type="button"
                        className="text-xs text-muted hover:text-danger"
                        disabled={withdraw.isPending}
                        onClick={() => void onWithdraw(request)}
                      >
                        撤回
                      </button>
                    )}
                    {(request.status === "WITHDRAWN" ||
                      request.status === "DISCARDED") && (
                      <span className="text-xs text-faint">已结束</span>
                    )}
                    {request.status === "SOURCING" && (
                      <span className="text-xs text-faint">审批已通过，等采购询价</span>
                    )}
                    {request.status === "REJECTED" && (
                      <span className="text-xs text-faint">已驳回，不能重新提交</span>
                    )}
                  </div>
                </Cell>
              </Row>
            ))}
          </Table>
        )}

        {total > PAGE_SIZE && (
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={total}
            onChange={setPage}
          />
        )}

        <ErrorNote error={submit.error ?? withdraw.error ?? discard.error} />
      </Card>
    </>
  );
}
