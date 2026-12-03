/** 知识库管理（M11，仅 ADMIN）：上传制度文档、看版本与生效时间、**展开看切分结果**。
 *
 * ============================ 这一页真正要回答的问题 ============================
 * "助手答不出来"只有两类原因，而它们的修法完全相反：
 *   1. **没检索到** —— 制度里确实没写，或者问法与制度用词对不上（切分没问题，是召回问题）；
 *   2. **切碎了 / 没切出来** —— 一段完整的规定被拦腰截断，或者压根没进库（`chunk_count` 为 0）。
 * 只看一个"已就绪"的徽标永远分不清这两类。所以这一页把**每一片的分片号、字符区间与原文**
 * 摊开给人看：点开一行就知道它是没切出来、还是切坏了。
 *
 * ============================ 2026-12 改版：列重排 ============================
 * 原来八列（长标题、source_key、向量模型、时间、三个操作）挤一张表，空间一紧全列被压坏。
 * 现在**主表六列**：文档（标题 + 文件名/source_key 作次要行）、版本、生效时间、状态、分片、操作。
 * `source_key` 降到文档名的等宽小字；向量模型进展开行的"技术详情"；
 * 停用/恢复/重新处理收进操作菜单；停用原因改成带原因的确认弹窗；
 * 失败原因**仍然直接显示**——那是排障线索，不为简洁藏掉。
 * 上传收进弹窗（表单与 testid 原样保留），页面默认先看列表。
 *
 * ============================ 与后端对齐的三条 ============================
 * 1. **`source_key` 才是身份，标题只是显示名**：检索取"当前生效里版本最高"的那一版。
 * 2. **`version` + `effective_from` 不是装饰**：没有它们，新旧条文会同时被检索到。
 * 3. **`FAILED` 必须显示 `failure_reason` 并给重新处理入口**（原文已在服务端，重试不用再选文件）。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useMemo, useState, type FormEvent } from "react";
import { MoreHorizontal } from "lucide-react";

import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { request } from "../../api/client";
import { useToast } from "../../components/Feedback";
import { formatDateTime } from "../../lib/datetime";
import {
  Badge,
  Button,
  Card,
  Cell,
  Dialog,
  EmptyState,
  ErrorNote,
  Field,
  HintNote,
  Input,
  ListToolbar,
  Loading,
  PageHeader,
  ReasonConfirmDialog,
  Row,
  SkeletonTable,
  Table,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";

// ================================================================ 类型（与后端形状一一对应）

/** 一份制度文档（列表项）。`status` 三档与数据库 CHECK 约束同源。 */
type KnowledgeDoc = {
  id: string;
  source_key: string;
  title: string;
  version: number;
  effective_from: string;
  filename: string | null;
  status: string;
  /** 是否参与检索；停用/归档 = false（批次 A3） */
  active: boolean;
  archive_reason: string | null;
  archived_at: string | null;
  embedding_model: string;
  chunk_count: number;
  content_chars: number;
  failure_reason: string | null;
  created_at: string;
};

/** 一个切分片段。字符区间是**相对原文**的偏移，出问题时用它回原文定位。 */
type KnowledgeChunk = {
  chunk_no: number;
  content: string;
  start_offset: number;
  end_offset: number;
  length: number;
};

/** 一份精确文档版本被历史回答引用的影响范围。 */
type KnowledgeReferences = {
  doc_id: string;
  source_key: string;
  title: string;
  version: number;
  reference_count: number;
  recent_references: Array<{
    question: string;
    answered_at: string;
    doc_versions: number[];
    chunk_ids: string[];
  }>;
};

/** 上传表单拼出来的请求。`effective_from` 留空 = 让服务端按"立即生效"处理。 */
type UploadInput = {
  file: File;
  title: string;
  source_key: string;
  version: number;
  effective_from: string | null;
};

const DOC_STATUS_STYLE: Record<
  string,
  { label: string; tone: "neutral" | "success" | "warning" | "danger" }
> = {
  READY: { label: "已就绪", tone: "success" },
  PENDING: { label: "处理中", tone: "warning" },
  FAILED: { label: "失败", tone: "danger" },
};

/** 主表列（2026-12 起 6 列）：向量模型与 source_key 都不再是独立列。 */
const DOC_COLUMNS = ["文档", "版本", "生效时间", "状态", "分片", "操作"];

const DOCS_KEY = ["knowledge-docs"] as const;
const PAGE_SIZE = 10;

// ================================================================ 接口

