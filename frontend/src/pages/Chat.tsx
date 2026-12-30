/** 制度助手（M11）：问采购制度，答案带出处；查不到就说查不到。
 *
 * ============================ 这一版的布局 ============================
 * 单会话界面（2026-12 改版）：左侧会话栏 + 右侧「统一消息流 + 固定输入区」。
 * 历史回放与新提问**连续排在同一个滚动区**里，输入区始终吸附在页面底部 ——
 * 选中旧会话后继续追问，不需要再"看历史、再去找继续对话的输入框"。
 *
 * ============================ 为什么手写 SSE 解析 ============================
 * 1. **`EventSource` 用不了**：它只能发 GET、不能带 JSON 请求体，也拿不到错误响应体 ——
 *    401/422 会被它悄悄变成"重连中"，用户看到的是一个转圈，而不是原因。
 *    而这条接口是 `POST /api/v1/chat/stream`，注定要自己发 `fetch`。
 * 2. **为一个页面引第三方解析库不划算**：SSE 的帧格式只做一件事 ——
 *    `event:` / `data:` 行、空行结尾。真正要小心的只有两条：
 *    "一个 chunk 里可能只有半个事件"、"一个事件可能跨 chunk"，
 *    那是 `takeFrames()` 三十行的事，而且它是个**纯函数**，比库更容易看懂。
 * 3. **`request()` 也用不了**：它会把响应体整个读成 JSON，而这里要的是流。
 *    代价是 401 续期要在 `openStream()` 里补一份最小的（那里写了为什么）。
 *
 * ============================ 为什么"未调用模型"要单独显示 ============================
 * `used_model=false` 时，正文是后端**写死**的一句「制度中没有找到相关规定。」——
 * 它不是模型的回答，而是一次**拒答**：检索没命中（或全部低于相似度阈值），所以压根没调模型。
 * 这件事必须让用户看出来，因为两种情况的下一步动作完全相反：
 *   - 模型看过制度后说没有 → 制度里确实没写，该去问人；
 *   - 系统根本没调模型   → 多半是**问法**与制度用词对不上，换个词再问一次就可能命中。
 *
 * ============================ 四条不肯让步的约定 ============================
 * 1. **只有收到 `done` 才算答完**：连接中途断掉时正文一定是残的，必须显式报错；
 * 2. **`sources` 只来自 `meta` 事件**：编号 `[1]` 与文档的对照关系只有服务端知道，
 *    正文里出现来源列表里**没有**的编号时标成红字（编造出处的样子）；
 * 3. **`meta` 先于正文到达**：引用卡片能在正文还没出来时就渲染出来；
 * 4. **历史只读回放**：历史与当前轮次的测试锚点分开（`chat-history` / `chat-turn`），
 *    继续追问只写入当前会话，不回改历史。
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { ApiError, refreshAccessToken, request } from "../api/client";
import type { ApiErrorBody } from "../api/client";
import type { ConfirmDraftOut, MessageOut, SessionOut } from "../api/generated/types.gen";
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  HintNote,
  Loading,
} from "../components/ui";
// SSE 切帧与安全 JSON 解析抽到 `lib/sse.ts`：它们是**纯逻辑**，放页面文件里没法单测。
import {
  asRecords,
  parseData,
  readNumber,
  readText,
  takeFrames,
  type SseFrame,
} from "../lib/sse";
import { formatDateTime } from "../lib/datetime";
import { normalizeCitationText } from "../lib/citationText";
import { formatFen } from "../lib/money";

// ================================================================ 类型（与后端形状一一对应）

/** 一条检索到的制度片段。**编号从 1 开始**，正文里的 `[1]` 指的就是它。 */
type ChatSource = {
  number: number;
  doc_title: string;
  doc_version: number;
  chunk_no: number;
  content: string;
  score: number;
};

/** `meta` 事件：正文一个字都还没来时，来源与"调没调模型"就已经定了。 */
type ChatMeta = {
  session_id: string;
  sources: ChatSource[];
  used_model: boolean;
  reason: string;
  /// 远端模型名（本地兜底时为 `null`）。`meta` 事件里有，回放路径里没有。
  model?: string | null;
};

/** 会话/历史普通 HTTP 类型由生成契约供给；SSE 帧类型仍留在本页。 */
type ChatSession = SessionOut;

/** 提问请求体。`session_id` 为 `null` = 新开一个会话；`run_id` 用于接续跑中断的 Agent 运行。 */
type ChatRequest = { question: string; session_id: string | null; run_id?: string | null };

/** 一个 Agent 步骤（`event: step`）：`tool_call`（正在查）与 `tool_result`（查完了）。 */
type AgentStep = {
  round: number;
  kind: string;
  detail: string;
  tool: string | null;
  /** 写工具预检出的**待人工确认的提案**：`draft` 与令牌必须原样保留 ——
   *  确认时后端会**逐字重算**令牌比对，少一个字段就确认不了。 */
  confirmation?: {
    action: string | null;
    proposal_id: string | null;
    draft: {
      title?: string;
      category_id?: string;
      category_name?: string;
      reason?: string | null;
      needed_on?: string | null;
      urgency?: string;
      form_data?: Record<string, unknown>;
      items?: {
        name?: string;
        spec?: string | null;
        quantity?: number;
        unit?: string;
        unit_price_fen?: number;
        amount_fen?: number;
      }[];
    } | null;
    confirmation_token: string | null;
  } | null;
};

/** SSE 帧解出来的事件。`error` 有两种来源：服务端的 `error` 事件，或半个 JSON。 */
type StreamEvent =
  | { kind: "meta"; meta: ChatMeta }
  | { kind: "run"; agent_run_id: string }
  | { kind: "delta"; text: string }
  | { kind: "step"; step: AgentStep }
  | {
      kind: "done";
      //: `done` 里的事实（可缺省）：`used_model` 由后端按"模型有没有真的被采用"算，
      //: 与 `meta` 的预报可能不同 —— 页面以这里为准（见 `parseFrame` 里那段说明）。
      used_model?: boolean;
      reason?: string;
      message_id?: string;
      agent_run_id?: string;
    }
  | { kind: "error"; message: string };

/** 一轮问答（前端的本地记录：后端没给消息 id，因为没有读历史的接口）。 */
type Turn = {
  seq: number;
  question: string;
  answer: string;
  meta: ChatMeta | null;
  /** 只有 `done` 才算 `done`；流断了是 `error`；用户主动停的是 `stopped`。 */
  status: "streaming" | "done" | "error" | "stopped";
  messageId: string | null;
  /** Agent 运行 id（由 `event: run` 或 `done` 带来），停止后可用于「接续跑」。 */
  agentRunId: string | null;
  error: Error | null;
  /** Agent 执行步骤（走 Agent 时才有）。保留完整列表，用户要知道"它到底查了哪些东西"。 */
  steps: AgentStep[];
};

