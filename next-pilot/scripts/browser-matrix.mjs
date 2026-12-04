// 浏览器功能矩阵验证（next-pilot v2，2026-12-04）。
// 工具链：仓库既有 playwright（frontend/node_modules）+ 系统 Edge，headless。
// 运行：node next-pilot/scripts/browser-matrix.mjs   （需 :3000 生产服务与 :8000 后端在线）
// 每条检查输出 PASS/FAIL 一行；退出码 0 = 全部通过。
import { createRequire } from "node:module";

const require = createRequire(new URL("../../frontend/package.json", import.meta.url).href);
const { chromium } = require("playwright");

const BASE = "http://127.0.0.1:3000";
const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const PASS_PWD = "Dev-Passw0rd!";

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok, detail });
  console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  :: " + detail : ""));
}
function summary() {
  const fails = results.filter(r => !r.ok);
  console.log("\n==== SUMMARY " + (results.length - fails.length) + "/" + results.length + " passed ====");
  for (const f of fails) console.log("FAILED: " + f.name + " :: " + f.detail);
  return fails.length === 0;
}

const browser = await chromium.launch({ headless: true, executablePath: EDGE });
const ctx = await browser.newContext();
const reqs = [];
ctx.on("request", r => { let idem = ""; try { idem = String(r.headers()["idempotency-key"] ?? ""); } catch (e0) { idem = ""; } reqs.push({ url: r.url(), method: r.method(), idem }); });
const resps = [];
ctx.on("response", r => resps.push({ url: r.url(), status: r.status() }));
const countReq = (substr, method) => reqs.filter(r => r.url.includes(substr) && (!method || r.method === method)).length;
const clearReqs = () => { reqs.length = 0; };
const garbageAccess = () => ctx.addCookies([{ name: "access_token", value: "garbage-expired-for-matrix-test", domain: "127.0.0.1", path: "/", httpOnly: true, sameSite: "Lax" }]);
const draftUrls = [];

async function login(page, username) {
  await page.goto(BASE + "/login");
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', PASS_PWD);
  const [resp] = await Promise.all([
    page.waitForResponse(r => r.url().includes("/api/v1/auth/login"), { timeout: 15000 }),
    page.click('button[type="submit"]'),
  ]);
  await page.waitForURL(BASE + "/", { timeout: 15000 });
  return resp;
}
/** 试点建草稿表单没有明细输入，纯 UI 下提交必 422（见报告）。
 *  为验证提交链路本身，用同源 API 给草稿补一行明细（Setup，非被测行为）。 */