/** 文档列表（新的在前，顺序由服务端给）。 */
function listDocs(): Promise<KnowledgeDoc[]> {
  return request<KnowledgeDoc[]>("/api/v1/admin/knowledge-docs");
}

/** 某份文档的切分结果 —— 展开那一行时才拉。 */
function listChunks(docId: string): Promise<KnowledgeChunk[]> {
  return request<KnowledgeChunk[]>("/api/v1/admin/knowledge-docs/" + docId + "/chunks");
}

/** 归档前按精确版本反查历史回答引用。 */
function listReferences(docId: string): Promise<KnowledgeReferences> {
  return request<KnowledgeReferences>("/api/v1/knowledge/docs/" + docId + "/references");
}

/** 上传（multipart）。**不设 Content-Type**：boundary 由浏览器生成（见 client.ts）。
 *  上传返回形状后端没写死：页面不依赖它，列表一律靠 invalidateQueries 重拉。 */
function uploadDoc(input: UploadInput): Promise<KnowledgeDoc> {
  const body = new FormData();
  body.append("file", input.file);
  body.append("title", input.title);
  body.append("source_key", input.source_key);
  body.append("version", String(input.version));
  if (input.effective_from) body.append("effective_from", input.effective_from);
  return request<KnowledgeDoc>("/api/v1/admin/knowledge-docs", { method: "POST", body });
}

/** 重新处理一份 `FAILED` 文档（后端用已存原文重切 + 重算向量，不需要再选文件）。 */
function retryDoc(docId: string): Promise<KnowledgeDoc> {
  return request<KnowledgeDoc>("/api/v1/admin/knowledge-docs/" + docId + "/retry", {
    method: "POST",
  });
}

/** 停用/归档：只退出检索，不删原文与片段。原因必填（审计要能解释为什么）。 */
function archiveDoc(docId: string, reason: string): Promise<KnowledgeDoc> {
  return request<KnowledgeDoc>("/api/v1/admin/knowledge-docs/" + docId + "/archive", {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

function restoreDoc(docId: string): Promise<KnowledgeDoc> {
  return request<KnowledgeDoc>("/api/v1/admin/knowledge-docs/" + docId + "/restore", {
    method: "POST",
  });
}

// ================================================================ 数据 hooks

function useKnowledgeDocs() {
  return useQuery({
    queryKey: DOCS_KEY,
    queryFn: listDocs,
    // `PENDING` 是**暂时的**。不轮询的话用户会盯着一个永远不动的"处理中"自己猜。
    refetchInterval: (query) =>
      (query.state.data ?? []).some((doc) => doc.status === "PENDING") ? 3000 : false,
  });
}

function useKnowledgeChunks(docId: string) {
  return useQuery({
    queryKey: ["knowledge-chunks", docId],
    queryFn: () => listChunks(docId),
  });
}

function useKnowledgeReferences(docId: string | null) {
  return useQuery({
    queryKey: ["knowledge-references", docId],
    queryFn: () => listReferences(docId!),
    enabled: docId !== null,
    // 归档确认是决策动作；每次重新打开都读最新影响范围。
    staleTime: 0,
  });
}

function useUploadDoc() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: uploadDoc,
    // 成功后必须重拉列表：状态、分片数、向量模型只有列表里有。
    onSuccess: () => client.invalidateQueries({ queryKey: DOCS_KEY }),
  });
}

function useRetryDoc() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: retryDoc,
    // 成功要重拉（变 READY、分片数变了）；**失败也要重拉** —— 502 时后端已把
    // 新的失败原因写回文档，列表里要看得到。
    onSettled: () => client.invalidateQueries({ queryKey: DOCS_KEY }),
  });
}

function useArchiveDoc() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) => archiveDoc(id, reason),
    onSuccess: () => client.invalidateQueries({ queryKey: DOCS_KEY }),
  });
}

function useRestoreDoc() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: restoreDoc,
    onSuccess: () => client.invalidateQueries({ queryKey: DOCS_KEY }),
  });
}

// ================================================================ 页面

