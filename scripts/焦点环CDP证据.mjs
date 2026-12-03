// 焦点环走查的自动化证据采集（不是人工走查的替代品——见 docs/焦点环人工走查清单.md）。
//
// 做的事：起一个独立无窗口 Edge（9222），登录后逐页 Tab 走查，
// 记录每个 :focus-visible 元素的计算样式（outline / box-shadow），
// 对"可聚焦但样式上看不到环"的控件点名，并给每页留截图。
// 人工判定（环在视觉上是否清晰）仍以清单文档的记录表为准。
//
// 用法（先确保前后端在跑）：
//     node scripts/焦点环CDP证据.mjs
// 输出：browser-screenshots/焦点环/ 下每页截图 + focus-ring-evidence.json

import { spawn } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const APP = "http://localhost:5173";
const PORT = 9222;
const CDP = "http://127.0.0.1:" + PORT;
const OUT_DIR = "browser-screenshots/焦点环";

const PAGES = [
  { key: "login", path: "/login", note: "登录页（未登录态）" },
  { key: "home", path: "/", note: "工作台" },
  { key: "suppliers", path: "/suppliers", note: "合格供应商（公众）" },
  { key: "admin-suppliers", path: "/admin/suppliers", note: "管理端供应商" },
  { key: "admin-budgets", path: "/admin/budgets", note: "预算管理" },
  { key: "admin-categories", path: "/admin/categories", note: "品类与审批策略" },
  { key: "admin-knowledge", path: "/admin/knowledge", note: "知识库" },
];
const TABS_PER_PAGE = 30;

function findEdge() {
  const candidates = [
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    join(process.env.LOCALAPPDATA || "", "Microsoft/Edge/Application/msedge.exe"),
  ];
  return candidates.find((p) => p && existsSync(p));
}

function startBrowser(edgePath, profile) {
  return spawn(edgePath, [
    "--headless=new", "--disable-gpu",
    "--remote-debugging-port=" + PORT,
    "--user-data-dir=" + profile,
    "--no-first-run", "--no-default-browser-check",
    "--window-size=1440,1000", "about:blank",
  ], { stdio: "ignore" });
}

async function waitForCdp(timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(CDP + "/json/version", { signal: AbortSignal.timeout(1500) });
      if (res.ok) return await res.json();
    } catch { /* 还没起来 */ }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error("Edge 调试端口没起来：" + PORT);
}

function connect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let seq = 0;
  const pending = new Map();
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(String(event.data));
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error("CDP " + (pending.get(msg.id)?.method || "?") + " -> " + msg.error.message + " params=" + JSON.stringify(msg.error.data || "").slice(0, 200)));
      else resolve(msg.result);
    }
  });
  const send = (method, params = {}, sessionId) =>
    new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { resolve, reject, method });
      const payload = { method, params, id };
      if (sessionId) payload.sessionId = sessionId;
      ws.send(JSON.stringify(payload));
    });
  // 没有超时的连接会把整条流程挂死（实测：残留实例占用端口时 open/error 都不来）
  const ready = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("WebSocket 连接超时（15 秒）")), 15000);
    ws.addEventListener("open", () => { clearTimeout(timer); resolve(); });
    ws.addEventListener("error", () => { clearTimeout(timer); reject(new Error("WebSocket 连接失败")); });
  });
  return { ready, send };
}

