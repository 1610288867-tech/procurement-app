/** 管理端坏例池（H-008，仅 ADMIN）。

这一页只读。导出评测草稿由 `backend/scripts/export_bad_cases.py` 负责；
导出的草稿必须先人工审核，再进入正式评测集。
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { request } from "../../api/client";
import {
  Badge,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  Input,
  Loading,
  PageHeader,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";

type BadCase = {
  message_id: string;
  session_id: string;
  session_title: string;
  question: string | null;
  answer: string;
  sources: Array<Record<string, unknown>> | null;
  rating: -1 | 1;
  comment: string | null;
  used_model: boolean;
  created_at: string;
  updated_at: string;
};

type BadCaseList = {
  items: BadCase[];
  total: number;
  limit: number;
  offset: number;
};

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function useBadCases(sessionId: string, offset: number) {
  const valid = UUID_PATTERN.test(sessionId.trim());
  const params = new URLSearchParams({ limit: "20", offset: String(offset) });
  if (valid) params.set("session_id", sessionId.trim());
  return useQuery({
    // offset 必须进 key：queryFn 里的 params 拼了它但 key 不含它时，
    // 翻页只会命中第 1 页的缓存，永远不发新请求（实测踩到）。
    queryKey: ["admin", "chat-bad-cases", sessionId, offset],
    queryFn: () =>
      request<BadCaseList>("/api/v1/admin/chat/bad-cases?" + params.toString()),
  });
}

export default function AdminChatBadCases() {
  const [sessionId, setSessionId] = useState("");
  const [page, setPage] = useState(1);
  const offset = (page - 1) * 20;
  const query = useBadCases(sessionId, offset);

  function changeSession(next: string) {
    setSessionId(next);
    setPage(1);
  }

  return (
    <div data-testid="admin-chat-bad-cases">
      <PageHeader
        title="坏例池"
        description="用户标记为“有问题”的回答。这里只读；导出草稿需人工审核后才进入评测集。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "管理员" }, { label: "坏例池" }]}
      />

      <div className="mb-5">
        <Field label="按会话筛选">
          <Input
            value={sessionId}
            onChange={(event) => changeSession(event.target.value)}
            placeholder="会话 UUID，留空查看全部"
          />
        </Field>
      </div>

      {query.isPending ? <Loading label="读取坏例…" /> : null}
      {query.error ? <ErrorNote error={query.error} /> : null}

      {query.data ? (
        <Card title="坏例候选" description={`共 ${query.data.total} 条`}>
          {query.data.items.length === 0 ? (
            <EmptyState>没有差评记录。</EmptyState>
          ) : (
            <div className="space-y-4">
              {query.data.items.map((row) => (
                <article
                  key={row.message_id}
                  className="rounded-lg border border-line p-3"
                >
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <Badge tone="danger">差评</Badge>
                    <Badge tone={row.used_model ? "neutral" : "warning"}>
                      {row.used_model ? "模型回答" : "未调用模型"}
                    </Badge>
                    <span className="font-mono text-faint">
                      {row.session_id}
                    </span>
                  </div>
                  <p className="mt-2 text-sm font-medium text-ink">
                    {row.question ?? "（未找到配对问题）"}
                  </p>
                  <pre className="mt-1 whitespace-pre-wrap text-sm text-body">
                    {row.answer}
                  </pre>
                  {row.comment ? (
                    <p className="mt-2 text-sm text-warning">
                      反馈：{row.comment}
                    </p>
                  ) : null}
                </article>
              ))}
            </div>
          )}
          {query.data.total > 20 && (
            <Pagination
              page={page}
              pageSize={20}
              total={query.data.total}
              onChange={setPage}
            />
          )}
        </Card>
      ) : null}
    </div>
  );
}