async function addItem(page, requestId, version) {
  return page.evaluate(async ([id, v]) => {
    const res = await fetch("/api/v1/requests/" + id + "/items", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: v, items: [{ name: "矩阵验证明细行", quantity: 1, unit: "件", unit_price_fen: 100000 }] }),
    });
    return res.status;
  }, [requestId, version]).catch(() => -2);
}
/** 选一个本部门有预算、且品类表单无必填字段的品类（试点表单不支持品类表单）。 */
async function pickBudgetedCategory(page) {
  return page.evaluate(async () => {
    const cats = await fetch("/api/v1/categories").then(r => r.json()).catch(() => []);
    const mine = await fetch("/api/v1/budgets/mine").then(r => (r.ok ? r.json() : [])).catch(() => []);
    const rows = Array.isArray(mine) ? mine : (mine && mine.items ? mine.items : []);
    const byId = new Set(rows.map(b => b.category_id).filter(Boolean));
    const list = Array.isArray(cats) ? cats : (cats && cats.items ? cats.items : []);
    const budgeted = list.filter(c => c.active && byId.has(c.id));
    const details = await Promise.all(budgeted.map(c => fetch("/api/v1/categories/" + c.id).then(r => r.json()).catch(() => null)));
    const clean = budgeted.filter((c, i) => {
      const d = details[i];
      const req = d && d.form_schema && Array.isArray(d.form_schema.required) ? d.form_schema.required : [];
      return req.length === 0;
    });
    return ((clean[0] || budgeted[0] || list.filter(c => c.active)[0]) || {}).id || "";
  }).catch(() => "");
}
/** API 建 Setup 草稿（试点 UI 建单不支持品类表单/明细，见报告缺口）：有预算品类 + purpose 表单数据 + 一行明细。 */
async function apiCreateDraft(page, categoryId) {
  const r0 = await page.evaluate(async (cid) => {
    const res = await fetch("/api/v1/requests", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ category_id: cid, title: "试点写操作验证-测试数据", reason: "Next 试点写操作垂直切片验证（测试前缀数据，验证后按 RUNBOOK 清理）。", form_data: { purpose: "浏览器矩阵验证" } }) });
    let id = "";
    try { const b = await res.json(); id = b && b.id ? b.id : ""; } catch (e11) { id = ""; }
    return { id, st: res.status };
  }, categoryId).catch(() => ({ id: "", st: -1 }));
  if (!r0.id) return { url: "", status: r0.st };
  const itemSt = await addItem(page, r0.id, 1);
  const url = BASE + "/requests/" + r0.id;
  await page.goto(url);
  return { url, status: itemSt };
}
async function createDraft(page, categoryId) {
  clearReqs();
  await page.goto(BASE + "/requests/new");
  if (categoryId) await page.selectOption('select[name="category_id"]', categoryId).catch(() => {});
  const [resp] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/v1/requests") && r.request().method() === "POST", { timeout: 15000 }),
    page.click('button[type="submit"]'),
  ]);
  console.log("CREATE status=" + resp.status());
  if (!(resp.status() === 200 || resp.status() === 201)) {
    const errText = String(await page.locator(".error-box").textContent().catch(() => ""));
    throw new Error("CREATE_DRAFT_FAILED status=" + resp.status() + " category=" + categoryId + " errBox=" + errText.slice(0, 160));
  }
  await page.waitForURL(/\/requests\/[0-9a-f-]{36}/, { timeout: 15000 });
  return { resp, url: page.url() };
}