const STREAM_PATH = "/api/v1/chat/stream";
const SESSIONS_KEY = ["chat", "sessions"] as const;

/** 空会话的示例问题：点一下就发送，替代大块虚线空框。 */
const EXAMPLE_QUESTIONS = [
  "多少钱的项目必须公开招标？",
  "采购申请需要经过哪些审批环节？",
  "供应商资质到期前要提前多久准备？",
];

/** 会话按「今天 / 近 7 天 / 更早」分组。**组内保持服务端顺序**（新的在前）——
 *  重排就得自己解析时间，而"哪个是最近的"是服务端更清楚的事。 */
function sessionGroup(session: ChatSession, startOfToday: Date): "today" | "week" | "older" {
  const created = new Date(session.created_at);
  if (created >= startOfToday) return "today";
  const sevenDaysAgo = startOfToday.getTime() - 6 * 86_400_000;
  if (created >= new Date(sevenDaysAgo)) return "week";
  return "older";
}

export default function Chat() {
  const client = useQueryClient();
  const sessions = useQuery({ queryKey: SESSIONS_KEY, queryFn: listSessions });

  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [streaming, setStreaming] = useState(false);
  // 本次访问里“由本页创建”的会话：它的全部消息已经活在 `turns` 里，
  // 不能再挂 `HistoryStream` —— 否则 meta 一到就去查库，此刻库里只有 USER 消息
  // （ASSISTANT 要等流结束才落库），会在流式回答上方渲染一条假的“这一轮没有回答”。
  const [localSessions, setLocalSessions] = useState<Set<string>>(() => new Set());

  const nextSeq = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  // 只有用户本来就在底部时才跟着滚。往上翻着看旧回答时被拽回来是最烦的。
  const atBottomRef = useRef(true);
  const endRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  // 离开页面就断开这条流。不 abort 的话请求会一直挂到服务端写完：
  // 既白烧一次模型调用，回来时还会看到一条"自己长出来"的回答。
  useEffect(() => () => abortRef.current?.abort(), []);

  // 新的一段文字进来时，如果用户没往上翻，就跟着滚到最新位置。
  useEffect(() => {
    if (atBottomRef.current) endRef.current?.scrollIntoView({ block: "end" });
  }, [turns]);

  // 输入框自动增高：一行时保持纤细，长问题最多长到 ~192px 再内部滚动。
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = String(Math.min(el.scrollHeight, 192)) + "px";
  }, [draft]);

  /** 停掉当前这条流。已经收到的字节留在页面上，并标成「已停止」。 */
  function stop() {
    abortRef.current?.abort();
  }

  /** 只改这一轮 —— 用序号定位，避免把上一轮的 delta 追加到这一轮上。 */
  function patchTurn(seq: number, change: (turn: Turn) => Turn) {
    setTurns((prev) => prev.map((turn) => (turn.seq === seq ? change(turn) : turn)));
  }

  /** 提问。`override` 用于「用同一句话重问」；`options.runId` 用于「接续跑」。 */
  async function ask(override?: string, options?: { runId?: string | null }) {
    const question = (override ?? draft).trim();
    if (question === "" || streaming) return;

    const seq = nextSeq.current;
    nextSeq.current += 1;
    setTurns((prev) => [
      ...prev,
      {
        seq,
        question,
        answer: "",
        meta: null,
        status: "streaming",
        error: null,
        steps: [],
        messageId: null,
        agentRunId: options?.runId ?? null,
      },
    ]);
    setDraft("");
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamAnswer(
        question,
        sessionId,
        controller.signal,
        {
          onMeta: (meta) => {
            patchTurn(seq, (turn) => ({ ...turn, meta }));
            // 会话是**第一次提问时**由服务端建的：把 id 记下来，下一问就是"继续追问"，
            // 同时让会话栏失效（这个新会话此刻才出现在列表里）。
            if (meta.session_id !== "" && meta.session_id !== sessionId) {
              setSessionId(meta.session_id);
              // 新会话标记为"本页创建"：它的历史就是当前 `turns`，不要去查库
              //（见 `localSessions` 的说明 —— 查库会拿到只有 USER 消息的中间态）。
              setLocalSessions((prev) => new Set(prev).add(meta.session_id));
              void client.invalidateQueries({ queryKey: SESSIONS_KEY });
            }
          },
          onRun: (agentRunId) => {
            if (agentRunId !== "") {
              patchTurn(seq, (turn) => ({ ...turn, agentRunId }));
            }
          },
          // 逐段追加就是"逐字出现"本身：**不加客户端打字机**。
          onDelta: (text) =>
            patchTurn(seq, (turn) => ({ ...turn, answer: turn.answer + text })),
          onStep: (step) =>
            patchTurn(seq, (turn) => ({ ...turn, steps: [...turn.steps, step] })),
          onError: (message) =>
            patchTurn(seq, (turn) => ({ ...turn, status: "error", error: new Error(message) })),
          onDone: (final) =>
            // 报过错之后又收到 done（理论上不会有）：**不能把错误擦掉**。
            patchTurn(seq, (turn) =>
              turn.status === "error"
                ? turn
                : {
                    ...turn,
                    status: "done",
                    messageId: final.message_id ?? turn.messageId,
                    agentRunId: final.agent_run_id ?? turn.agentRunId,
                    // ⚠️ 用 `done` 的事实覆盖 `meta` 的预报（实测踩到）：
                    // Agent 一个工具都没调时，后端退回本地兜底话术，`meta` 报的"用了模型"是错的。
                    meta: turn.meta
                      ? {
                          ...turn.meta,
                          used_model: final.used_model ?? turn.meta.used_model,
                          reason: final.reason ?? turn.meta.reason,
                        }
                      : turn.meta,
                  },
            ),
        },
        options?.runId ?? null,
      );
    } catch (error) {
      const normalized = toError(error);
      // 用户按了「停止」：这不是失败，别把红字的「未完成」扣在系统头上。
      if ((error as Error | undefined)?.name === "AbortError") {
        patchTurn(seq, (turn) => ({ ...turn, status: "stopped" }));
        return;
      }
      // ============================ 限流（429）要特殊对待 ============================
      // ① 输入已经被 setDraft("") 吃掉了：这里把它**还回输入框**（只在为空时还）。
      // ② 限流是"等一会儿就能成功"的状态，文案与操作都不同（见 `RateLimitNote`）。
      const limited =
        normalized instanceof ApiError &&
        (normalized.status === 429 || normalized.code === "CHAT_QUOTA_EXCEEDED");
      if (limited) {
        setDraft((current) => (current === "" ? question : current));
      }
      patchTurn(seq, (turn) => ({
        ...turn,
        status: "error",
        error: normalized,
      }));
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void ask();
  }

  /** 新建对话：清掉当前轮次与会话 id。流式回答中途禁用（见 SessionRail 的说明）。 */
  function startNewSession() {
    setSessionId(null);
    setTurns([]);
    setLocalSessions(new Set());
  }

  /** 选会话：选中再点一次 = 回到新对话；传 null 直接回到新对话。 */
  function pickSession(id: string | null) {
    if (id === null) {
      startNewSession();
      return;
    }
    setSessionId(id === sessionId ? null : id);
    setTurns([]);
    // 轮次已清空，此后这个会话的历史由 `HistoryStream` 从库里回放
    // —— "本页创建"的标记随之失效。
    setLocalSessions(new Set());
  }

  const currentTitle =
    sessions.data?.find((session) => session.id === sessionId)?.title ?? null;

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col md:flex-row">
      {/* ---- 会话栏（窄屏折叠进顶部入口，见 mainHeader）---- */}
      <aside className="scroll-light hidden w-60 shrink-0 flex-col gap-3 border-r border-line bg-card/60 px-3 py-4 md:flex">
        <Button
          data-testid="chat-new-session"
          disabled={streaming || sessionId === null}
          onClick={startNewSession}
          variant="ghost"
          block
        >
          + 新建对话
        </Button>
        <SessionRail query={sessions} sessionId={sessionId} onPick={pickSession} disabled={streaming} />
      </aside>

      {/* ---- 主区：会话标题 + 统一消息流 + 固定输入区 ---- */}
      <section className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-line px-4 md:px-6">
          <div className="flex min-w-0 items-baseline gap-3">
            <h1 className="truncate text-sm font-semibold text-ink">
              {currentTitle ?? "新对话"}
            </h1>
            <span className="hidden text-xs text-faint sm:block">
              问采购制度，答案带出处；查不到会明确说明。
            </span>
          </div>
          {/* 窄屏的会话入口：不用聊天组件的 testid，避免与桌面会话栏在 DOM 里重名 */}
          <select
            data-testid="chat-session-select"
            aria-label="选择历史会话"
            className="max-w-[45%] rounded-lg border border-line-strong bg-white px-2 py-1.5 text-xs text-ink md:hidden"
            value={sessionId ?? ""}
            disabled={streaming}
            onChange={(event) => {
              const value = event.target.value;
              setSessionId(value === "" ? null : value);
              setTurns([]);
              setLocalSessions(new Set());
            }}
          >
            <option value="">新对话</option>
            {(sessions.data ?? []).map((session) => (
              <option key={session.id} value={session.id}>
                {session.title}
              </option>
            ))}
          </select>
        </header>

        <div
          className="scroll-light min-h-0 flex-1 overflow-y-auto px-4 py-5 md:px-6"
          onScroll={(event) => {
            const el = event.currentTarget;
            atBottomRef.current =
              el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          <div className="mx-auto max-w-[760px]">
            {turns.length === 0 && sessionId === null ? (
              <EmptyWelcome
                onAsk={(question) => void ask(question)}
                disabled={streaming}
              />
            ) : (
              <>
                <p className="sr-only" aria-live="polite">
                  {streaming ? "助手正在回答" : "回答已结束"}
                </p>
                <div className="space-y-5" data-testid="chat-messages">
                  {sessionId !== null && !localSessions.has(sessionId) && (
                    <HistoryStream sessionId={sessionId} />
                  )}
                  {turns.map((turn, index) => {
                    const isLatest = index === turns.length - 1;
                    return (
                      <TurnView
                        key={turn.seq}
                        turn={turn}
                        isLatest={isLatest}
                        onRetry={streaming ? undefined : () => void ask(turn.question)}
                        onResume={
                          isLatest && !streaming && turn.agentRunId
                            ? () => void ask(turn.question, { runId: turn.agentRunId })
                            : undefined
                        }
                      />
                    );
                  })}
                </div>
                <div ref={endRef} />
              </>
            )}
          </div>
        </div>

        <form onSubmit={submit} className="shrink-0 border-t border-line bg-card px-4 py-3 md:px-6">
          <div className="mx-auto w-full max-w-[760px]">
            <div className="flex items-end gap-2 rounded-xl border border-line-strong bg-white px-3 py-2 transition-colors duration-150 focus-within:border-primary">
              <textarea
                ref={textareaRef}
                data-testid="chat-input"
                rows={1}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  // Enter 发送、Shift+Enter 换行；中文输入法选词不发送。
                  if (
                    event.key === "Enter" &&
                    !event.shiftKey &&
                    !event.nativeEvent.isComposing
                  ) {
                    event.preventDefault();
                    void ask();
                  }
                }}
                placeholder={EXAMPLE_QUESTIONS[0]}
                maxLength={500}
                className="max-h-48 min-h-[24px] w-full flex-1 resize-none bg-transparent text-sm leading-6 text-ink placeholder:text-faint"
              />
              {streaming ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="shrink-0"
                  data-testid="chat-stop"
                  onClick={stop}
                >
                  停止
                </Button>
              ) : (
                <Button
                  type="submit"
                  size="sm"
                  className="shrink-0"
                  data-testid="chat-send"
                  disabled={draft.trim() === ""}
                >
                  发送
                </Button>
              )}
            </div>
            <p className="mt-1.5 flex items-center justify-between text-xs text-faint">
              <span>Enter 发送 · Shift + Enter 换行 · 制度原词更容易检索到</span>
              <span className="tabular-nums">{draft.length} / 500</span>
            </p>
          </div>
        </form>
      </section>
    </div>
  );
}

