/**
 * SSE 切帧与**安全** JSON 解析（纯函数，可单测）。
 * 与 frontend/src/lib/sse.ts 逐字同源（同口径：两栈共用同一份契约语义）。
 */

export type SseFrame = { event: string; data: string };

export type ParsedData =
  | { ok: true; value: Record<string, unknown> }
  | { ok: false; message: string };

export function takeFrames(buffer: string): { frames: SseFrame[]; rest: string } {
  const blocks = buffer.replace(/\r\n?/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? "";

  const frames: SseFrame[] = [];
  for (const block of blocks) {
    let name = "";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line === "" || line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      const raw = colon === -1 ? "" : line.slice(colon + 1);
      const value = raw.startsWith(" ") ? raw.slice(1) : raw;
      if (field === "event") name = value;
      else if (field === "data") dataLines.push(value);
    }
    if (dataLines.length > 0) {
      frames.push({ event: name === "" ? "message" : name, data: dataLines.join("\n") });
    }
  }
  return { frames, rest };
}

export function parseData(frame: SseFrame): ParsedData {
  let payload: unknown;
  try {
    payload = JSON.parse(frame.data) as unknown;
  } catch {
    return { ok: false, message: `服务端事件无法解析（event: ${frame.event}）—— 回答可能不完整` };
  }
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return { ok: false, message: `服务端事件不是对象（event: ${frame.event}）` };
  }
  return { ok: true, value: payload as Record<string, unknown> };
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export function asRecords(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

export function readText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function readNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}
