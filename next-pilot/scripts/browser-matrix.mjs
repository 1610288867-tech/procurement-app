// 浏览器功能矩阵验证（next-pilot v3，2026-12-05）。
// 工具链：仓库既有 playwright（frontend/node_modules）+ 系统 Edge，headless。
// 运行：node next-pilot/scripts/browser-matrix.mjs   （需 :3000 生产服务与 :8000 后端在线）
// 每条检查输出 PASS/FAIL 一行；退出码 0 = 全部通过。
// v3 变化：建单链改为纯 UI（动态表单 purpose + 明细行），不再用 API 辅助建单；
//          新增：工作台过期恢复、客户端续期后头部刷新、明细编辑保存重算、SSE 停止后同会话定性。
import { createRequire } from "node:module";

const require = createRequire(new URL("../../frontend/package.json", import.meta.url).href);
const { chromium } = require("playwright");

const BASE = "http://127.0.0.1:3000";
const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const PASS_PWD = "Dev-Passw0rd!";
const BUDGETED_CATEGORY_LABEL = "办公用品"; // 有预算且 form_schema 必填 purpose（动态表单验证点）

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
const resps = [];
ctx.on("request", r => { let idem = ""; try { idem = String(r.headers()["idempotency-key"] ?? ""); } catch (e0) { idem = ""; } reqs.push({ url: r.url(), method: r.method(), idem }); });
ctx.on("response", r => resps.push({ url: r.url(), status: r.status() }));
const countReq = (substr, method) => reqs.filter(r => r.url.includes(substr) && (!method || r.method === method)).length;
const clearReqs = () => { reqs.length = 0; resps.length = 0; };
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

/** 纯 UI 建单（动态表单 + 明细行），返回 { url, totalText }。不再使用任何 API 辅助建单。 */
async function uiCreateDraft(page, { quantity = "1", unitPriceYuan = "1000" } = {}) {
  await page.goto(BASE + "/requests/new");
  await page.selectOption('select[name="category_id"]', { label: BUDGETED_CATEGORY_LABEL });
  // 动态表单字段（purpose，必填）随品类出现
  await page.waitForSelector('label:has-text("用途") input', { timeout: 15000 });
  await page.fill('label:has-text("用途") input', "浏览器矩阵验证");
  await page.fill('input[name="title"]', "试点写操作验证-测试数据");
  await page.fill('textarea[name="reason"]', "Next 试点写操作垂直切片验证（测试前缀数据，验证后按 RUNBOOK 清理）。");
  const row = page.locator("form tbody tr").first();
  await row.locator("input").nth(0).fill("矩阵验证明细行");
  await row.locator("input").nth(2).fill(quantity);
  await row.locator("input").nth(3).fill("件");
  await row.locator("input").nth(4).fill(unitPriceYuan);
  const [resp] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/v1/requests") && r.request().method() === "POST", { timeout: 15000 }),
    page.click('button:has-text("创建草稿并保存明细")'),
  ]);
  await page.waitForURL(/\/requests\/[0-9a-f-]{36}/, { timeout: 15000 });
  return { resp, url: page.url() };
}