// ------------------------------------------------------------------ 空会话

/** 空会话：居中的简短欢迎语 + 示例问题（点击即发送）。 */
function EmptyWelcome({
  onAsk,
  disabled,
}: {
  onAsk: (question: string) => void;
  disabled: boolean;
}) {
  return (
    <div className="flex flex-col items-center gap-4 py-14 text-center">
      <p className="text-lg font-semibold text-ink">问采购制度，答案带出处。</p>
      <p className="text-sm text-muted">从下面选一个常见问题，或直接在下方输入。</p>
      <div className="mt-1 flex w-full max-w-[520px] flex-col gap-2">
        {EXAMPLE_QUESTIONS.map((question) => (
          <button
            key={question}
            type="button"
            disabled={disabled}
            onClick={() => onAsk(question)}
            className="rounded-lg border border-line bg-card px-4 py-2.5 text-left text-sm text-body transition-colors duration-150 hover:border-line-strong hover:bg-section/60 disabled:opacity-50"
          >
            {question}
          </button>
        ))}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ 历史会话

/** 会话栏列表（桌面）。分「今天 / 近 7 天 / 更早」三组，组内保持服务端顺序。 */
function SessionRail({
  query,
  sessionId,
  onPick,
  disabled,
}: {
  query: { data?: ChatSession[]; isPending: boolean; isError: boolean; error: unknown };
  sessionId: string | null;
  onPick: (id: string | null) => void;
  disabled: boolean;
}) {
  if (query.isPending) return <Loading label="读取会话…" />;
  if (query.isError) return <ErrorNote error={query.error} />;

  const data = query.data ?? [];
  if (data.length === 0) {
    return <EmptyState>提第一个问题后会在这里形成历史会话。</EmptyState>;
  }

  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const groups: { key: "today" | "week" | "older"; label: string; items: ChatSession[] }[] = [
    { key: "today", label: "今天", items: [] },
    { key: "week", label: "近 7 天", items: [] },
    { key: "older", label: "更早", items: [] },
  ];
  for (const session of data) {
    const group = groups.find((g) => g.key === sessionGroup(session, startOfToday));
    if (group) group.items.push(session);
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pr-0.5" data-testid="chat-sessions">
      {groups
        .filter((group) => group.items.length > 0)
        .map((group) => (
          <div key={group.key} className="mb-3">
            <p className="px-2 pb-1 text-[11px] font-medium tracking-wide text-muted">
              {group.label}
            </p>
            <ul className="space-y-0.5">
              {group.items.map((session) => (
                <li key={session.id}>
                  <button
                    type="button"
                    data-testid="chat-session"
                    disabled={disabled}
                    aria-pressed={session.id === sessionId}
                    onClick={() => onPick(session.id)}
                    className={
                      "relative block w-full rounded-lg px-3 py-2 text-left transition-colors duration-150 disabled:opacity-50 " +
                      (session.id === sessionId
                        ? "bg-section font-medium text-ink before:absolute before:left-1 before:top-1/2 before:h-4 before:w-[3px] before:-translate-y-1/2 before:rounded-full before:bg-accent"
                        : "text-muted hover:bg-hover hover:text-ink")
                    }
                  >
                    <span className="block truncate text-sm">{session.title}</span>
                    <span className="mt-0.5 block text-xs text-faint">
                      {formatDateTime(session.created_at)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ))}
    </div>
  );
}

// ------------------------------------------------------------------ 历史回放（统一消息流的上半段）

/** 某个会话以前的消息（只读），直接渲染进主消息流。
 *
 * ============================ 两条不肯让步的地方 ============================
 * 1. **只读**：回放里不提供任何"重新提问/重试"的按钮。那一轮已经发生过了。
 * 2. **不挂当前轮的 testid**：回放内容走 `chat-history` / `chat-answer-history`，
 *    浏览器实测"取第一个 chat-answer"时才不会拿到旧回答。
 */
function HistoryStream({ sessionId }: { sessionId: string }) {
  const query = useQuery({
    queryKey: ["chat", "messages", sessionId],
    queryFn: () => listMessages(sessionId),
  });

  if (query.isPending) {
    return <Loading label="读取历史消息…" />;
  }
  if (query.isError) {
    return <ErrorNote error={query.error} />;
  }

  // 成对取出（USER 提问 + ASSISTANT 回答）。后端按 `seq` 正序返回，
  // 所以这里只做一次线性配对，不排序 —— 排序会把"服务端的顺序"这件事藏起来。
  const pairs: {
    question: string;
    answer: string | null;
    answerId: string | null;
    meta: ChatMeta | null;
  }[] = [];
  for (const message of query.data ?? []) {
    if (message.role === "USER") {
      pairs.push({
        question: message.content,
        answer: null,
        answerId: null,
        meta: null,
      });
    } else {
      const current = pairs[pairs.length - 1];
      // 没有对应的提问就不配对（数据异常时宁可少显示一轮，也不要自己编一个提问出来）
      if (!current) continue;
      current.answer = message.content;
      current.answerId = message.id;
      current.meta = {
        session_id: sessionId,
        sources: asRecords(message.sources ?? []).map(readSource),
        used_model: message.used_model,
        // 历史消息没有"当时为什么这么答"的完整原话，只有**引用校验的问题**是存下来的。
        // 有它就显示出来，没有就说明"历史消息" —— **不编一句看起来像当时的理由**。
        reason: message.citation_problems?.length
          ? "来源校验未通过：" + message.citation_problems.join("；")
          : "（历史消息：当时未留下「为什么这样答」的原文）",
        model: null,
      };
    }
  }

  if (pairs.length === 0) {
    return (
      <div data-testid="chat-history">
        <p className="text-sm text-muted">这个会话还没有问答。</p>
      </div>
    );
  }

  return (
    <div data-testid="chat-history">
      {pairs.map((pair, index) => (
        <div key={index} className="mb-5 space-y-2">
          <div className="ml-auto max-w-[85%] rounded-2xl bg-section px-4 py-2.5">
            <p className="whitespace-pre-wrap text-sm text-ink">{pair.question}</p>
          </div>
          <div className="w-full">
            {pair.answer === null ? (
              <p className="text-sm text-warning">
                这一轮没有回答（当时可能失败了，或回答还在生成中）。
              </p>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone="neutral">历史</Badge>
                  {pair.meta && !pair.meta.used_model && (
                    <Badge tone="warning">未调用模型</Badge>
                  )}
                </div>
                <div className="mt-1.5 break-words text-sm leading-[22px] text-body">
                  <AnswerBody
                    text={pair.answer}
                    sources={pair.meta?.sources ?? []}
                    testId="chat-history-answer"
                  />
                </div>
                {(pair.meta?.sources.length ?? 0) > 0 && (
                  <SourceList
                    sources={pair.meta?.sources ?? []}
                    testId="chat-history-sources"
                  />
                )}
                {pair.meta && !pair.meta.used_model && (
                  <p className="mt-1.5 text-xs text-muted">{pair.meta.reason}</p>
                )}
                {pair.answerId && (
                  <MessageFeedback messageId={pair.answerId} />
                )}
              </>
            )}
          </div>
        </div>
      ))}
      {/* 历史与新一轮之间的一条淡分隔：语义是"以上是以前的对话"。 */}
      <div className="mb-5 border-t border-dashed border-line" aria-hidden="true" />
    </div>
  );
}

function MessageFeedback({ messageId }: { messageId: string }) {
  const [pending, setPending] = useState(false);
  const [saved, setSaved] = useState<-1 | 1 | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(rating: -1 | 1) {
    setPending(true);
    setError(null);
    try {
      await saveFeedback(messageId, { rating });
      setSaved(rating);
    } catch (caught) {
      setError(toError(caught).message);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="mt-2 flex items-center gap-2" data-testid="chat-feedback">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        disabled={pending}
        onClick={() => void submit(-1)}
      >
        有问题
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        disabled={pending}
        onClick={() => void submit(1)}
      >
        有帮助
      </Button>
      {saved === -1 && <span className="text-xs text-warning">已记为坏例候选</span>}
      {saved === 1 && <span className="text-xs text-muted">已记录好评</span>}
      {error && <span className="text-xs text-danger">{error}</span>}
    </div>
  );
}

// ------------------------------------------------------------------ 一轮问答
/** 这一轮的失败是不是"被限流"（而不是真的出错）。判据同时看状态码与业务码：
 *  只看状态码的话，将来别处也用 429 就会被误判成问答限流。 */
function isRateLimited(error: Error | null): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 429 || error.code === "CHAT_QUOTA_EXCEEDED")
  );
}

/** 按后端返回的 `reason` 与来源条数生成「未调用模型」说明（2C.10 / #39）。
 *  只有检索为空、全低于阈值、或缺少量化属性时，正文才是固定话术「制度中没有找到相关规定」；
 *  闲聊、建单引导、本地兜底摘录等情况不能误写成“没找到规定”。 */
export function describeUnmodelledReason(
  reason: string,
  sourceCount: number,
): { summary: string; detail: string | null } {
  const trimmed = reason.trim();
  const summary = trimmed || "服务端没有给出原因";
  if (trimmed.includes("能力说明")) {
    return {
      summary,
      detail: "这是确定性的功能说明，没有检索制度，也没有调用模型。",
    };
  }
  if (trimmed.includes("建单引导")) {
    return {
      summary,
      detail: "这是确定性的建单引导流程，没有调用模型。",
    };
  }
  if (trimmed.includes("没有调用任何工具")) {
    return {
      summary,
      detail:
        "这次没有产生业务工具结果；如果确实要查个人申请或待办，可以写清条件后再试一次。",
    };
  }
  if (trimmed.includes("本地兜底")) {
    return {
      summary,
      detail:
        sourceCount > 0
          ? "已检索到相关制度片段，以上正文由本地规则从原文整理，不是模型生成的改写。"
          : "本次由本地规则直接返回，没有调用模型。",
    };
  }
  if (
    trimmed.includes("检索结果为空") ||
    trimmed.includes("低于相似度阈值") ||
    trimmed.includes("量化要求在检索到的条文里没有")
  ) {
    return {
      summary,
      detail:
        "这段正文是系统写死的「制度中没有找到相关规定」，不是模型的回答 —— 换成制度里的原词再问一次，通常就能检索到。",
    };
  }
  return {
    summary,
    detail: sourceCount > 0 ? "以上内容未由模型生成，可对照下方来源核对原文。" : null,
  };
}

function TurnView({
  turn,
  isLatest,
  onRetry,
  onResume,
}: {
  turn: Turn;
  isLatest: boolean;
  /** 「用这句话重问」——不传就不显示那个按钮（例如正在流式回答时） */
  onRetry?: () => void;
  /** 中断且拿到了 `agent_run_id` 时提供「接续跑」 */
  onResume?: () => void;
}) {
  const meta = turn.meta;
  // 未调用模型 = 按后端 `reason` 如实说明，不把所有情况都写成“没找到规定”
  const refused = meta !== null && !meta.used_model;
  const sources = meta?.sources ?? [];
  const limited = isRateLimited(turn.error);
  const unmodelled = refused
    ? describeUnmodelledReason(meta?.reason ?? "", sources.length)
    : null;

  return (
    <div className="space-y-2" data-testid="chat-turn" data-status={turn.status}>
      <div className="ml-auto max-w-[85%] rounded-2xl bg-section px-4 py-2.5">
        <p className="whitespace-pre-wrap text-sm text-ink">{turn.question}</p>
      </div>

      <div className="w-full">
        <div className="flex flex-wrap items-center gap-2">
          {refused && <Badge tone="warning">未调用模型</Badge>}
          {turn.status === "error" && <Badge tone="danger">未完成</Badge>}
          {turn.status === "stopped" && <Badge tone="neutral">已停止</Badge>}
          {turn.status === "streaming" && <span className="text-xs text-faint">正在回答…</span>}
        </div>

        {turn.status === "stopped" && (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
            <span>
              {onResume
                ? "回答没写完 —— 已生成的部分留在上面。可以「接续跑」复用已查过的步骤，也可以重问一次。"
                : "回答没写完 —— 已经生成的部分留在上面。需要完整答案可以重问一次。"}
            </span>
            {onResume && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                data-testid="chat-resume"
                onClick={onResume}
              >
                接续跑
              </Button>
            )}
          </div>
        )}

        {/* Agent 执行步骤放在正文**之前**：它是"回答出来之前发生了什么"。 */}
        {turn.steps.length > 0 && (
          <AgentSteps steps={turn.steps} running={turn.status === "streaming"} />
        )}

        {unmodelled && (
          <div className="mt-2">
            <HintNote>
              未调用模型：{unmodelled.summary}。
              {unmodelled.detail ? <> {unmodelled.detail}</> : null}
            </HintNote>
          </div>
        )}

        <div className={"mt-2 break-words text-sm leading-[22px] " + (refused ? "text-muted" : "text-body")}>
          {turn.status === "streaming" && turn.answer === "" && (
            <p className="mb-1 text-xs text-faint">正在检索制度…</p>
          )}
          <AnswerBody
            text={turn.answer}
            sources={sources}
            testId={isLatest ? "chat-answer" : "chat-answer-history"}
          />
          {/* 光标放在正文**外面**：否则取值时会多出一个 ▍，看起来像答案里混进了符号 */}
          {turn.status === "streaming" && turn.answer !== "" && (
            <span aria-hidden="true" className="ml-0.5 animate-pulse text-primary">
              ▍
            </span>
          )}
        </div>

        {sources.length > 0 && (
          <SourceList
            sources={sources}
            testId={isLatest ? "chat-sources" : "chat-sources-history"}
          />
        )}

        {isLatest && turn.status === "done" && turn.messageId && (
          <MessageFeedback messageId={turn.messageId} />
        )}

        {!refused && turn.status === "done" && sources.length === 0 && (
          <p className="mt-2 text-xs text-warning">
            这条回答没有任何来源 —— 正常情况下它不该出现，请把这句话连同问题一起反馈。
          </p>
        )}

        {limited ? (
          <RateLimitNote message={turn.error?.message} onRetry={onRetry} />
        ) : (
          turn.error && <ErrorNote error={turn.error} />
        )}
      </div>
    </div>
  );
}

/** 被限流时的提示（**不是**普通错误）：给"为什么/等多久"和「重问」入口，用 warning 色
 *  —— 限流是保护机制在正常工作，用错误色会让人以为功能坏了。 */
function RateLimitNote({
  message,
  onRetry,
}: {
  message?: string;
  onRetry?: () => void;
}) {
  return (
    <div
      className="mt-3 rounded-sm border border-warning/40 bg-warning-bg px-3 py-2 text-sm text-warning"
      data-testid="chat-rate-limit"
    >
      <p className="font-medium">提问太频繁，这条问题没有发出去</p>
      <p className="mt-1">
        {message ?? "服务端做了提问频率限制。"}
      </p>
      <p className="mt-1">
        你刚才那句话已经<strong>放回上面的输入框</strong>，稍等片刻可以直接再发一次。
      </p>
      {onRetry && (
        <div className="mt-2">
          <Button type="button" variant="ghost" size="sm" onClick={onRetry}>
            现在就用这句话重问
          </Button>
        </div>
      )}
    </div>
  );
}

/** 工具名 → 给用户看的中文标签。**故意不放进后端**：它是纯展示，改文案不该重发接口。
 *  没有映射的工具**原样显示工具名**（而不是"未知工具"）：
 *  新加工具时忘了加映射的表现应该是"看到一个英文名"，而不是"看到未知工具"。 */
const TOOL_LABELS: Record<string, string> = {
  list_my_purchase_requests: "查询采购申请",
  get_purchase_request: "查看申请详情",
  list_my_approval_todos: "查询我的待办",
  create_purchase_draft: "准备创建申请草稿",
  list_purchase_categories: "查询可用品类",
  preview_purchase_submission: "预演提交条件",
};

/** Agent 执行步骤列表：把"正在查什么 / 查到了什么"显示出来，等待才可理解。 */
function AgentSteps({ steps, running }: { steps: AgentStep[]; running: boolean }) {
  return (
    <ol className="mt-2 space-y-1" data-testid="chat-agent-steps">
      {steps.map((step, index) => {
        const isLast = index === steps.length - 1;
        const text =
          step.kind === "tool_call"
            ? "正在" + (TOOL_LABELS[step.tool ?? ""] ?? step.tool ?? "查询") + "…"
            : step.detail;
        // `tool_call` 还没回来时转圈，其余都是已完成的勾。
        // `guard`（护栏触发：超时/轮次用尽）用 warning 色，它需要用户注意。
        const isGuard = step.kind === "guard";
        const pending = step.kind === "tool_call" && isLast && running;
        const confirmation = step.confirmation;
        return (
          <li
            key={step.round + "-" + index}
            className="flex items-start gap-2 text-xs"
            data-testid={isGuard ? "chat-agent-guard" : "chat-agent-step"}
          >
            <span aria-hidden="true" className="mt-0.5 text-faint">
              {pending ? "◐" : "✓"}
            </span>
            <span className={isGuard ? "text-warning" : "text-muted"}>{text}</span>
            {/* 写工具是两段式：模型只能**准备**，落库必须人点这一下。 */}
            {confirmation?.confirmation_token &&
            confirmation.proposal_id &&
            confirmation.draft ? (
              <DraftConfirmCard
                draft={confirmation.draft}
                proposalId={confirmation.proposal_id}
                token={confirmation.confirmation_token}
              />
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

/** "确认创建"卡片：把 Agent 准备的草稿显示出来，等人点确认。
 *  确认后只提示结果，**不把草稿塞进会话**：真正建出来的那张单在"我的申请"里，
 *  这里再造一份前端状态，就会有两个事实来源。 */
function DraftConfirmCard({
  draft,
  proposalId,
  token,
}: {
  draft: NonNullable<NonNullable<AgentStep["confirmation"]>["draft"]>;
  proposalId: string;
  token: string;
}) {
  const [state, setState] = useState<"idle" | "sending" | "done" | "replayed" | "error">("idle");
  const [message, setMessage] = useState<string>("");

  async function confirm() {
    setState("sending");
    try {
      const result = await request<ConfirmDraftOut>("/api/v1/chat/confirm-draft", {
        method: "POST",
        body: JSON.stringify({
          confirmation_token: token,
          proposal_id: proposalId,
          // **原样回传**：后端会逐字重算令牌比对，改一个字段就会 404
          draft,
        }),
      });
      setState(result.replayed ? "replayed" : "done");
      setMessage(
        result.replayed
          ? "这张单已经建过了：" + result.code + "（重复确认不会建第二张）"
          : "已创建：" + result.code + " · " + result.title + " · 状态 " + result.status,
      );
    } catch (error) {
      setState("error");
      setMessage(toError(error).message);
    }
  }

  return (
    <div
      className="mt-1 w-full rounded border border-line bg-section p-2"
      data-testid="chat-draft-confirm"
    >
      <div className="text-xs text-muted">
        待确认的草稿（<span className="font-mono">还没有创建</span>）
      </div>
      <div className="mt-1 text-sm">
        <div>标题：{draft.title ?? "（未提供）"}</div>
        <div>品类：{draft.category_name ?? draft.category_id ?? "—"}</div>
        <div>需求日期：{draft.needed_on ?? "—"}</div>
        <div>紧急程度：{draft.urgency === "URGENT" ? "加急" : "普通"}</div>
        {draft.reason ? <div className="text-muted">说明：{draft.reason}</div> : null}
        {draft.form_data && Object.keys(draft.form_data).length > 0 ? (
          <div className="mt-1 text-muted">
            表单：
            {Object.entries(draft.form_data)
              .map(([key, value]) => key + "=" + String(value))
              .join("；")}
          </div>
        ) : null}
        <div className="mt-2 space-y-1">
          {(draft.items ?? []).map((item, index) => (
            <div key={String(item.name) + "-" + index} className="flex justify-between gap-3">
              <span>
                {item.name} {item.spec ? "· " + item.spec : ""} · {item.quantity}
                {item.unit}
              </span>
              <span className="font-mono">{formatFen(item.amount_fen ?? 0)}</span>
            </div>
          ))}
        </div>
        <div className="mt-1 text-right font-mono text-sm">
          合计{" "}
          {formatFen(
            (draft.items ?? []).reduce((sum, item) => sum + (item.amount_fen ?? 0), 0),
          )}
        </div>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <Button
          size="sm"
          data-testid="chat-draft-confirm-button"
          disabled={state === "sending" || state === "done" || state === "replayed"}
          onClick={confirm}
        >
          {state === "sending" ? "创建中…" : "确认创建"}
        </Button>
        {message ? (
          <span
            data-testid="chat-draft-confirm-result"
            className={state === "error" ? "text-xs text-danger" : "text-xs text-muted"}
          >
            {message}
          </span>
        ) : null}
      </div>
    </div>
  );
}

/** 正文 + 引用编号：`[1]` 能对上来源的用主色，对不上的标红（编造出处的样子）。 */
function AnswerBody({
  text,
  sources,
  testId,
}: {
  text: string;
  sources: ChatSource[];
  testId: string;
}) {
  const known = new Map(sources.map((source) => [source.number, source]));
  const parts: ReactNode[] = [];
  // 流式 delta 里可能是 `[M11PAGE-…]`；显示层用与落库相同的规则再归一一次。
  const normalized = normalizeCitationText(text, sources);
  // 每次渲染新建正则：带 `g` 的正则是有状态的（`lastIndex`），复用会漏掉匹配
  // 用 new RegExp 而不是字面量：字面量里的反斜杠在构建层容易被吞掉。
  // 每次渲染新建：带 g 的正则是有状态的（lastIndex），复用会漏掉匹配。
  const pattern = new RegExp("\\[(\\d+)\\]", "g");
  let cursor = 0;

  for (const match of normalized.matchAll(pattern)) {
    const at = match.index ?? 0;
    const digits = match[1] ?? "";
    if (at > cursor) parts.push(normalized.slice(cursor, at));
    const source = known.get(Number(digits));
    parts.push(
      <span
        key={at + "-" + digits}
        data-testid={source ? "chat-citation" : "chat-citation-unknown"}
        className={"font-mono " + (source ? "text-primary" : "text-danger")}
        title={
          source
            ? "《" + source.doc_title + "》第 " + source.doc_version + " 版 第 " + source.chunk_no + " 段"
            : "来源列表里没有这个编号 —— 可能是模型编造的出处"
        }
      >
        [{digits}]
      </span>,
    );
    cursor = at + (match[0]?.length ?? 0);
  }
  if (cursor < normalized.length) parts.push(normalized.slice(cursor));

  return (
    <p data-testid={testId} className="inline whitespace-pre-wrap">
      {parts}
    </p>
  );
}

/** 引用来源：答案下方的可展开条目，默认紧凑，需要核对支撑性时逐条读原文。 */
function SourceList({ sources, testId }: { sources: ChatSource[]; testId: string }) {
  return (
    <div className="mt-3 space-y-1.5" data-testid={testId}>
      <p className="text-xs text-muted">来源（正文 [n] 与编号对应，展开可核对原文）</p>
      <ul className="space-y-1.5">
        {sources.map((source) => (
          <li key={source.number}>
            <details className="rounded-lg border border-line bg-card">
              <summary className="cursor-pointer px-3 py-2">
                <span className="inline-flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
                  <span className="font-mono text-primary">[{source.number}]</span>
                  <span className="text-ink">{source.doc_title}</span>
                  <span className="text-muted">第 {source.doc_version} 版</span>
                  <span className="text-muted">第 {source.chunk_no} 段</span>
                  <span className="font-mono text-faint">
                    相似度 {source.score.toFixed(2)}
                  </span>
                </span>
              </summary>
              <p className="whitespace-pre-wrap border-t border-line px-3 py-3 text-xs leading-relaxed text-body">
                {source.content}
              </p>
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ------------------------------------------------------------------ 传输层

/** 会话列表。`request()` 那条路会处理 401 → 续期 → 重放，这里直接用它。 */
function listSessions(): Promise<ChatSession[]> {
  return request<ChatSession[]>("/api/v1/chat/sessions");
}

/** 历史消息类型由生成契约供给（批次 5）。 */
type ChatMessage = MessageOut;

function listMessages(sessionId: string): Promise<ChatMessage[]> {
  return request<ChatMessage[]>("/api/v1/chat/sessions/" + sessionId + "/messages");
}

type ChatFeedback = { rating: -1 | 1; comment?: string | null };

function saveFeedback(messageId: string, body: ChatFeedback): Promise<unknown> {
  return request(`/api/v1/chat/messages/${messageId}/feedback`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

type StreamHandlers = {
  onMeta: (meta: ChatMeta) => void;
  onRun?: (agentRunId: string) => void;
  onDelta: (text: string) => void;
  onStep?: (step: AgentStep) => void;
  /** 收尾。参数是 `done` 事件里的**事实**（可能缺省）。
   *  调用方应当用它覆盖 `meta.used_model`，否则徽标会与正文矛盾。 */
  onDone: (final: {
    used_model?: boolean;
    reason?: string;
    message_id?: string;
    agent_run_id?: string;
  }) => void;
  onError: (message: string) => void;
};

/** 发一次流式提问，返回**还没读**的 Response。
 *  `request()` 的"401 → 续期 → 重放"没法复用（它会把响应体读成 JSON），
 *  所以这里补一次最小实现。**只重放一次** —— 与 `client.ts` 的约定一致。 */
async function openStream(payload: ChatRequest, signal: AbortSignal): Promise<Response> {
  const init: RequestInit = {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(payload),
    signal,
  };

  let response = await fetch(STREAM_PATH, init);
  if (response.status === 401 && (await refreshAccessToken())) {
    response = await fetch(STREAM_PATH, init);
  }

  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
    // 后端不可达时，Vite 代理返回的是**空响应体的 500**，而不是连接错误。
    const unreachable = !body.error && [500, 502, 503, 504].includes(response.status);
    throw new ApiError(
      response.status === 401
        ? "登录状态已过期：刷新页面重新登录后再提问。"
        : (body.error?.message ??
          (unreachable
            ? "提问失败：" + response.status + " —— 后端可能没启动（先确认 uvicorn 在 8000 端口跑着）"
            : "提问失败：" + response.status)),
      response.status,
      body.error?.code,
      body.error?.request_id,
    );
  }
  return response;
}

/** 读一条流，沿途把事件交给调用方。
 *
 * 三个必须处理对的边界：
 * 1. **一个 chunk 里可能只有半个事件**（缓冲区留到下一轮）；
 * 2. **一个事件可能跨 chunk**（同一个缓冲区解决）；
 * 3. **流可能在没收到 `done` 时结束**：那就是断线，抛错，不把半截回答当完整答案。
 */
async function streamAnswer(
  question: string,
  sessionId: string | null,
  signal: AbortSignal,
  handlers: StreamHandlers,
  runId?: string | null,
): Promise<void> {
  const payload: ChatRequest = runId
    ? { question, session_id: sessionId, run_id: runId }
    : { question, session_id: sessionId };
  const response = await openStream(payload, signal);
  const body = response.body;
  if (!body) {
    throw new ApiError("服务端没有返回响应流（response.body 为空）", response.status);
  }

  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  /** 服务端明确说这一轮结束了（`done`）或者已经报过错。**没收尾就是断了。** */
  let closed = false;

  const emit = (frame: SseFrame) => {
    const event = parseFrame(frame);
    if (!event) return;
    if (event.kind === "meta") handlers.onMeta(event.meta);
    else if (event.kind === "run") handlers.onRun?.(event.agent_run_id);
    else if (event.kind === "delta") handlers.onDelta(event.text);
    else if (event.kind === "step") handlers.onStep?.(event.step);
    else if (event.kind === "done") {
      // ⚠️ `done` 不只是"可以收尾了"，它必须回调出去 —— 否则页面永远停在"正在回答…"。
      closed = true;
      handlers.onDone({
        used_model: event.used_model,
        reason: event.reason,
        message_id: event.message_id,
        agent_run_id: event.agent_run_id,
      });
    } else {
      closed = true;
      handlers.onError(event.message);
    }
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const cut = takeFrames(buffer);
    buffer = cut.rest;
    for (const frame of cut.frames) emit(frame);
  }

  // 收尾：① 解码器里可能压着半个多字节字符；② 最后一个事件后面可能没有空行。
  buffer += decoder.decode();
  for (const frame of takeFrames(buffer + "\n\n").frames) emit(frame);

  if (!closed) {
    throw new ApiError(
      "连接在回答结束前断开了：上面这段正文不完整。请重新提问。",
      0,
    );
  }
}

/** 把任意抛出物收敛成 Error（`ErrorNote` 只认 `.message`）。 */
function toError(error: unknown): Error {
  return error instanceof Error ? error : new Error(String(error));
}

// ------------------------------------------------------------------ 帧 → 页面事件

function readSource(record: Record<string, unknown>): ChatSource {
  return {
    number: readNumber(record.number),
    doc_title: readText(record.doc_title),
    doc_version: readNumber(record.doc_version),
    chunk_no: readNumber(record.chunk_no),
    content: readText(record.content),
    score: readNumber(record.score),
  };
}

/** 帧里的 `confirmation` → 有类型的对象。**缺字段一律返回 `null`**（宁可不显示按钮，
 *  也不给一个点了必然 404 的按钮）—— 与后端 `verify_confirmation` 的"逐字比对"是同一纪律。 */
function readConfirmation(value: unknown): AgentStep["confirmation"] {
  if (typeof value !== "object" || value === null) return null;
  const record = value as Record<string, unknown>;
  const draft = record.draft;
  const token = record.confirmation_token;
  const proposalId = record.proposal_id;
  if (typeof token !== "string" || token.length === 0) return null;
  if (typeof proposalId !== "string" || proposalId.length === 0) return null;
  if (typeof draft !== "object" || draft === null) return null;
  const d = draft as Record<string, unknown>;
  return {
    action: typeof record.action === "string" ? record.action : null,
    draft: {
      title: typeof d.title === "string" ? d.title : undefined,
      category_id: typeof d.category_id === "string" ? d.category_id : undefined,
      category_name: typeof d.category_name === "string" ? d.category_name : undefined,
      reason: typeof d.reason === "string" ? d.reason : null,
      needed_on: typeof d.needed_on === "string" ? d.needed_on : null,
      urgency: typeof d.urgency === "string" ? d.urgency : undefined,
      form_data:
        typeof d.form_data === "object" && d.form_data !== null
          ? (d.form_data as Record<string, unknown>)
          : {},
      items: Array.isArray(d.items)
        ? d.items.filter(
            (item): item is Record<string, unknown> =>
              typeof item === "object" && item !== null,
          )
        : [],
    },
    proposal_id: proposalId,
    confirmation_token: token,
  };
}

/** 帧 → 有类型的事件。未知事件名返回 `null`（丢弃而不是报错）：
 *  后端将来加事件（心跳、用量…）时前端不该崩。切帧与 JSON 解析在 `lib/sse.ts`
 *  （通用逻辑、有单测）；**这里只负责业务字段的解读**。 */
function parseFrame(frame: SseFrame): StreamEvent | null {
  const parsed = parseData(frame);
  if (!parsed.ok) {
    // 解析失败**不静默跳过**：跳过等于把缺失的那段正文当成没发生过。
    return { kind: "error", message: parsed.message };
  }
  const record = parsed.value;

  if (frame.event === "meta") {
    return {
      kind: "meta",
      meta: {
        session_id: readText(record.session_id),
        sources: asRecords(record.sources).map(readSource),
        used_model: record.used_model === true,
        reason: readText(record.reason),
      },
    };
  }
  if (frame.event === "run") {
    return { kind: "run", agent_run_id: readText(record.agent_run_id) };
  }
  if (frame.event === "delta") return { kind: "delta", text: readText(record.text) };
  if (frame.event === "step") {
    return {
      kind: "step",
      step: {
        round: readNumber(record.round),
        kind: readText(record.kind),
        detail: readText(record.detail),
        tool: typeof record.tool === "string" ? record.tool : null,
        confirmation: readConfirmation(record.confirmation),
      },
    };
  }
  if (frame.event === "done") {
    // ⚠️ `done` 里带的是"事实"，`meta` 里的是"预报"（实测踩到）。
    return {
      kind: "done",
      used_model: typeof record.used_model === "boolean" ? record.used_model : undefined,
      reason: readText(record.reason) || undefined,
      message_id: readText(record.message_id) || undefined,
      agent_run_id: readText(record.agent_run_id) || undefined,
    };
  }
  if (frame.event === "error") {
    return {
      kind: "error",
      message: readText(record.message) || "服务端返回了未知错误",
    };
  }
  return null;
}
