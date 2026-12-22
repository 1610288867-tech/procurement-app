/** 管理动作审计（仅 ADMIN）。
 *
 * ============================ 这一页回答什么 ============================
 * 「预算从 100 万改成 80 万，是谁改的？」「审批策略是谁动的？」——
 * 这些不是 `request_events`（只记申请状态），也不是 `denied_attempts`（只记被拒）。
 * 本页读 `audit_logs`：**成功的管理动作 + 操作人 + 改动前后**。
 *
 * ============================ 2026-12 改版：从"JSON 表格"到"变更记录" ============================
 * 主表只突出 时间 / 操作人 / 动作 / 对象 / 变更摘要；请求 ID 和完整 UUID 收进
 * 点击记录打开的**详情抽屉**（支持复制），不再让长字符串撑坏布局。
 * 抽屉里 `before/after` 摆成**逐字段的「修改前 → 修改后」对照**（字段标签中文化），
 * 原始 JSON 作为次级可展开内容保留。页首的大段黄色说明收成一条简短说明 +
 * 「了解审计范围」折叠。筛选（动作 / 对象类型 / 操作人 UUID）全部走服务端。
 *
 * 两条边界：**只读**（审计只追加，页面没有编辑/删除入口）；
 * `before/after` 是白名单字段，建号审计不含口令。
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Check, ChevronRight, Copy, X } from "lucide-react";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import type { DeniedAttemptRow } from "../../api/client";
import { request } from "../../api/client";
import { Pagination } from "../../components/Pagination";
import { formatDateTime } from "../../lib/datetime";
import {
  Badge,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  Input,
  ListToolbar,
  PageHeader,
  Row,
  Select,
  SkeletonTable,
  Table,
} from "../../components/ui";

type AuditLog = {
  id: string;
  occurred_at: string;
  request_id: string | null;
  actor_id: string | null;
  actor_role: string | null;
  action: string;
  target_type: string;
  target_id: string | null;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
};

type AuditList = { items: AuditLog[]; total: number };

type DeniedList = { items: DeniedAttemptRow[]; total: number };

const PAGE_SIZE = 50;

const ACTION_LABEL: Record<string, string> = {
  SUPPLIER_CREATE: "新增供应商",
  SUPPLIER_DISABLE: "停用供应商",
  DEPARTMENT_CREATE: "新增部门",
  CATEGORY_CREATE: "新增品类",
  CATEGORY_POLICY_UPDATE: "修改审批策略",
  BUDGET_CREATE: "新增预算",
  BUDGET_UPDATE: "修改预算总额",
  USER_CREATE: "新建账号",
  KNOWLEDGE_DOC_ARCHIVE: "停用制度",
  KNOWLEDGE_DOC_RESTORE: "恢复制度",
  KNOWLEDGE_DOC_UPLOAD: "上传制度",
  KNOWLEDGE_DOC_RETRY: "重新处理制度",
};

const TARGET_LABEL: Record<string, string> = {
  supplier: "供应商",
  department: "部门",
  category: "品类",
  budget: "预算",
  user: "账号",
  knowledge_doc: "制度文档",
};

/** 常见白名单字段的中文名；没映射的原样显示字段名（开放集合）。 */
const FIELD_LABEL: Record<string, string> = {
  name: "名称",
  code: "编码",
  active: "状态",
  amount_fen: "总额（分）",
  qualification_expires_at: "资质到期",
  reason: "原因",
  title: "标题",
  source_key: "稳定标识",
  version: "版本",
  effective_from: "生效时间",
  department_id: "部门",
  category_id: "品类",
  year: "年度",
  steps: "审批步骤",
};

function fieldLabel(key: string): string {
  return FIELD_LABEL[key] ?? key;
}

function actionLabel(value: string): string {
  return ACTION_LABEL[value] ?? value;
}

function targetLabel(value: string): string {
  return TARGET_LABEL[value] ?? value;
}

