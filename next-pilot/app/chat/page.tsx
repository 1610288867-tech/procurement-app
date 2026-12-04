"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { errorMessageOf, refreshOnce, sendWithRenewal } from "@/lib/auth-client";
import { asRecords, parseData, readNumber, readText, takeFrames } from "@/lib/sse";
import type { MessageOut, SessionOut } from "@/lib/generated/types.gen";

type Step = { round: number; kind: string; detail: string };
type Turn =
  | { kind: "history"; message: MessageOut }
  | {
      kind: "ask";
      question: string;
      answer: string;
      steps: Step[];
      status: "streaming" | "done" | "error" | "stopped";
      error: string | null;
    };

const STREAM_PATH = "/api/v1/chat/stream";

/** 制度助手垂直切片：会话列表 + 历史 + 流式提问 + 停止 + 断流。
 *  与 Vite Chat.tsx 同一套事件协议（meta/delta/step/done/error）；
 *  401 → 单飞续期后**只重放一次**（与主线 openStream 语义一致）。 */
export default function ChatPage() {
  const [sessions, setSessions] = useState<SessionOut[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [streaming, setStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    sendWithRenewal("/api/v1/chat/sessions").then(async (res) => {
      if (res.ok) setSessions((await res.json()) as SessionOut[]);
    });
  }, []);

  async function pickSession(id: string) {
    setSessionId(id);
    setTurns([]);
    const res = await sendWithRenewal(`/api/v1/chat/sessions/${id}/messages`);
    if (res.ok) {
      const messages = (await res.json()) as MessageOut[];
      setTurns(messages.map((m) => ({ kind: "history", message: m })));
    }
  }

  async function ask(question: string) {
    if (!question || streaming) return;
    setStreaming(true);
    setTurns((prev) => [...prev, { kind: "ask", question, answer: "", steps: [], status: "streaming", error: null }]);

    const controller = new AbortController();
    abortRef.current = controller;
    const patch = (fn: (t: Extract<Turn, { kind: "ask" }>) => Partial<Extract<Turn, { kind: "ask" }>>) =>
      setTurns((prev) => {
        const idx = prev.length - 1;
        const cur = prev[idx];
        if (cur?.kind !== "ask") return prev;
        return [...prev.slice(0, idx), { ...cur, ...fn(cur) }];
      });

    try {
      const init: RequestInit = {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({ question, session_id: sessionId }),
        signal: controller.signal,
      };
      let response = await fetch(STREAM_PATH, init);
      if (response.status === 401 && (await refreshOnce())) {
        response = await fetch(STREAM_PATH, init); // 只重放一次
      }
      if (!response.ok) {
        const message = await errorMessageOf(response);
        patch(() => ({ status: "error", error: `提问失败（${response.status}）：${message}` }));
        return;
      }
      if (!response.body) {
        patch(() => ({ status: "error", error: "服务端没有返回响应流。" }));
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let closed = false;

      const emit = (frame: { event: string; data: string }) => {
        const parsed = parseData(frame);
        if (!parsed.ok) {
          closed = true;
          patch(() => ({ status: "error", error: parsed.message }));
          return;
        }
        const record = parsed.value;
        if (frame.event === "meta" && readText(record.session_id)) {
          setSessionId(readText(record.session_id));
        } else if (frame.event === "delta") {
          patch(() => ({ answer: readText(record.text) }));
        } else if (frame.event === "step") {
          const step = { round: readNumber(record.round), kind: readText(record.kind), detail: readText(record.detail) };
          patch((t) => ({ steps: [...t.steps, step] }));
        } else if (frame.event === "done") {
          closed = true;
          patch(() => ({ status: "done" }));
        } else if (frame.event === "error") {
          closed = true;
          patch(() => ({ status: "error", error: readText(record.message) || "服务端返回了未知错误" }));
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
      buffer += decoder.decode();
      for (const frame of takeFrames(buffer + "\n\n").frames) emit(frame);

      if (!closed) {
        // 断流：没收尾就是断了，不能把半截回答当完整答案
        patch(() => ({ status: "error", error: "连接在回答结束前断开了：上面这段正文不完整。请重新提问。" }));
      }
    } catch (e) {
      const aborted = e instanceof Error && e.name === "AbortError";
      patch(() => aborted
        ? { status: "stopped", error: null }
        : { status: "error", error: String(e) });
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  }

  function stop() {
    abortRef.current?.abort();
  }

  return (
    <section className="card">
      <div className="row">
        <h2>制度助手</h2>
        <Link href="/">← 工作台</Link>
      </div>
      <p className="desc">SSE 流式：meta/delta/step/done；停止 = AbortController；断流会如实报"正文不完整"。</p>

      {sessions.length > 0 && (
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, flexWrap: "wrap" }}>
          {sessions.slice(0, 6).map((s) => (
            <button key={s.id} className={`linkbtn${s.id === sessionId ? " active" : ""}`} onClick={() => void pickSession(s.id)}>
              {s.title.slice(0, 18)}
            </button>
          ))}
        </div>
      )}

      <div style={{ marginTop: 10, display: "grid", gap: 10 }}>
        {turns.length === 0 && <p className="muted">还没有提问。</p>}
        {turns.map((t, i) =>
          t.kind === "history" ? (
            <div key={i}>
              <p><strong>{t.message.role === "USER" ? "问：" : "答："}</strong><span style={{ whiteSpace: "pre-wrap" }}>{t.message.content}</span></p>
            </div>
          ) : (
            <div key={i}>
              <p><strong>问：</strong>{t.question}</p>
              {t.steps.length > 0 && (
                <p className="muted">{t.steps.map((s) => `[R${s.round} ${s.kind}] ${s.detail}`).slice(-3).join("  ")}</p>
              )}
              <p style={{ whiteSpace: "pre-wrap" }}>{t.answer || (t.status === "streaming" ? "…" : "")}</p>
              {t.error && <p className="error-box">{t.error}</p>}
              {t.status === "stopped" && <p className="muted">已停止（回答不完整）。</p>}
              {t.status === "done" && <p className="muted">回答已结束。</p>}
            </div>
          ),
        )}
      </div>

      <form
        style={{ display: "flex", gap: 8, marginTop: 12 }}
        onSubmit={(e) => {
          e.preventDefault();
          const input = e.currentTarget.elements.namedItem("q") as HTMLInputElement;
          const q = input.value.trim();
          if (!q) return;
          input.value = "";
          void ask(q);
        }}
      >
        <input name="q" placeholder="例如：采购金额超过十万元需要谁审批？" style={{ flex: 1 }} disabled={streaming} />
        {streaming ? (
          <button type="button" onClick={stop}>停止</button>
        ) : (
          <button type="submit">提问</button>
        )}
      </form>
    </section>
  );
}
