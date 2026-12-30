/** 制度助手页面：中断接续跑（2C.9 / #38）与未调用模型提示文案（2C.10 / #39）。
 *
 * 1. `describeUnmodelledReason` 按后端 `reason` 区分检索空/低分、闲聊能力说明、
 *    建单引导、本地兜底摘录、Agent 未调工具与未知原因，不再一律误报
 *    “制度中没有找到相关规定”。
 * 2. 流式回答在收到 `event: run`（含 `agent_run_id`）后点「停止」，回合显示「接续跑」；
 *    点击「接续跑」再次调用 `/api/v1/chat/stream` 并带上同一个 `run_id` 与 `session_id`。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { request } from "../api/client";
import Chat, { describeUnmodelledReason } from "./Chat";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    request: vi.fn(),
    refreshAccessToken: vi.fn().mockResolvedValue(false),
  };
});

function sseResponse(
  chunks: string[],
  options: { stayOpen?: boolean } = {},
): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      if (!options.stayOpen) {
        controller.close();
      }
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function Harness() {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Chat />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.mocked(request).mockImplementation(async (path: string) => {
    if (path === "/api/v1/chat/sessions") return [];
    throw new Error(`测试没准备的请求：${path}`);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("describeUnmodelledReason", () => {
  it("区分闲聊能力说明、建单引导、本地兜底、Agent 未调工具与真正无依据", () => {
    const smalltalk = describeUnmodelledReason("能力说明使用确定性话术，不调用模型", 0);
    expect(smalltalk.detail).not.toContain("制度中没有找到相关规定");
    expect(smalltalk.detail).toContain("功能说明");

    const draft = describeUnmodelledReason("建单引导使用确定性流程，不调用模型", 0);
    expect(draft.detail).not.toContain("制度中没有找到相关规定");
    expect(draft.detail).toContain("建单引导");

    const extractive = describeUnmodelledReason(
      "2 条片段达到阈值 0.5，调用模型；本次用**本地兜底**整理原文，未调用模型",
      2,
    );
    expect(extractive.detail).not.toContain("制度中没有找到相关规定");
    expect(extractive.detail).toContain("已检索到相关制度片段");

    const agentNoTool = describeUnmodelledReason(
      "已交给 Agent 处理，但它没有调用任何工具；本次用本地兜底回答",
      0,
    );
    expect(agentNoTool.detail).not.toContain("制度中没有找到相关规定");
    expect(agentNoTool.detail).toContain("业务工具");

    const empty = describeUnmodelledReason("检索结果为空，未调用模型", 0);
    expect(empty.detail).toContain("制度中没有找到相关规定");

    const low = describeUnmodelledReason(
      "检索到 3 条但全部低于相似度阈值 0.5（最高 0.312），未调用模型",
      3,
    );
    expect(low.detail).toContain("制度中没有找到相关规定");

    const missingAttr = describeUnmodelledReason(
      "问题问的量化要求在检索到的条文里没有（缺：质保金），未调用模型",
      2,
    );
    expect(missingAttr.detail).toContain("制度中没有找到相关规定");

    const unknown = describeUnmodelledReason("", 0);
    expect(unknown.summary).toBe("服务端没有给出原因");
    expect(unknown.detail).toBeNull();
  });
});

describe("制度助手页面（浏览器）", () => {
  it("停止中断的 Agent 运行后提供「接续跑」，点击时带上 run_id 与 session_id", async () => {
    const sentBodies: Record<string, unknown>[] = [];
    let callCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
        callCount += 1;
        sentBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        if (callCount === 1) {
          return new Response(
            new ReadableStream<Uint8Array>({
              start(controller) {
                const enc = new TextEncoder();
                controller.enqueue(
                  enc.encode(
                    'event: meta\ndata: {"session_id":"sess-1","sources":[],"used_model":true,"reason":"走 Agent"}\n\n',
                  ),
                );
                controller.enqueue(
                  enc.encode('event: run\ndata: {"agent_run_id":"run-123"}\n\n'),
                );
                controller.enqueue(
                  enc.encode(
                    'event: step\ndata: {"round":1,"kind":"tool_result","detail":"已查到 2 条申请","tool":"list_my_purchase_requests"}\n\n',
                  ),
                );
                init?.signal?.addEventListener("abort", () => {
                  controller.error(new DOMException("Aborted", "AbortError"));
                });
              },
            }),
            { status: 200, headers: { "Content-Type": "text/event-stream" } },
          );
        }
        return sseResponse([
          'event: meta\ndata: {"session_id":"sess-1","sources":[],"used_model":true,"reason":"续跑"}\n\n',
          'event: run\ndata: {"agent_run_id":"run-123"}\n\n',
          'event: delta\ndata: {"text":"这是续跑完成的结果。"}\n\n',
          'event: done\ndata: {"message_id":"msg-2","used_model":true,"reason":"续跑","agent_run_id":"run-123"}\n\n',
        ]);
      }),
    );

    render(<Harness />);
    await page.getByTestId("chat-input").fill("我有哪些申请？");
    await page.getByTestId("chat-send").click();

    await expect.element(page.getByText("已查到 2 条申请")).toBeInTheDocument();
    await page.getByTestId("chat-stop").click();

    await expect.element(page.getByText("已停止")).toBeInTheDocument();
    const resumeBtn = page.getByTestId("chat-resume");
    await expect.element(resumeBtn).toBeInTheDocument();
    await resumeBtn.click();

    await expect.element(page.getByText("这是续跑完成的结果。")).toBeInTheDocument();
    expect(sentBodies).toHaveLength(2);
    expect(sentBodies[0]).toEqual({ question: "我有哪些申请？", session_id: null });
    expect(sentBodies[1]).toEqual({
      question: "我有哪些申请？",
      session_id: "sess-1",
      run_id: "run-123",
    });
  });

  it("闲聊能力说明不误显示「制度中没有找到相关规定」", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        sseResponse([
          'event: meta\ndata: {"session_id":"sess-2","sources":[],"used_model":false,"reason":"能力说明使用确定性话术，不调用模型"}\n\n',
          'event: delta\ndata: {"text":"我可以帮你查制度与申请。"}\n\n',
          'event: done\ndata: {"message_id":"msg-1","used_model":false,"reason":"能力说明使用确定性话术，不调用模型"}\n\n',
        ]),
      ),
    );

    render(<Harness />);
    await page.getByTestId("chat-input").fill("你能做什么？");
    await page.getByTestId("chat-send").click();

    await expect.element(page.getByText("我可以帮你查制度与申请。")).toBeInTheDocument();
    await expect
      .element(page.getByText(/未调用模型：能力说明使用确定性话术/))
      .toBeInTheDocument();
    await expect
      .element(page.getByText(/确定性的功能说明/))
      .toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toContain("制度中没有找到相关规定");
  });
});
