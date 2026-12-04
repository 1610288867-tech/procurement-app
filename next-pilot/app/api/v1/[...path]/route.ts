import { NextRequest, NextResponse } from "next/server";

// /api/v1/* 的唯一转发层（等价于 Vite 版的 server.proxy /api）。
// 为什么必须存在：FastAPI 下发的 HttpOnly Cookie 必须经本应用域才能落浏览器，
// 且浏览器直连 8000 会被 CORS 挡住。除它之外没有第二个转发层。
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const BACKEND = process.env.BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

/** 逐跳头不转发；cookie、content-type、accept、Idempotency-Key 等原样转发。 */
const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "transfer-encoding",
  "te",
  "trailer",
  "upgrade",
  "host",
  "content-length",
  "accept-encoding",
]);

async function proxy(request: NextRequest) {
  const target = BACKEND + request.nextUrl.pathname + request.nextUrl.search;

  const headers = new Headers();
  for (const [key, value] of request.headers) {
    if (HOP_BY_HOP.has(key.toLowerCase())) continue;
    headers.append(key, value);
  }

  const method = request.method;
  const body =
    method === "GET" || method === "HEAD" ? undefined : await request.arrayBuffer();

  let upstream: Response;
  try {
    upstream = await fetch(target, { method, headers, body, cache: "no-store", redirect: "manual" });
  } catch {
    return NextResponse.json(
      { error: { code: "BACKEND_UNREACHABLE", message: "后端不可达（确认 uvicorn 在 8000 端口）" } },
      { status: 502 },
    );
  }

  const res = new NextResponse(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
  });
  for (const [key, value] of upstream.headers) {
    if (HOP_BY_HOP.has(key.toLowerCase()) || key.toLowerCase() === "set-cookie") continue;
    res.headers.append(key, value);
  }
  // ============================ 多 Cookie 的关键一行 ============================
  // headers.get("set-cookie") 会把多条 Set-Cookie 用逗号拼成一个字符串，
  // Expires 的逗号会把它搅碎（这正是试点 v1 只转发到一条 Cookie 的根因）。
  // getSetCookie() 逐条取回（login 两条 / refresh 一条 / logout 两条删除头），
  // 每条独立 append，HttpOnly / SameSite / Path / Max-Age 原样保留。
  for (const cookie of upstream.headers.getSetCookie()) {
    res.headers.append("set-cookie", cookie);
  }
  return res;
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
export const HEAD = proxy;
export const OPTIONS = proxy;