export default function AdminKnowledge() {
  const docs = useKnowledgeDocs();
  const upload = useUploadDoc();
  const retry = useRetryDoc();
  const archive = useArchiveDoc();
  const restore = useRestoreDoc();
  const toast = useToast();

  const [uploadOpen, setUploadOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [sourceKey, setSourceKey] = useState("");
  const [version, setVersion] = useState("1");
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  // 文件选择框是**非受控**的：清 state 不清显示的文件名，换 key 重新挂载才算清空。
  const [fileKey, setFileKey] = useState(0);

  const [expanded, setExpanded] = useState<string | null>(null);
  // 停用：确认弹窗（原因必填），不再把输入框塞进表格单元格。
  const [archiveTarget, setArchiveTarget] = useState<KnowledgeDoc | null>(null);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const references = useKnowledgeReferences(archiveTarget?.id ?? null);

  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    if (!keyword) return docs.data ?? [];
    return (docs.data ?? []).filter(
      (doc) =>
        doc.title.toLowerCase().includes(keyword) ||
        doc.source_key.toLowerCase().includes(keyword) ||
        (doc.filename ?? "").toLowerCase().includes(keyword),
    );
  }, [docs.data, search]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  function changeSearch(next: string) {
    setSearch(next);
    setPage(1);
  }

  function resetForm() {
    setFile(null);
    setTitle("");
    setSourceKey("");
    setVersion("1");
    setEffectiveFrom("");
    setFileKey((key) => key + 1);
  }

  function closeUpload() {
    if (upload.isPending) return; // 上传中不允许误关
    setUploadOpen(false);
    setLocalError(null);
    upload.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLocalError(null);

    // 这几条只是"别让人白等一次往返"：真正的判定全在后端（唯一约束、版本号、格式）
    if (!file) {
      setLocalError("先选一个文件");
      return;
    }
    if (title.trim() === "") {
      setLocalError("标题不能为空");
      return;
    }
    if (sourceKey.trim() === "") {
      setLocalError("source_key 不能为空 —— 它是这份制度的稳定标识（换标题不算换制度，换它才算）");
      return;
    }
    if (!/^\d+$/.test(version.trim()) || Number(version.trim()) < 1) {
      setLocalError("版本号要是 ≥ 1 的整数");
      return;
    }

    let effective: string | null = null;
    if (effectiveFrom !== "") {
      const parsed = new Date(effectiveFrom);
      if (Number.isNaN(parsed.getTime())) {
        setLocalError("生效时间无法解析：" + effectiveFrom);
        return;
      }
      // `datetime-local` 给的字符串**不带时区**；转成带 Z 的 ISO 再发，服务端不用猜。
      effective = parsed.toISOString();
    }

    upload.mutate(
      {
        file,
        title: title.trim(),
        source_key: sourceKey.trim(),
        version: Number(version.trim()),
        effective_from: effective,
      },
      {
        onSuccess: () => {
          setUploadOpen(false);
          resetForm();
          toast.success("上传成功，正在切分与算向量");
        },
        // 409 / 422 留在弹窗里（ErrorNote），改完就地重提
      },
    );
  }

  function handleArchiveConfirm(reason: string) {
    if (!archiveTarget) return;
    setArchiveError(null);
    archive.mutate(
      { id: archiveTarget.id, reason },
      {
        onSuccess: () => {
          setArchiveTarget(null);
          toast.success("已停用：这一版不再参与检索");
        },
        onError: (error) => setArchiveError((error as Error).message),
      },
    );
  }

  function handleRestore(doc: KnowledgeDoc) {
    restore.mutate(doc.id, {
      onSuccess: () => toast.success("已恢复：这一版重新参与检索"),
      onError: (error) => toast.error((error as Error).message),
    });
  }

  return (
    <>
      <PageHeader
        title="知识库"
        description="上传采购制度（带版本与生效时间）：助手只依据这里的片段回答，所以切分结果要能看见、失败原因要说清。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "管理员" }, { label: "知识库" }]}
        action={<Button onClick={() => setUploadOpen(true)}>上传制度</Button>}
      />

      <Card
        title="制度文档"
        description="点一行右边的「看切分」可以展开它的片段：分片号 + 字符区间 + 原文 + 技术详情，用来判断「是没检索到」还是「切碎了」。"
      >
        <ListToolbar
          searchValue={search}
          onSearchChange={changeSearch}
          searchPlaceholder="搜标题 / source_key / 文件名"
          resultInfo={
            docs.isPending
              ? null
              : search.trim() === ""
                ? `共 ${filtered.length} 份文档`
                : `匹配 ${filtered.length} 份`
          }
        />

        {docs.isPending && <SkeletonTable rows={4} />}
        <ErrorNote error={docs.error} />

        {docs.data && docs.data.length === 0 && (
          <EmptyState>
            知识库是空的 —— 点右上角「上传制度」传一份，助手才有东西可引。空库时提问只会得到
            「制度中没有找到相关规定」（而且不会调用模型）。
          </EmptyState>
        )}
        {docs.data && docs.data.length > 0 && filtered.length === 0 && (
          <EmptyState>没有匹配「{search.trim()}」的文档。换个词，或清空搜索看全部。</EmptyState>
        )}

        {pageRows.length > 0 && (
          <>
            <div data-testid="knowledge-list">
              <Table caption="知识库文档" sticky dense head={DOC_COLUMNS}>
                {pageRows.map((doc) => (
                  <Fragment key={doc.id}>
                    <Row className={expanded === doc.id ? "bg-section/60 align-top" : "align-top"}>
                      {/* 文档列：标题为主，文件名与 source_key 是次要行（不再各占一列） */}
                      <Cell>
                        <span className="block truncate font-medium text-ink">{doc.title}</span>
                        {doc.filename && (
                          <span className="mt-0.5 block truncate font-mono text-xs text-faint">
                            {doc.filename}
                          </span>
                        )}
                        <span className="mt-0.5 block truncate font-mono text-xs text-muted">
                          {doc.source_key}
                        </span>
                        <span className="block truncate font-mono text-[11px] text-faint">
                          {doc.embedding_model}
                        </span>
                      </Cell>
                      <Cell className="whitespace-nowrap">第 {doc.version} 版</Cell>
                      <Cell className="whitespace-nowrap text-muted">
                        {formatDateTime(doc.effective_from)}
                      </Cell>
                      <Cell>
                        <StatusCell doc={doc} />
                      </Cell>
                      <Cell className="whitespace-nowrap">
                        <span className="font-mono">{doc.chunk_count}</span>
                        <span className="ml-1 text-xs text-faint">
                          （正文 {doc.content_chars} 字）
                        </span>
                      </Cell>
                      <Cell className="text-right">
                        <div className="flex items-center justify-end gap-2">
                          <Button
                            size="sm"
                            variant="ghost"
                            data-testid="knowledge-toggle"
                            onClick={() => setExpanded(expanded === doc.id ? null : doc.id)}
                          >
                            {expanded === doc.id ? "收起" : "看切分"}
                          </Button>
                          {/* 低频操作（停用 / 恢复 / 重新处理）收进操作菜单：
                              原来三个按钮竖着堆在单元格里，行高和换行都被它们撑坏。 */}
                          {(doc.active || !doc.active) && (
                            <DropdownMenu.Root>
                              <DropdownMenu.Trigger asChild>
                                <button
                                  type="button"
                                  data-testid="knowledge-actions"
                                  aria-label={"更多操作：" + doc.title}
                                  className="rounded-md p-1.5 text-muted transition-colors duration-150 hover:bg-section hover:text-ink"
                                >
                                  <MoreHorizontal aria-hidden="true" className="h-4 w-4" />
                                </button>
                              </DropdownMenu.Trigger>
                              <DropdownMenu.Portal>
                                <DropdownMenu.Content
                                  align="end"
                                  sideOffset={4}
                                  className="fade-enter z-50 min-w-[9rem] rounded-lg border border-line bg-card p-1 text-sm shadow-pop"
                                >
                                  {doc.active && doc.status === "FAILED" && (
                                    <DropdownMenu.Item
                                      data-testid="knowledge-retry"
                                      disabled={retry.isPending}
                                      onSelect={() =>
                                        retry.mutate(doc.id, {
                                          onSuccess: () => toast.success("重新处理完成"),
                                          onError: (error) =>
                                            toast.error((error as Error).message),
                                        })
                                      }
                                      className="cursor-pointer rounded-md px-3 py-1.5 outline-none data-[highlighted]:bg-section"
                                    >
                                      {retry.isPending && retry.variables === doc.id
                                        ? "处理中…"
                                        : "重新处理"}
                                    </DropdownMenu.Item>
                                  )}
                                  {!doc.active && (
                                    <DropdownMenu.Item
                                      data-testid="knowledge-restore"
                                      disabled={restore.isPending}
                                      onSelect={() => handleRestore(doc)}
                                      className="cursor-pointer rounded-md px-3 py-1.5 outline-none data-[highlighted]:bg-section"
                                    >
                                      {restore.isPending && restore.variables === doc.id
                                        ? "恢复中…"
                                        : "恢复"}
                                    </DropdownMenu.Item>
                                  )}
                                  {doc.active && (
                                    <DropdownMenu.Item
                                      data-testid="knowledge-archive"
                                      className="cursor-pointer rounded-md px-3 py-1.5 text-danger outline-none data-[highlighted]:bg-danger-bg"
                                      onSelect={() => {
                                        setArchiveError(null);
                                        setArchiveTarget(doc);
                                      }}
                                    >
                                      停用…
                                    </DropdownMenu.Item>
                                  )}
                                </DropdownMenu.Content>
                              </DropdownMenu.Portal>
                            </DropdownMenu.Root>
                          )}
                        </div>
                      </Cell>
                    </Row>

                    {expanded === doc.id && (
                      <Row>
                        {/* `Cell` 不接受 `colSpan`，而这一格要横跨整行 —— 用原生 `<td>`。 */}
                        <td colSpan={DOC_COLUMNS.length} className="bg-section/40 px-3 py-3">
                          <ChunkPanel doc={doc} />
                        </td>
                      </Row>
                    )}
                  </Fragment>
                ))}
              </Table>
            </div>
            <Pagination
              page={safePage}
              pageSize={PAGE_SIZE}
              total={filtered.length}
              onChange={setPage}
            />
          </>
        )}

        <ErrorNote error={archive.error ?? restore.error} />

        <p className="mt-3 text-xs text-faint">
          检索只取每份 <span className="font-mono">source_key</span> 里「已生效 + 版本最高」的那一版：
          同一份制度传第 2 版时，第 1 版留在库里（可追溯），但不会被引用。
          <strong className="text-body">停用/归档的版本不参与检索</strong>。
        </p>
      </Card>

      {/* ---- 上传弹窗（表单与 testid 原样保留）---- */}
      <Dialog
        open={uploadOpen}
        onOpenChange={(next) => {
          if (!next && upload.isPending) return;
          if (!next) closeUpload();
          else setUploadOpen(true);
        }}
        width="lg"
        title="上传制度文档"
        description="上传后会做三件事：提取文本 → 切分成片段（带重叠）→ 算向量入库。同一份制度的新版本请用同一个 source_key、把版本号加一。"
        footer={
          <>
            <Button variant="ghost" disabled={upload.isPending} onClick={closeUpload}>
              取消
            </Button>
            <Button type="submit" form="knowledge-upload-form" data-testid="knowledge-submit" loading={upload.isPending}>
              {upload.isPending ? "上传并处理中…" : "上传"}
            </Button>
          </>
        }
      >
        <form id="knowledge-upload-form" onSubmit={submit} className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="文件" hint="支持哪些格式由后端判定，被拒时它会说明原因">
              <Input
                key={fileKey}
                data-testid="knowledge-file"
                type="file"
                onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              />
            </Field>
            <Field label="标题" hint="给人看的显示名；改标题不算换制度">
              <Input
                data-testid="knowledge-title"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                required
                maxLength={200}
                placeholder="例如：采购管理办法"
              />
            </Field>
            <Field
              label="source_key"
              hint="稳定标识：改标题不算换制度，改它才算换了一份；同一 source_key + 版本号只能有一份"
            >
              <Input
                data-testid="knowledge-source-key"
                className="font-mono"
                value={sourceKey}
                onChange={(event) => setSourceKey(event.target.value)}
                required
                maxLength={120}
                placeholder="PROCUREMENT-POLICY"
              />
            </Field>
            <Field
              label="版本号"
              hint="同一份制度的第几版；检索只取「当前生效的最高版本」"
            >
              <Input
                data-testid="knowledge-version"
                type="number"
                min={1}
                step={1}
                value={version}
                onChange={(event) => setVersion(event.target.value)}
                required
              />
            </Field>
            <Field label="生效时间" hint="留空 = 立即生效（服务端取当前时间）">
              <Input
                data-testid="knowledge-effective-from"
                type="datetime-local"
                value={effectiveFrom}
                onChange={(event) => setEffectiveFrom(event.target.value)}
              />
            </Field>
          </div>

          {localError && <p className="text-sm text-danger">{localError}</p>}
          <ErrorNote error={upload.error} />

          {upload.isSuccess && (
            <HintNote>
              上传成功，正在切分与算向量 —— 列表里那份文档的「处理中」变成「已就绪」才算真的可用
              （此页面会自动重查）。
            </HintNote>
          )}
        </form>
      </Dialog>

      {/* ---- 停用确认弹窗（原因必填；先展示历史引用影响范围）---- */}
      <ReasonConfirmDialog
        open={archiveTarget !== null}
        onOpenChange={(next) => {
          if (!next && archive.isPending) return;
          setArchiveTarget(null);
        }}
        title={
          archiveTarget
            ? "停用「" + archiveTarget.title + "」第 " + archiveTarget.version + " 版？"
            : "停用制度文档"
        }
        description={
          <div data-testid="knowledge-reference-count" className="text-xs text-muted">
            {references.isPending
              ? "正在检查历史引用…"
              : references.isError
                ? "历史引用读取失败；停用操作仍可继续。"
                : "被 " + (references.data?.reference_count ?? 0) + " 条历史回答引用。"}
          </div>
        }
        reasonLabel="停用原因（必填，会记入审计）"
        confirmLabel="确认停用"
        pending={archive.isPending && archive.variables?.id === archiveTarget?.id}
        error={archiveError}
        onConfirm={handleArchiveConfirm}
      />
    </>
  );
}