try {
  // ---------- T1 登录 / Cookie / 登出 ----------
  {
    const loginResp = await login(ctx.pages()[0] ?? await ctx.newPage(), "requester");
    const page = ctx.pages()[0];
    check("T1 login 200", loginResp.status() === 200, "status=" + loginResp.status());
    // Playwright 新版不在 headers() 暴露 set-cookie；以下一条「浏览器实存 Cookie（含属性）」为转发证据
    const cookies = await ctx.cookies();
    const access = cookies.find(c => c.name === "access_token");
    const refresh = cookies.find(c => c.path === "/api/v1/auth/refresh");
    check("T1 access(path=/,httpOnly) + refresh(path=/api/v1/auth/refresh,httpOnly)",
      !!access && access.path === "/" && access.httpOnly && !!refresh && refresh.httpOnly,
      JSON.stringify(cookies.map(c => ({ n: c.name, p: c.path, h: c.httpOnly }))));
    const header = await page.locator("header .account").textContent().catch(() => "");
    check("T1 header shows requester account", !!header && header.length > 0, String(header).slice(0, 80));
    await page.waitForSelector("section table", { timeout: 15000 });
    check("T1 workbench partitions render", (await page.locator("table").count()) >= 1, "tables=" + (await page.locator("table").count()));

    clearReqs();
    const [logoutResp] = await Promise.all([
      page.waitForResponse(r => r.url().includes("/api/v1/auth/logout"), { timeout: 15000 }),
      page.click("header button.linkbtn"),
    ]);
    check("T1 logout 204", logoutResp.status() === 204, "status=" + logoutResp.status());
    await page.waitForURL(/\/login/, { timeout: 15000 });
    const after = await ctx.cookies();
    check("T1 logout clears both cookies", after.length === 0, JSON.stringify(after.map(c => c.name)));
    const me = await page.evaluate(() => fetch("/api/v1/auth/me").then(r => r.status));
    check("T1 /me 401 after logout", me === 401, "status=" + me);
  }

  // ---------- T1b 重新登录（后续用） ----------
  const page = ctx.pages()[0] ?? await ctx.newPage();
  {
    const r = await login(page, "requester");
    check("T1b re-login 200", r.status() === 200, "status=" + r.status());
  }

  const CATEGORY_ID = await pickBudgetedCategory(page);
  const mineStatus = await page.evaluate(() => fetch("/api/v1/budgets/mine").then(r => r.status).catch(() => -1));
  console.log("CATEGORY_ID=" + CATEGORY_ID + " budgetsMineStatus=" + mineStatus);

  // ---------- T2 RSC 401 → 单飞续期 → 重放（/requests/new） ----------
  {
    await garbageAccess();
    clearReqs();
    await page.goto(BASE + "/requests/new");
    await page.waitForSelector('select[name="category_id"]', { timeout: 25000 });
    const nRef = countReq("/api/v1/auth/refresh", "POST");
    check("T2 RSC renew: exactly 1 POST /auth/refresh", nRef === 1, "n=" + nRef);
    const failBox = await page.locator(".error-box").count();
    check("T2 renew did not land in failed state", failBox === 0, "error-box=" + failBox);
    const header = await page.locator("header .account").textContent().catch(() => "");
    check("T2 replayed RSC shows account again", !!header && header.length > 0, String(header).slice(0, 60));
  }

  // ---------- T3 前置：缺口复现——UI 建单在有预算品类上如实 422 ----------
  {
    await page.goto(BASE + "/requests/new");
    if (CATEGORY_ID) await page.selectOption('select[name="category_id"]', CATEGORY_ID).catch(() => {});
    const [respPre] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/v1/requests") && r.request().method() === "POST", { timeout: 15000 }),
      page.click('button[type="submit"]'),
    ]);
    const errPre = String(await page.locator(".error-box").textContent().catch(() => ""));
    check("T3pre UI create on budgeted category honestly 422 (缺口如实显示)", respPre.status() === 422 && /422/.test(errPre), "status=" + respPre.status() + " errBox=" + errPre.slice(0, 100));
  }

  // ---------- T3 写操作：提交链双击保护（草稿由 API Setup 提供） ----------
  {
    const { status: st3, url } = await apiCreateDraft(page, CATEGORY_ID);
    draftUrls.push(url);
    check("T3 setup: API draft+item ready", !!url && (st3 === 200 || st3 === 201), "item=" + st3 + " " + url);
    const badge = await page.locator("section .badge").first().textContent();
    check("T3 detail shows DRAFT", String(badge).trim() === "DRAFT", String(badge).trim());
    clearReqs();
    const btn = page.locator('button:has-text("提交审批")');
    await btn.waitFor({ state: "visible", timeout: 15000 });
    await btn.click({ timeout: 8000 }); // 第一击：提交发出
    const textWait = page.waitForSelector('text=已提交，进入审批。', { timeout: 25000 }).then(() => "submitted").catch(() => "missing");
    let secondErr = "";
    try { await btn.click({ timeout: 2500 }); } catch (e5) { secondErr = "第二击被拒（busy/已卸载）"; }
    const outcome3 = await textWait;
    const badgeAfter = String(await page.locator("section .badge").first().textContent().catch(() => "?")).trim();
    const lastSub3 = resps.filter(r => r.url.includes("/submit")).slice(-1)[0];
    const substanceOk = countReq("/submit", "POST") === 1 && lastSub3 && (lastSub3.status === 200 || lastSub3.status === 201) && badgeAfter !== "DRAFT";
    check("T3 double-click: single POST and state advances (双击保护)", substanceOk, "posts=" + countReq("/submit", "POST") + " secondClick=" + (secondErr ? "refused" : "accepted") + " badge=" + badgeAfter + " lastSubmit=" + (lastSub3 ? lastSub3.status : "?") + " hintVisible=" + outcome3);
    const subReqs3 = reqs.filter(r => r.url.includes("/submit"));
    const distinctKeys3 = new Set(subReqs3.map(r => r.idem)).size;
    check("T3 double-click: concurrent second fire (if any) must reuse idempotency key", subReqs3.length === 1 || (subReqs3.length === 2 && distinctKeys3 === 1), "posts=" + subReqs3.length + " distinctIdemKeys=" + distinctKeys3);
  }

  // ---------- T4 幂等/并发冲突：两标签同草稿，后者 409 ----------
  {
    const { url, status: st4 } = await apiCreateDraft(page, CATEGORY_ID);
    draftUrls.push(url);
    check("T4 setup: API draft+item ready", !!url && (st4 === 200 || st4 === 201), "item=" + st4 + " " + url);
    const page2 = await ctx.newPage();
    await page2.goto(url);
    clearReqs();
    const [s1] = await Promise.all([
      page.waitForResponse(r => r.url().includes("/submit") && r.request().method() === "POST", { timeout: 15000 }),
      page.click('button:has-text("提交审批")'),
    ]);
    check("T4 tab1 submit ok", s1.status() === 200 || s1.status() === 201, "status=" + s1.status());
    let t4ok = true;
    try { await page.waitForSelector('text=已提交，进入审批。', { timeout: 15000 }); } catch (e9) { t4ok = false; }
    check("T4 tab1 shows 已提交", t4ok, "s1=" + s1.status());
    let s2status = 0;
    if (t4ok) {
      const [s2] = await Promise.all([
        page2.waitForResponse(r => r.url().includes("/submit") && r.request().method() === "POST", { timeout: 15000 }),
        page2.click('button:has-text("提交审批")'),
      ]);
      s2status = s2.status();
    }
    check("T4 stale tab submit conflicts 409", s2status === 409, "status=" + s2status);
    const err = await page2.locator(".error-box").textContent().catch(() => "");
    check("T4 409 message shown honestly", /409/.test(err ?? ""), String(err).slice(0, 120));
    await page2.close();
  }

  // ---------- T5 写操作中的 401 → 单飞续期 → 幂等键复用重放 ----------
  {
    const { url, status: st5 } = await apiCreateDraft(page, CATEGORY_ID);
    draftUrls.push(url);
    check("T5 setup: API draft+item ready", !!url && (st5 === 200 || st5 === 201), "item=" + st5 + " " + url);
    await garbageAccess();
    clearReqs();
    await Promise.all([
      page.waitForResponse(r => r.url().includes("/submit") && r.request().method() === "POST", { timeout: 20000 }).catch(() => null),
      page.click('button:has-text("提交审批")'),
    ]);
    await page.waitForTimeout(4000); // 等 401→续期→重放 落定
    const subRespT5 = resps.filter(r => r.url.includes("/submit")).slice(-1)[0];
    let t5ui = true;
    try { await page.waitForSelector('text=已提交，进入审批。', { timeout: 20000 }); } catch (e10) { t5ui = false; }
    const badgeT5 = String(await page.locator("section .badge").first().textContent().catch(() => "?")).trim();
    const errBoxT5 = String(await page.locator(".error-box").textContent().catch(() => ""));
    const serverOk5 = subRespT5 && (subRespT5.status === 200 || subRespT5.status === 201);
    check("T5 submit after expiry succeeds via renewal replay", serverOk5 && (t5ui || badgeT5 !== "DRAFT"), "lastSubmit=" + (subRespT5 ? subRespT5.status : "none") + " ui=" + t5ui + " badge=" + badgeT5 + " errBox=" + errBoxT5.slice(0, 90));
    const nRef = countReq("/api/v1/auth/refresh", "POST");
    check("T5 renewal during write: exactly 1 refresh", nRef === 1, "n=" + nRef);
    check("T5 submit attempted twice (401 + replay)", countReq("/submit", "POST") === 2, "n=" + countReq("/submit", "POST"));
  }

  // ---------- T5b 留一张 DRAFT 给 403 测试 ----------
  const t5b = await apiCreateDraft(page, CATEGORY_ID);
  const draft4Url = t5b.url;
  draftUrls.push(draft4Url);
  check("T5b draft4 in DRAFT with item", !!draft4Url && (t5b.status === 200 || t5b.status === 201), "item=" + t5b.status + " " + draft4Url);

  // ---------- T6 SSE：流式 / 停止 / 断流 ----------
  {
    await page.goto(BASE + "/chat");
    const ask = async (q) => {
      await page.fill('input[name="q"]', q);
      await page.click('button[type="submit"]');
    };
    clearReqs();
    await ask("请尽量详细地说明采购金额分级审批的每一级规则、角色和依据，越长越好");
    await page.waitForSelector('button:has-text("停止")', { timeout: 20000 });
    await page.waitForTimeout(2500);
    const len1 = await page.evaluate(() => {
      const els = [...document.querySelectorAll("section p")].filter(p => p.style.whiteSpace === "pre-wrap");
      return els.length ? els[els.length - 1].textContent.length : 0;
    });
    check("T6 SSE deltas streaming", len1 > 0, "answerLen=" + len1);
    let stopNote = "";
    try {
      await page.waitForSelector('button:has-text("停止")', { timeout: 20000 });
      await page.click('button:has-text("停止")', { timeout: 3000 });
    } catch (e2) { stopNote = "停止窗口错过（流已自然结束）: " + String(e2).slice(0, 60); }
    const stoppedVisible = (await page.locator('text=已停止').count()) > 0;
    const naturalDone = (await page.locator('text=回答已结束').count()) > 0;
    check("T6 stop reports 已停止 or stream ended naturally", stoppedVisible || naturalDone, stopNote);
    check("T6 exactly one stream request (no retry)", countReq("/chat/stream", "POST") === 1, "n=" + countReq("/chat/stream", "POST"));

    clearReqs();
    await ask("再来一问：简述验收与付款的控制点");
    await page.waitForSelector('button:has-text("停止")', { timeout: 20000 });
    await page.waitForTimeout(2500);
    let offErr = "";
    let offObserved = false;
    try {
      await ctx.setOffline(true);
      await page.waitForSelector(".error-box", { timeout: 12000 });
      offErr = await page.locator(".error-box").last().textContent().catch(() => "");
      offObserved = true;
    } catch (e3) { offErr = "offline 12s 内未见 error-box（流未受离线仿真影响或已自然结束）"; }
    await ctx.setOffline(false);
    const naturalDone2 = (await page.locator('text=回答已结束').count()) > 0;
    check("T6 offline mid-stream honest outcome", offObserved || naturalDone2, String(offErr).slice(0, 110));

    // T6c 断流等价判定（确定性）：流在 done 帧前 EOF → 必须报「正文不完整」，不得把半截当完整
    await page.route("**/api/v1/chat/stream", route2 => route2.fulfill({
      status: 200,
      headers: { "content-type": "text/event-stream" },
      body: "event: meta\ndata: {\"session_id\":\"s-mock\"}\n\nevent: delta\ndata: {\"text\":\"半截正文\"}\n\n",
    }));
    clearReqs();
    await ask("断流模拟验证（矩阵）");
    await page.waitForSelector('text=不完整', { timeout: 15000 }).catch(() => {});
    const discErr = await page.locator(".error-box").last().textContent().catch(() => "");
    check("T6c EOF without done reports 正文不完整", /不完整/.test(discErr ?? ""), String(discErr).slice(0, 110));
    await page.unroute("**/api/v1/chat/stream");
    await page.waitForTimeout(1000);
  }

  // ---------- T7 并发 401 单飞计数（chat 挂载 fetch + 立即提问，refresh 延迟 2s） ----------
  {
    await ctx.route("**/api/v1/auth/refresh", async route => { await new Promise(r2 => setTimeout(r2, 2000)); await route.continue(); });
    await garbageAccess();
    clearReqs();
    await page.goto(BASE + "/chat");
    await page.fill('input[name="q"]', "并发续期计数验证（矩阵）");
    await page.click('button[type="submit"]');
    await page.waitForTimeout(7000);
    const nRef = countReq("/api/v1/auth/refresh", "POST");
    check("T7 concurrent 401s share exactly 1 refresh", nRef === 1, "n=" + nRef);
    await ctx.unroute("**/api/v1/auth/refresh");
  }

  // ---------- T8 admin（无部门）建草稿 → 422 如实显示 ----------
  const ctx2 = await browser.newContext();
  const p2 = await ctx2.newPage();
  let adminList = [];
  {
    await login(p2, "admin");
    check("T8 admin login ok", true, p2.url());
    clearReqs();
    await p2.goto(BASE + "/requests/new");
    const [resp] = await Promise.all([
      p2.waitForResponse(r => r.url().endsWith("/api/v1/requests") && r.request().method() === "POST", { timeout: 15000 }),
      p2.click('button[type="submit"]'),
    ]);
    check("T8 admin create rejected 422", resp.status() === 422, "status=" + resp.status());
    const err = await p2.locator(".error-box").textContent().catch(() => "");
    check("T8 422 shown honestly", /422/.test(err ?? ""), String(err).slice(0, 140));
    adminList = await p2.evaluate(() => fetch("/api/v1/requests?limit=50").then(r => r.json()));
  }

  // ---------- T9a finance 打开 requester 的 DRAFT 点提交（可见但无权 → 期望 403） ----------
  const ctx3 = await browser.newContext();
  const p3 = await ctx3.newPage();
  {
    await login(p3, "finance");
    await p3.goto(draft4Url);
    await p3.waitForSelector('button:has-text("提交审批")', { timeout: 15000 });
    const [resp] = await Promise.all([
      p3.waitForResponse(r => r.url().includes("/submit") && r.request().method() === "POST", { timeout: 15000 }),
      p3.click('button:has-text("提交审批")'),
    ]);
    check("T9a finance submit other's draft → 403", resp.status() === 403, "status=" + resp.status() + "（若非403如实验证）");
    const err = await p3.locator(".error-box").textContent().catch(() => "");
    check("T9a error box shown", !!err && err.length > 0, String(err).slice(0, 140));
  }

  // ---------- T9b requester 直接读 budgets（FINANCE/ADMIN 专属）→ 403 ----------
  {
    const st = await page.evaluate(() => fetch("/api/v1/budgets").then(r => r.status).catch(() => -1));
    check("T9b requester GET /budgets → 403", st === 403, "status=" + st);
  }

  // ---------- T9c requester 访问范围外申请 → 404 ----------
  {
    const items = Array.isArray(adminList) ? adminList : ((adminList && adminList.items) ? adminList.items : []);
    console.log("ADMIN_LIST_LEN=" + items.length);
    const candidates = items.filter(i => !String(i.title ?? "").includes("试点写操作验证"));
    let found404 = null;
    const tried = [];
    for (let k = candidates.length - 1; k >= 0 && !found404 && tried.length < 5; k--) {
      const cand = candidates[k];
      await page.goto(BASE + "/requests/" + cand.id);
      const eb = String(await page.locator(".error-box").textContent().catch(() => ""));
      tried.push(cand.code + (eb.includes("404") ? "=404" : "=visible"));
      if (eb.includes("404")) found404 = cand;
    }
    check("T9c detail 404 for out-of-scope request", !!found404, tried.join(" "));
  }

  // ---------- T10 收尾登出（requester） ----------
  {
    clearReqs();
    await page.goto(BASE + "/"); // 客户端续期后 RSC 头部不自动刷新（见报告），显式刷新拿回登出按钮
    const [logoutResp] = await Promise.all([
      page.waitForResponse(r => r.url().includes("/api/v1/auth/logout"), { timeout: 15000 }),
      page.click("header button.linkbtn"),
    ]);
    check("T10 logout 204", logoutResp.status() === 204, "status=" + logoutResp.status());
    await page.waitForURL(/\/login/, { timeout: 15000 });
    const after = await ctx.cookies();
    check("T10 cookies cleared", after.length === 0, JSON.stringify(after.map(c => c.name)));
  }

  const allPass = summary();
  console.log("\nDRAFT_URLS_CREATED:");
  for (const u of draftUrls) console.log("  " + u);
  await browser.close();
  process.exit(allPass ? 0 : 1);
} catch (e) {
  console.log("FATAL: " + (e && e.stack ? e.stack : String(e)));
  console.log("\nDRAFT_URLS_CREATED:");
  for (const u of draftUrls) console.log("  " + u);
  await browser.close().catch(() => {});
  process.exit(2);
}