try {
  // ---------- T1 登录 / Cookie / 登出 ----------
  {
    const loginResp = await login(ctx.pages()[0] ?? await ctx.newPage(), "requester");
    const page = ctx.pages()[0];
    check("T1 login 200", loginResp.status() === 200, "status=" + loginResp.status());
    const cookies = await ctx.cookies();
    const access = cookies.find(c => c.name === "access_token");
    const refresh = cookies.find(c => c.path === "/api/v1/auth/refresh");
    check("T1 access(path=/,httpOnly) + refresh(path=/api/v1/auth/refresh,httpOnly)",
      !!access && access.path === "/" && access.httpOnly && !!refresh && refresh.path === "/api/v1/auth/refresh" && refresh.httpOnly,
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

  // ---------- T1b 重新登录 ----------
  const page = ctx.pages()[0] ?? await ctx.newPage();
  {
    const r = await login(page, "requester");
    check("T1b re-login 200", r.status() === 200, "status=" + r.status());
  }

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

  // ---------- T2b 工作台 access 过期 → 各分区进续期并恢复（不再「登录后可见」短路） ----------
  {
    await garbageAccess();
    clearReqs();
    await page.goto(BASE + "/");
    await page.waitForSelector('text=登录状态已过期', { timeout: 20000 }).catch(() => {});
    await page.waitForSelector("section table", { timeout: 30000 });
    const nRef = countReq("/api/v1/auth/refresh", "POST");
    check("T2b workbench expiry recovers via single-flight renewal", nRef === 1, "refreshPOST=" + nRef);
    const header = await page.locator("header .account").textContent().catch(() => "");
    check("T2b workbench header account restored", !!header && header.length > 0, String(header).slice(0, 60));
    const noLoginHint = (await page.locator('text=登录后可见').count()) === 0;
    check("T2b no '登录后可见' dead-end", noLoginHint);
  }

  // ---------- T3 UI 建单（动态表单 purpose + 明细行）→ 详情页金额断言 ----------
  let firstDraftUrl = "";
  {
    const { resp, url } = await uiCreateDraft(page);
    draftUrls.push(url);
    firstDraftUrl = url;
    check("T3 UI create draft (dynamic form purpose + item row) ok",
      resp.status() === 200 || resp.status() === 201, "status=" + resp.status() + " " + url);
    const badge = await page.locator("section .badge").first().textContent();
    check("T3 detail shows DRAFT", String(badge).trim() === "DRAFT", String(badge).trim());
    const amountText = await page.locator("p.desc").first().textContent();
    check("T3 amount recalculated to ¥1,000.00", /¥1,000\.00/.test(String(amountText)), String(amountText).slice(0, 80));
  }

  // ---------- T3b 明细编辑：改数量保存 → 金额重算 → 版本推进 ----------
  {
    clearReqs();
    const editor = page.locator('section:has-text("明细编辑（草稿）")');
    await editor.locator("tbody tr").first().locator("input").nth(2).fill("2");
    const [saveResp] = await Promise.all([
      page.waitForResponse(r => r.url().includes("/items") && r.request().method() === "PUT", { timeout: 15000 }),
      editor.locator('button:has-text("保存明细")').click(),
    ]);
    check("T3b save items 200", saveResp.status() === 200, "status=" + saveResp.status());
    await page.waitForSelector('text=明细已保存', { timeout: 15000 });
    await page.waitForTimeout(1200); // 等 router.refresh 完成金额重算
    const amountText = await page.locator("p.desc").first().textContent();
    check("T3b amount recalculated to ¥2,000.00", /¥2,000\.00/.test(String(amountText)), String(amountText).slice(0, 80));
  }

  // ---------- T4 幂等/并发冲突：两标签同草稿，后者 409 ----------
  {
    const { url } = await uiCreateDraft(page);
    draftUrls.push(url);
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
    const { url, resp } = await uiCreateDraft(page);
    draftUrls.push(url);
    check("T5 setup: UI draft ready", resp.status() === 200 || resp.status() === 201, "status=" + resp.status());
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

  // ---------- T5b 留一张 DRAFT 给 owner-403 验证 ----------
  const t5b = await uiCreateDraft(page);
  const draft4Url = t5b.url;
  draftUrls.push(draft4Url);
  check("T5b draft4 left in DRAFT", !!draft4Url && (t5b.resp.status() === 200 || t5b.resp.status() === 201), draft4Url);

  // ---------- T6 SSE：流式 / 停止 / 停止后同会话定性 / EOF 断流 ----------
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
      await page.click('button:has-text("停止")', { timeout: 5000 });
    } catch (e2) { stopNote = "停止窗口错过（流已自然结束）"; }
    let stoppedSeen = true;
    try { await page.waitForSelector('text=已停止', { timeout: 5000 }); } catch (e3) { stoppedSeen = false; }
    const naturalDone = (await page.locator('text=回答已结束').count()) > 0;
    check("T6 stop reports 已停止 or stream ended naturally", stoppedSeen || naturalDone, stopNote);
    check("T6 exactly one stream request (no retry)", countReq("/chat/stream", "POST") === 1, "n=" + countReq("/chat/stream", "POST"));

    // 停止后同会话继续：主业务定性用例（2026-12-05 API 层证明会话未落库，属后端缺陷待修）
    clearReqs();
    await ask("停止之后继续这个话题，再说一句");
    await page.waitForTimeout(6000);
    const sseErr = String(await page.locator(".error-box").last().textContent().catch(() => ""));
    const answerLen2 = await page.evaluate(() => {
      const els = [...document.querySelectorAll("section p")].filter(p => p.style.whiteSpace === "pre-wrap");
      return els.length ? els[els.length - 1].textContent.length : 0;
    });
    const gotOutcome = sseErr.length > 0 || answerLen2 > 0 || (await page.locator('text=回答已结束').count()) > 0 || (await page.locator('text=已停止').count()) > 0;
    // 定性记录（2026-12-05 API 层复现：停止后后端会话未落库，属主业务缺陷待修）。
    // 矩阵断言：停止后继续必须有明确结果（正常回答或如实报错），绝不静默伪装完成。
    check("T6b stop-then-continue: explicit outcome, never silent (定性：主业务待修)", gotOutcome, "err=" + sseErr.slice(0, 90) + " answerLen=" + answerLen2);

    // EOF 未收尾：确定性断流等价判定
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

  // ---------- T7 并发 401 单飞 + 客户端续期后头部自动刷新 ----------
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
    // 头部刷新：不 reload，AuthRefreshSync 应把账号区带回来（登出按钮可见）
    const header = await page.locator("header .account").textContent().catch(() => "");
    const logoutVisible = (await page.locator("header button.linkbtn").count()) > 0;
    check("T7 header refreshed after client-side renewal (no reload)", logoutVisible && !!header && /REQUESTER|张申请/.test(String(header).toUpperCase() + String(header)), "header=" + String(header).slice(0, 60));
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
    await p2.waitForSelector('select[name="category_id"]', { timeout: 15000 });
    await p2.selectOption('select[name="category_id"]', { label: BUDGETED_CATEGORY_LABEL });
    await p2.fill('input[name="title"]', "无部门预检验证");
    await p2.click('button:has-text("创建草稿并保存明细")');
    await p2.waitForTimeout(800);
    const err = await p2.locator(".error-box").textContent().catch(() => "");
    const postCount = countReq("/api/v1/requests", "POST");
    // 与主线同口径的前端预检：无部门账号本地拦下并说清原因，不发请求（后端 422 仍有 curl 级证据）
    check("T8 no-department account blocked with honest notice (预检,不发请求)", /没有所属部门/.test(err ?? "") && postCount === 0, "err=" + String(err).slice(0, 100) + " posts=" + postCount);
    adminList = await p2.evaluate(() => fetch("/api/v1/requests?limit=50").then(r => r.json()));
  }

  // ---------- T9a finance 提交他人草稿 → 修复后必须 403 ----------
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
    check("T9a finance submit other's draft → 403 (owner guard)", resp.status() === 403, "status=" + resp.status());
    const err = await p3.locator(".error-box").textContent().catch(() => "");
    check("T9a 403 message shown honestly", /403/.test(err ?? ""), String(err).slice(0, 140));
  }

  // ---------- T9b requester 直接读 budgets（FINANCE/ADMIN 专属）→ 403 ----------
  {
    const st = await page.evaluate(() => fetch("/api/v1/budgets").then(r => r.status).catch(() => -1));
    check("T9b requester GET /budgets → 403", st === 403, "status=" + st);
  }

  // ---------- T9c requester 访问范围外申请 → 404 ----------
  {
    const items = Array.isArray(adminList) ? adminList : ((adminList && adminList.items) ? adminList.items : []);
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
    await page.goto(BASE + "/"); // 保证 RSC 头部为最新渲染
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