// ------------------------------------------------------------------ 行内小件

/** 状态格子：徽标 + **失败原因 / 未就绪的说明**。
 *  失败原因必须显示在列表里：它是用户唯一能自救的线索。 */
function StatusCell({ doc }: { doc: KnowledgeDoc }) {
  const style = DOC_STATUS_STYLE[doc.status] ?? { label: doc.status, tone: "neutral" as const };
  if (!doc.active) {
    return (
      <>
        <Badge tone="warning">已停用</Badge>
        <p className="mt-1 max-w-xs whitespace-pre-wrap text-xs text-muted">
          {doc.archive_reason ?? "没有填写停用原因"}
          {doc.archived_at ? "（" + formatDateTime(doc.archived_at) + "）" : ""}
        </p>
        <p className="mt-1 max-w-xs text-xs text-faint">原文与片段仍保留，恢复后重新参与检索。</p>
      </>
    );
  }
  return (
    <>
      <Badge tone={style.tone}>{style.label}</Badge>
      {doc.status === "FAILED" && (
        <p className="mt-1 max-w-xs whitespace-pre-wrap text-xs text-danger">
          {doc.failure_reason ?? "服务端没有给出失败原因"}
        </p>
      )}
      {doc.status === "PENDING" && (
        <p className="mt-1 max-w-xs text-xs text-muted">
          切分与向量化还没完成 —— 这期间它检索不到。
        </p>
      )}
      {doc.status === "READY" && doc.chunk_count === 0 && (
        <p className="mt-1 max-w-xs text-xs text-warning">
          一片都没切出来 —— 检索永远命中不到它。
        </p>
      )}
    </>
  );
}