/** 复制按钮：点一下写入剪贴板，短暂显示「已复制」。 */
function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 align-middle text-xs text-muted transition-colors hover:bg-section hover:text-body"
      onClick={() => {
        void navigator.clipboard
          ?.writeText(value)
          .then(() => {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1200);
          })
          .catch(() => {
            // 剪贴板不可用（非安全上下文等）就静默失败：值本身还在抽屉里可见
          });
      }}
      aria-label={"复制：" + value}
    >
      {copied ? (
        <Check aria-hidden="true" className="h-3.5 w-3.5 text-success" />
      ) : (
        <Copy aria-hidden="true" className="h-3.5 w-3.5" />
      )}
      {copied ? "已复制" : "复制"}
    </button>
  );
}

function valueToText(value: unknown): string {
  if (value === undefined) return "（无）";
  if (value === null) return "null";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** 抽屉：记录的完整详情 + 逐字段「修改前 → 修改后」对照 + 原始 JSON。 */
function AuditDrawer({
  log,
  onClose,
}: {
  log: AuditLog | null;
  onClose: () => void;
}) {
  // before/after 的字段并集（保持"先 before 后 after"的首次出现顺序）。
  const keys: string[] = [];
  if (log) {
    for (const key of Object.keys(log.before ?? {})) {
      if (!keys.includes(key)) keys.push(key);
    }
    for (const key of Object.keys(log.after ?? {})) {
      if (!keys.includes(key)) keys.push(key);
    }
  }
  const changed = (key: string) =>
    JSON.stringify((log?.before ?? {})[key]) !== JSON.stringify((log?.after ?? {})[key]);

  return (
    <DialogPrimitive.Root open={log !== null} onOpenChange={(next) => { if (!next) onClose(); }}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fade-enter fixed inset-0 z-50 bg-ink/40" />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          className="drawer-enter fixed inset-y-0 right-0 z-50 flex w-[min(32rem,calc(100vw-1.5rem))] flex-col border-l border-line bg-card shadow-pop"
        >
          <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-5 py-4">
            <div className="min-w-0">
              <DialogPrimitive.Title className="text-base font-semibold text-ink">
                {log ? actionLabel(log.action) : ""}
              </DialogPrimitive.Title>
              {log && (
                <div className="mt-1 text-xs text-muted">
                  {formatDateTime(log.occurred_at)} · {targetLabel(log.target_type)}
                </div>
              )}
            </div>
            <DialogPrimitive.Close
              className="shrink-0 rounded-md p-1 text-muted transition-colors duration-150 hover:bg-section hover:text-ink"
              aria-label="关闭详情"
            >
              <X aria-hidden="true" className="h-4 w-4" />
            </DialogPrimitive.Close>
          </div>

          {log ? (
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-5">
              <dl className="space-y-2 text-sm">
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-xs text-muted">操作人</dt>
                  <dd className="flex items-center gap-1 text-body">
                    <span>{log.actor_role ?? "—"}</span>
                    {log.actor_id && (
                      <span className="font-mono text-xs text-faint">
                        {log.actor_id.slice(0, 8)}…
                      </span>
                    )}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-xs text-muted">动作代码</dt>
                  <dd className="font-mono text-xs text-body">{log.action}</dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-xs text-muted">对象 ID</dt>
                  <dd className="flex items-center gap-1 font-mono text-xs text-body">
                    <span className="break-all">{log.target_id ?? "—"}</span>
                    {log.target_id && <CopyButton value={log.target_id} />}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-xs text-muted">请求 ID</dt>
                  <dd className="flex items-center gap-1 font-mono text-xs text-body">
                    <span className="break-all">{log.request_id ?? "—"}</span>
                    {log.request_id && <CopyButton value={log.request_id} />}
                  </dd>
                </div>
              </dl>

              {keys.length > 0 ? (
                <div>
                  <p className="mb-2 text-xs font-medium tracking-wide text-muted">字段对照</p>
                  <div className="overflow-hidden rounded-lg border border-line">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead className="bg-section text-muted">
                        <tr>
                          <th scope="col" className="px-3 py-2 font-medium">字段</th>
                          <th scope="col" className="px-3 py-2 font-medium">修改前</th>
                          <th scope="col" className="px-3 py-2 font-medium">修改后</th>
                        </tr>
                      </thead>
                      <tbody>
                        {keys.map((key) => (
                          <tr
                            key={key}
                            className={changed(key) ? "border-t border-line" : "border-t border-line/60 text-muted"}
                          >
                            <td className={"px-3 py-2 " + (changed(key) ? "font-medium text-ink" : "")}>
                              {fieldLabel(key)}
                            </td>
                            <td className="break-all px-3 py-2 font-mono">
                              {valueToText((log.before ?? {})[key])}
                            </td>
                            <td className="break-all px-3 py-2 font-mono">
                              {valueToText((log.after ?? {})[key])}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {keys.every((key) => !changed(key)) && (
                    <p className="mt-2 text-xs text-muted">没有字段值发生变化（可能是状态型动作）。</p>
                  )}
                </div>
              ) : (
                <p className="text-sm text-muted">这条动作没有记录字段级的前后值（例如新增动作只记 after）。</p>
              )}

              {log.before || log.after ? (
                <details className="rounded-lg border border-line bg-section/40">
                  <summary className="cursor-pointer px-3 py-2 text-xs text-muted hover:text-body">
                    原始 JSON
                  </summary>
                  <pre className="max-h-64 overflow-auto whitespace-pre-wrap border-t border-line px-3 py-2 font-mono text-xs text-body">
                    {JSON.stringify({ before: log.before, after: log.after }, null, 2)}
                  </pre>
                </details>
              ) : null}
            </div>
          ) : null}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

/** 把 before/after 压成一句摘要；完整对照在详情抽屉里。 */
function changeSummary(log: AuditLog): string {
  if (!log.before && log.after) return "新增";
  const before = log.before ?? {};
  const after = log.after ?? {};
  const changed = Object.keys(after).filter(
    (key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]),
  );
  if (changed.length === 0) return "无字段变化";
  return changed.slice(0, 3).map(fieldLabel).join("、") + (changed.length > 3 ? " 等 " + changed.length + " 项" : "");
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function AdminAuditLog() {
  const [params, setParams] = useSearchParams();
  const action = params.get("action") ?? "";
  const targetType = params.get("target_type") ?? "";
  const actor = params.get("actor") ?? "";
  const page = Math.max(1, Number(params.get("page") ?? "1") || 1);
  const [actorDraft, setActorDraft] = useState(actor);
  const [drawerId, setDrawerId] = useState<string | null>(null);

  const logs = useQuery({
    queryKey: ["admin", "audit", action, targetType, actor, page],
    queryFn: () => {
      const search = new URLSearchParams();
      if (action) search.set("action", action);
      if (targetType) search.set("target_type", targetType);
      // 后端要 UUID；非法输入不发出去（界面提示"粘贴完整 UUID"）
      if (actor && UUID_PATTERN.test(actor.trim())) search.set("actor", actor.trim());
      search.set("limit", String(PAGE_SIZE));
      search.set("offset", String((page - 1) * PAGE_SIZE));
      return request<AuditList>("/api/v1/admin/audit?" + search.toString());
    },
  });

  function setParam(key: string, value: string) {
    const nextParams = new URLSearchParams(params);
    if (value) nextParams.set(key, value);
    else nextParams.delete(key);
    nextParams.delete("page");
    setParams(nextParams, { replace: true });
  }

  // actor 是异步草稿（用户粘贴 UUID），失焦/回车才生效。
  useEffect(() => {
    setActorDraft(actor);
  }, [actor]);

  const actorActive = Boolean(actor && UUID_PATTERN.test(actor.trim()));
  const drawerLog = logs.data?.items.find((item) => item.id === drawerId) ?? null;

  return (
    <div data-testid="admin-audit">
      <PageHeader
        title="审计日志"
        description="谁改了预算、审批策略、供应商、账号，或上传/重试/停用/恢复制度。只追加，不提供编辑或删除。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "管理员" },
          { label: "审计日志" },
        ]}
      />

      <p className="mb-4 text-xs text-muted">
        这里记录的是<strong className="text-body">成功的管理动作</strong>（制度上传/重试记的是"受理成功"，
        处理结果看文档自身状态）。
        <details className="ml-1 inline">
          <summary className="cursor-pointer text-primary hover:underline">了解审计范围</summary>
          <span className="mt-1 block text-muted">
            `request_events` 只记申请状态，`denied_attempts` 只记被拒；`before/after`
            是白名单字段，建号审计不含口令。
          </span>
        </details>
      </p>

      <Card title="管理动作" description="按时间倒序；筛选变化后回到第 1 页。">
        <ListToolbar
          filters={
            <>
              <Select
                aria-label="筛选动作"
                className="w-40"
                value={action}
                onChange={(event) => setParam("action", event.target.value)}
              >
                <option value="">全部动作</option>
                {Object.entries(ACTION_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
              <Select
                aria-label="筛选对象类型"
                className="w-36"
                value={targetType}
                onChange={(event) => setParam("target_type", event.target.value)}
              >
                <option value="">全部对象</option>
                {Object.entries(TARGET_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
              <Input
                aria-label="按操作人筛选（粘贴 UUID）"
                className="w-72 font-mono text-xs"
                placeholder="按操作人筛（粘贴完整 UUID，可留空）"
                value={actorDraft}
                maxLength={36}
                onChange={(event) => setActorDraft(event.target.value)}
                onBlur={() => setParam("actor", actorDraft.trim())}
                onKeyDown={(event) => {
                  if (event.key === "Enter") setParam("actor", actorDraft.trim());
                }}
              />
              {actor && !actorActive && (
                <span className="text-xs text-warning">操作人 UUID 不完整，此条件未生效</span>
              )}
            </>
          }
          resultInfo={
            logs.isPending
              ? null
              : logs.data
                ? "共 " + logs.data.total + " 条"
                : null
          }
        />

        {logs.isPending && <SkeletonTable rows={6} />}
        <ErrorNote error={logs.error} />
        {logs.data && logs.data.items.length === 0 ? (
          <EmptyState>没有符合条件的审计记录。改一次预算、策略或供应商后就会出现。</EmptyState>
        ) : null}
        {logs.data && logs.data.items.length > 0 ? (
          <>
            <Table
              caption="管理动作审计"
              sticky
              dense
              head={["时间", "操作人", "动作", "对象", "变更摘要", ""]}
            >
              {logs.data.items.map((log) => (
                <Row key={log.id}>
                  <Cell className="whitespace-nowrap text-xs text-muted">
                    {formatDateTime(log.occurred_at)}
                  </Cell>
                  <Cell className="text-xs">
                    <span className="block whitespace-nowrap">{log.actor_role ?? "—"}</span>
                    <span className="block font-mono text-faint">
                      {log.actor_id ? log.actor_id.slice(0, 8) + "…" : "—"}
                    </span>
                  </Cell>
                  <Cell>
                    <Badge tone="neutral">{actionLabel(log.action)}</Badge>
                  </Cell>
                  <Cell className="whitespace-nowrap text-xs">{targetLabel(log.target_type)}</Cell>
                  <Cell className="text-xs text-body">{changeSummary(log)}</Cell>
                  <Cell className="text-right">
                    <button
                      type="button"
                      className="inline-flex items-center gap-0.5 whitespace-nowrap text-xs text-body hover:underline"
                      onClick={() => setDrawerId(log.id)}
                    >
                      详情
                      <ChevronRight aria-hidden="true" className="h-3.5 w-3.5" />
                    </button>
                  </Cell>
                </Row>
              ))}
            </Table>
            <Pagination page={page} pageSize={PAGE_SIZE} total={logs.data.total} onChange={(next) => setParam("page", String(next))} />
          </>
        ) : null}
      </Card>

      <DeniedAttemptsCard />

      <AuditDrawer log={drawerLog} onClose={() => setDrawerId(null)} />
    </div>
  );
}

/** 被拒留痕（审查添加项 3，2026-12-22）：让"授权失败留痕"从只有写变成能看。
 *
 * 与上面的管理动作是**两张表**：`audit_logs` 记成功的管理动作，
 * `denied_attempts` 记被拒的尝试 —— 各回答一个问题，不互相替代。
 * 误触发的拒绝（批次 A 撞到过三处）在这里一眼能和真实越权分开：
 * 前者是正常业务路径撞了闸，后者是"反复试探别人单号"的形状。
 */
function DeniedAttemptsCard() {
  const [params, setParams] = useSearchParams();
  const path = params.get("denied_path") ?? "";
  const page = Math.max(1, Number(params.get("denied_page") ?? "1") || 1);
  const [pathDraft, setPathDraft] = useState(path);

  const denied = useQuery({
    queryKey: ["admin", "audit-denied", path, page],
    queryFn: () =>
      request<DeniedList>("/api/v1/admin/audit/denied?" + buildDeniedQuery(path, page)),
  });

  useEffect(() => {
    setPathDraft(path);
  }, [path]);

  function setDeniedParam(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  }

  return (
    <Card
      title="被拒留痕（403）"
      description="谁、什么时候、想访问什么、为什么被拒。只追加；404 不在这里（不在可见范围与不存在无法区分，记了全是噪声）。"
    >
      <ListToolbar
        filters={
          <Input
            aria-label="按路径片段筛选"
            className="w-72 font-mono text-xs"
            placeholder="按路径片段筛（如 /admin/）"
            value={pathDraft}
            onChange={(event) => setPathDraft(event.target.value)}
            onBlur={() => {
              const next = new URLSearchParams(params);
              if (pathDraft.trim()) next.set("denied_path", pathDraft.trim());
              else next.delete("denied_path");
              next.delete("denied_page");
              setParams(next, { replace: true });
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                const next = new URLSearchParams(params);
                if (pathDraft.trim()) next.set("denied_path", pathDraft.trim());
                else next.delete("denied_path");
                next.delete("denied_page");
                setParams(next, { replace: true });
              }
            }}
          />
        }
        resultInfo={
          denied.isPending
            ? null
            : denied.data
              ? "共 " + denied.data.total + " 条"
              : null
        }
      />

      {denied.isPending && <SkeletonTable rows={4} />}
      <ErrorNote error={denied.error} />
      {denied.data && denied.data.items.length === 0 ? (
        <EmptyState>没有符合条件的被拒记录。</EmptyState>
      ) : null}
      {denied.data && denied.data.items.length > 0 ? (
        <>
          <Table
            caption="被拒留痕"
            sticky
            dense
            head={["时间", "操作人", "请求", "原因", "关联申请"]}
          >
            {denied.data.items.map((row) => (
              <Row key={row.id}>
                <Cell className="whitespace-nowrap text-xs text-muted">
                  {formatDateTime(row.occurred_at)}
                </Cell>
                <Cell className="text-xs">
                  <span className="block whitespace-nowrap">{row.actor_role ?? "—"}</span>
                  <span className="block font-mono text-faint">
                    {row.actor_id ? row.actor_id.slice(0, 8) + "…" : "未登录"}
                  </span>
                </Cell>
                <Cell className="font-mono text-xs">
                  {row.method} {row.path}
                </Cell>
                <Cell className="max-w-96 truncate text-xs text-body">
                  <span title={row.detail}>{row.detail}</span>
                </Cell>
                <Cell className="font-mono text-xs text-faint">
                  {row.request_id ?? "—"}
                </Cell>
              </Row>
            ))}
          </Table>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={denied.data.total}
            onChange={(next) => setDeniedParam("denied_page", String(next))}
          />
        </>
      ) : null}
    </Card>
  );
}

function buildDeniedQuery(path: string, page: number): string {
  const search = new URLSearchParams();
  if (path) search.set("path", path);
  search.set("limit", String(PAGE_SIZE));
  search.set("offset", String((page - 1) * PAGE_SIZE));
  return search.toString();
}
