/** 管理动作审计（批次 A2，仅 ADMIN）。
 *
 * ============================ 这一页回答什么 ============================
 * 「预算从 100 万改成 80 万，是谁改的？」「审批策略是谁动的？」
 * 「这个账号是谁建的？」—— 这些都不是 `request_events`（它只记申请状态），
 * 也不是 `denied_attempts`（它只记被拒）。本页读 `audit_logs`：
 * **成功的管理动作 + 操作人 + 改动前后**。
 *
 * 两条边界：
 * 1. **只读**：审计只追加，页面没有编辑/删除入口。
 * 2. `before` / `after` 是白名单字段，不是数据库转储；建号审计不含口令。
 */

import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";

import { request } from "../../api/client";
import { Pagination } from "../../components/Pagination";
import { formatDateTime } from "../../lib/datetime";
import {
  Badge,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  HintNote,
  Loading,
  PageHeader,
  Row,
  Select,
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

function actionLabel(value: string): string {
  return ACTION_LABEL[value] ?? value;
}

function targetLabel(value: string): string {
  return TARGET_LABEL[value] ?? value;
}

function auditQuery(action: string, page: number): string {
  const params = new URLSearchParams();
  if (action) params.set("action", action);
  params.set("limit", String(PAGE_SIZE));
  params.set("offset", String((page - 1) * PAGE_SIZE));
  return params.toString();
}

/** 把 before/after 压成一句摘要；完整内容放在 `<details>` 里，避免表格被 JSON 撑爆。 */
function changeSummary(log: AuditLog): string {
  if (!log.before && log.after) return "新增";
  const before = log.before ?? {};
  const after = log.after ?? {};
  const changed = Object.keys(after).filter(
    (key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]),
  );
  if (changed.length === 0) return "无字段变化";
  return changed.slice(0, 3).join("、") + (changed.length > 3 ? ` 等 ${changed.length} 项` : "");
}

function ChangeCell({ log }: { log: AuditLog }) {
  return (
    <details className="max-w-md">
      <summary className="cursor-pointer text-xs text-body hover:underline">
        {changeSummary(log)}
      </summary>
      <pre className="mt-2 max-h-56 overflow-auto rounded-sm bg-section p-2 text-xs text-body">
        {JSON.stringify({ before: log.before, after: log.after }, null, 2)}
      </pre>
    </details>
  );
}

export default function AdminAuditLog() {
  const [params, setParams] = useSearchParams();
  const action = params.get("action") ?? "";
  const page = Math.max(1, Number(params.get("page") ?? "1") || 1);
  const logs = useQuery({
    queryKey: ["admin", "audit", action, page],
    queryFn: () => request<AuditList>(`/api/v1/admin/audit?${auditQuery(action, page)}`),
  });

  function setAction(next: string) {
    const nextParams = new URLSearchParams(params);
    if (next) nextParams.set("action", next);
    else nextParams.delete("action");
    nextParams.delete("page");
    setParams(nextParams, { replace: true });
  }

  function setPage(next: number) {
    const nextParams = new URLSearchParams(params);
    if (next <= 1) nextParams.delete("page");
    else nextParams.set("page", String(next));
    setParams(nextParams, { replace: true });
  }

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

      <HintNote>
        `request_events` 只记申请状态，`denied_attempts` 只记被拒；这里补的是
        <strong>成功的管理动作</strong>（制度上传/重试记的是“受理成功”，处理结果看文档自身状态）。
        `before/after` 是白名单字段，建号审计不含口令。
      </HintNote>

      <Card
        title="管理动作"
        description="按时间倒序；筛选动作后回到第 1 页。"
        action={
          <Select
            aria-label="筛选动作"
            value={action}
            onChange={(event) => setAction(event.target.value)}
          >
            <option value="">全部动作</option>
            {Object.entries(ACTION_LABEL).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        }
      >
        <ErrorNote error={logs.error} />
        {logs.isPending ? <Loading label="正在读取审计…" /> : null}
        {logs.data && logs.data.items.length === 0 ? (
          <EmptyState>还没有审计记录。改一次预算、策略或供应商后就会出现。</EmptyState>
        ) : null}
        {logs.data && logs.data.items.length > 0 ? (
          <Table
            caption="管理动作审计"
            sticky
            dense
            head={["时间", "操作人", "动作", "对象", "变更", "请求 id"]}
          >
            {logs.data.items.map((log) => (
              <Row key={log.id}>
                <Cell className="whitespace-nowrap text-xs">
                  {formatDateTime(log.occurred_at)}
                </Cell>
                <Cell className="text-xs">
                  <span className="block font-mono">{log.actor_role ?? "—"}</span>
                  <span className="block text-faint">
                    {log.actor_id ? log.actor_id.slice(0, 8) + "…" : "—"}
                  </span>
                </Cell>
                <Cell>
                  <Badge tone="neutral">{actionLabel(log.action)}</Badge>
                  <span className="mt-1 block font-mono text-xs text-faint">{log.action}</span>
                </Cell>
                <Cell className="text-xs">
                  <span className="block">{targetLabel(log.target_type)}</span>
                  <span className="block font-mono text-faint">
                    {log.target_id ? log.target_id.slice(0, 12) + "…" : "—"}
                  </span>
                </Cell>
                <Cell>
                  <ChangeCell log={log} />
                </Cell>
                <Cell className="font-mono text-xs text-faint">
                  {log.request_id ?? "—"}
                </Cell>
              </Row>
            ))}
          </Table>
        ) : null}
        {logs.data ? (
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={logs.data.total}
            onChange={setPage}
          />
        ) : null}
      </Card>
    </div>
  );
}