async function main() {
  const edge = findEdge();
  if (!edge) throw new Error("找不到 Edge");
  // 配置目录由调用方（shell）创建，路径用 FOCUS_PROFILE_DIR 传入——
  // 受限环境里 node 直接建删目录会被拒，而 shell 的建删是允许的。
  const profile = process.env.FOCUS_PROFILE_DIR || join(process.cwd(), ".tmp", "focus-ring-profile");
  if (!existsSync(profile)) throw new Error("浏览器配置目录不存在（先由 shell 创建）：" + profile);
  const proc = startBrowser(edge, profile);
  // 输出目录由调用方创建更好；这里兜底创建，受限环境下失败也不阻断（只丢截图）
  try { mkdirSync(OUT_DIR, { recursive: true }); } catch { /* 受限环境 */ }
  try {
    const version = await waitForCdp();
    const { ready, send } = connect(version.webSocketDebuggerUrl);
    await ready;

    // 页面级会话
    const targets = await (await fetch(CDP + "/json/list")).json();
    const page = targets.find((t) => t.type === "page");
    // 直连页面自己的调试 WebSocket（不走 attach/flatten，避免会话层差异）
    const { ready: pageReady, send: pageSendRaw } = connect(page.webSocketDebuggerUrl);
    await pageReady;
    const pageSend = (method, params) => pageSendRaw(method, params);

    await pageSend("Page.enable");
    await pageSend("Runtime.enable");

    const evaluate = async (expression) => {
      const r = await pageSend("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + " " + JSON.stringify(r.exceptionDetails.exception?.description || "").slice(0, 200));
      return r.result.value;
    };
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const goto = async (path) => {
      await pageSend("Page.navigate", { url: APP + path });
      await sleep(2500);
      // 不置前的话，无窗口页面不接收键盘事件，焦点不会移动
      await pageSend("Page.bringToFront");
      await sleep(200);
    };
    const pressTab = async () => {
      // Tab 不是字符键：rawKeyDown + keyUp 即可，多发的 char 帧会吞掉移动
      for (const type of ["rawKeyDown", "keyUp"]) {
        await pageSend("Input.dispatchKeyEvent", { type, key: "Tab", code: "Tab", windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9 });
      }
    };
    const shot = async (name) => {
      const r = await pageSend("Page.captureScreenshot", { format: "png" });
      try { writeFileSync(join(OUT_DIR, name + ".png"), Buffer.from(r.data, "base64")); } catch { console.log("  (受限环境：截图无法落盘) "); }
    };

    const evidence = { generated_at: new Date().toISOString(), viewport: "1440x1000", pages: [] };

    for (const p of PAGES) {
      await goto(p.path);
      // 登录页之后的页面若被路由守卫弹回登录页，先登录一次
      if (p.key !== "login" && (await evaluate("location.pathname")) === "/login") {
        await evaluate(`
          const u = document.querySelector('input[type="text"], input[autocomplete="username"]');
          const pw = document.querySelector('input[type="password"]');
          const set = (el, v) => { const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set; s.call(el, v); el.dispatchEvent(new Event('input', { bubbles: true })); };
          set(u, 'admin'); set(pw, 'Dev-Passw0rd!');
          const btn = [...document.querySelectorAll('button')].find((b) => /登录/.test(b.textContent || ''));
          if (btn) btn.click(); else throw new Error('没找到登录按钮');
        `);
        await sleep(2500);
        if ((await evaluate("location.pathname")) === "/login") throw new Error("登录失败，无法继续采集");
        await goto(p.path);
      }

      const rows = [];
      for (let i = 0; i < TABS_PER_PAGE; i++) {
        await pressTab();
        const info = await evaluate(`
          (() => {
            const el = document.activeElement;
            if (!el || el === document.body) return { skip: true };
            const cs = getComputedStyle(el);
            const visible = el.matches(':focus-visible');
            const outline = cs.outlineStyle + ' ' + cs.outlineWidth;
            const shadow = cs.boxShadow === 'none' ? '' : cs.boxShadow.slice(0, 60);
            const ringLikely = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || shadow !== '';
            return {
              skip: false, visible,
              tag: el.tagName.toLowerCase(),
              label: (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '').trim().slice(0, 30),
              outline, shadow, ringLikely,
            };
          })()
        `);
        if (!info?.skip) rows.push({ tab: i + 1, ...info });
      }
      const suspicious = rows.filter((r) => r.visible && !r.ringLikely);
      await shot(p.key);
      evidence.pages.push({ page: p.key, path: p.path, note: p.note, focusableWalked: rows.length, suspicious, rows });
      console.log("PAGE " + p.key + " 走查 " + rows.length + " 个控件，疑似无环 " + suspicious.length + " 个");
      for (const s of suspicious) console.log("  SUSPECT " + s.tag + " '" + s.label + "' outline=" + s.outline);
    }

    try { writeFileSync(join(OUT_DIR, "focus-ring-evidence.json"), JSON.stringify(evidence, null, 2)); } catch { console.log("(受限环境：JSON 证据无法落盘，仅打印汇总)"); }
    const total = evidence.pages.reduce((n, p) => n + p.suspicious.length, 0);
    console.log("DONE 疑似无环总数 " + total + "（机器判定，最终以人工走查为准）");
  } finally {
    proc.kill();
  }
}

// 总看门狗：任何环节卡死都在 4 分钟内退出，不留僵尸进程
setTimeout(() => {
  console.error("FOCUS_EVIDENCE_FAILED 总超时（240 秒）");
  process.exit(1);
}, 240000).unref();

main().catch((err) => {
  console.error("FOCUS_EVIDENCE_FAILED " + (err?.message || err));
  process.exit(1);
});