/** 切分结果 + 技术详情。**这是"没检索到还是切碎了"的判据所在**：
 *  分片号（哪一片）、字符区间（在原文的哪一段）、原文（到底切成了什么）；
 *  向量模型从主表下沉到这里（2026-12）。 */
function ChunkPanel({ doc }: { doc: KnowledgeDoc }) {
  const chunks = useKnowledgeChunks(doc.id);
  const list = chunks.data ?? [];
  const average =
    list.length > 0
      ? Math.round(list.reduce((sum, chunk) => sum + chunk.length, 0) / list.length)
      : 0;

  return (
    <div className="space-y-2" data-testid="knowledge-chunks">
      <p className="text-xs text-muted">
        《{doc.title}》第 {doc.version} 版的切分结果
        {list.length > 0 ? "：共 " + list.length + " 片，平均每片 " + average + " 字" : ""}
        <span className="ml-2 font-mono text-faint">向量模型 {doc.embedding_model}</span>
      </p>

      {chunks.isPending && <Loading label="读取切分结果…" />}
      <ErrorNote error={chunks.error} />

      {chunks.data && list.length === 0 && (
        <EmptyState>
          这份文档一个片段都没有 —— 不是「问法不对」，是它没有可检索的内容
          （原文件可能是扫描件、或正文提取失败）。
        </EmptyState>
      )}

      {list.length > 0 && (
        <ul className="space-y-1.5">
          {list.map((chunk) => (
            <li key={chunk.chunk_no} className="rounded-lg border border-line bg-card">
              <p className="border-b border-line/60 px-3 py-1.5 text-xs text-muted">
                <span className="font-mono text-ink">第 {chunk.chunk_no} 片</span>
                <span className="ml-2 font-mono">
                  字符 {chunk.start_offset}–{chunk.end_offset}
                </span>
                <span className="ml-2">{chunk.length} 字</span>
              </p>
              <p className="whitespace-pre-wrap px-3 py-2 text-xs leading-relaxed text-body">
                {chunk.content}
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
