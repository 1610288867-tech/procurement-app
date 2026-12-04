import { NextResponse } from "next/server";
import { BACKEND } from "@/lib/api";

// 唯一的转发点：登录 POST。它不是"读接口的转发层"——存在理由是
// FastAPI 下发的 HttpOnly 会话 Cookie 必须经应用域原样转给浏览器，
// 之后所有页面读取都由服务端直连 FastAPI 完成，不再经过这里。
export async function POST(request: Request) {
  const body = await request.text();
  const upstream = await fetch(BACKEND + "/api/v1/auth/login", {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json" },
    body,
  });
  const res = new NextResponse(upstream.body, { status: upstream.status });
  const setCookie = upstream.headers.get("set-cookie");
  if (setCookie) res.headers.append("set-cookie", setCookie);
  res.headers.set("content-type", upstream.headers.get("content-type") ?? "application/json");
  return res;
}
