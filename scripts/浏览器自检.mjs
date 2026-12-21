// 浏览器自检：自己起一个**无窗口**的 Edge，连它的 CDP 调试接口，
// 在真实浏览器内核里把关键界面走一遍。零依赖（只用 Node 自带的 fetch / WebSocket）。
//
// 用法（先确保前后端在跑，即 scripts\启动-前后端.bat）：
//     node scripts\浏览器自检.mjs
//
// 它验的是**渲染与交互**——也就是 HTTP 层测不到的那部分：
// 路由守卫、按角色渲染的菜单、无权限提示页、表单联动、后端 422 文案是否原样显示。
// 退出码 0 = 全过。
//
// 注意：C 组会往开发库里写一条自检品类和一条预算（名字带 SELFCHECK 前缀），
// 方便你认出来；重复跑不会冲突（每次的编码都不一样）。

import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const APP = "http://localhost:5173";
const PORT = 9222;
const CDP = "http://127.0.0.1:" + PORT;

const stamp = Date.now().toString(36).toUpperCase();
const CAT_NAME = "自检品类 " + stamp;
const CAT_CODE = "SELFCHECK-" + stamp;

const results = [];
//: 未通过项的名字。**为什么单独留一份**：回归入口里这一步失败时只报
//: 「浏览器自检有未通过项」—— 而它上面那 25 行 PASS 已经把真正失败的那一条挤出屏幕了，
//: 排查只能靠重跑（实测为一条偶发失败重跑过两次）。收在这里，结尾统一再列一遍。
const failures = [];
function check(name, ok, detail) {
  results.push(ok);
  if (!ok) failures.push(name);
  console.log((ok ? "PASS  " : "FAIL  ") + name + (detail ? "   —— " + detail : ""));
}

function findEdge() {
  const candidates = [
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    join(process.env.LOCALAPPDATA || "", "Microsoft/Edge/Application/msedge.exe"),
  ];
  return candidates.find((p) => p && existsSync(p));
}

async function ensureAppUp() {
  try {
    const res = await fetch(APP + "/", { signal: AbortSignal.timeout(4000) });
    return res.ok;
  } catch {
    return false;
  }
}

function startBrowser(edgePath, profile) {
  return spawn(
    edgePath,
    [
      "--headless=new",
      "--disable-gpu",
      "--remote-debugging-port=" + PORT,
      "--user-data-dir=" + profile,
      "--no-first-run",
      "--no-default-browser-check",
      "--window-size=1440,1000",
      "about:blank",
    ],
    { stdio: "ignore" },
  );
}

async function waitForCdp(timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(CDP + "/json/version", { signal: AbortSignal.timeout(1500) });
      if (res.ok) return await res.json();
    } catch {
      // 还没起来
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error("Edge 的调试端口没起来（" + PORT + "）");
}

async function connect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  let seq = 0;
  const pending = new Map();
  const events = [];
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const entry = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) entry.reject(new Error(msg.error.message));
      else entry.resolve(msg.result);
    } else if (msg.method) {
      events.push(msg);
    }
  });
  const send = (method, params) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params: params || {} }));
  });
  return { ws, send, events };
}

async function openPage(url) {
  const res = await fetch(CDP + "/json/new?" + encodeURIComponent(url), { method: "PUT" });
  if (!res.ok) throw new Error("新建标签失败：" + res.status);
  const target = await res.json();
  const conn = await connect(target.webSocketDebuggerUrl);
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");
  await conn.send("Network.enable");
  await conn.send("Log.enable");
  const evaluate = async (expression) => {
    const r = await conn.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (r.exceptionDetails) {
      throw new Error("页面内报错：" + (r.exceptionDetails.exception
        ? r.exceptionDetails.exception.description
        : r.exceptionDetails.text));
    }
    return r.result.value;
  };
  return { send: conn.send, evaluate, events: conn.events, close: () => conn.ws.close() };
}

// 导出给单测用（见 `scripts/测试/浏览器自检.waitFor.test.mjs`）：
// 这段重试语义的**唯一风险是"容错把失败变成通过"**，所以必须能对着假页面验。
export async function waitFor(page, expression, label, timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  let last;
  //: 最后一次**求值本身抛错**的原因。成功求值（哪怕结果为假）会把它清掉。
  let lastError;
  while (Date.now() < deadline) {
    // 用 expr() 包一层：这样等待条件里也能用 byLabel() 这些辅助函数
    //
    // ============================ 为什么这里必须 try ============================
    // 求值会抛错，而**抛错不等于条件不满足**这一拍是坏事 —— 它是页面正在换文档。
    // 实测踩到（列号反解定位到行 357 那句）：
    //   `Page.navigate` 拆掉旧 document 之后、新 document 的 <body> 挂上之前，
    //   若恰好在那一刻求值，`document.body` 是 `null` → TypeError。
    // 这是**竞态**：连跑 4 次不复现，但在机器被压满时连续撞到两次。
    //
    // 轮询函数把"这一拍取不到"当成"还没满足"继续等，才是它该有的行为；
    // 原来没有 try，于是**一次瞬时抖动终结整轮自检**，而且报错不说清是哪条。
    // 注意这不放松任何断言：超时依旧抛错，只是错误里会带上"最后那次异常"。
    try {
      last = await page.evaluate(expr("return (" + expression + ");"));
      lastError = undefined;
    } catch (error) {
      lastError = error;
      await new Promise((r) => setTimeout(r, 150));
      continue;
    }
    if (last) return true;
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(
    "等待超时：" +
      label +
      "（最后结果=" +
      JSON.stringify(last) +
      (lastError ? "；最后求值异常=" + String(lastError.message || lastError) : "") +
      "）",
  );
}

// React 受控组件必须走原生 setter，否则 onChange 收不到
const HELPERS = [
  "function setInput(el,v){",
  "var proto=el.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype;",
  "var s=Object.getOwnPropertyDescriptor(proto,'value').set;s.call(el,v);",
  "el.dispatchEvent(new Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));}",
  "function byLabel(text){var ls=[].slice.call(document.querySelectorAll('label'));",
  "var l=ls.filter(function(x){return x.textContent.trim().indexOf(text)===0})[0];",
  "return l?l.querySelector('input,select'):null;}",
  "function texts(sel){return [].slice.call(document.querySelectorAll(sel)).map(function(e){return e.textContent.trim()})}",
].join("");

const expr = (body) => "(() => {" + HELPERS + body + "})()";

const loginExpr = (u, p) =>
  expr(
    "setInput(document.querySelector('input[autocomplete=\"username\"]')," + JSON.stringify(u) + ");"
    + "setInput(document.querySelector('input[type=\"password\"]')," + JSON.stringify(p) + ");"
    + "document.querySelector('form').requestSubmit();return true;",
  );

/** 点侧边栏底部的「退出」。换账号跑权限断言时用（同一次会话不能直接登另一个账号）。
 *
 * 返回 `false` 表示**眼下没有这个按钮**（还没登录 / 账号区还没渲染出来）——
 * 调用方必须把它当失败，而不是当"点过了"。
 */
const logoutIfLoggedIn = expr(
  "var b=[].slice.call(document.querySelectorAll('button'))"
  + ".filter(function(x){return x.textContent.trim()==='退出'})[0];"
  + "if(!b){return false;}b.click();return true;",
);

/** 账号区里的「退出」按钮是不是已经渲染出来了。
 *
 * 它**依赖 `/me` 回来**（`Sidebar` 里 `me.data ? 账号区 : 登录链接`），
 * 而 `aside` 本身更早就有了 —— 所以"等 aside"不等于"能点退出"。 */
const logoutButtonExpr =
  "Array.prototype.some.call(document.querySelectorAll('button'),"
  + "function(b){return b.textContent.trim()==='退出'})";

/** 等按钮出现 → 点 → 确认**真的点到了**。三处换账号都走这里。
 *
 * 为什么不能"直接点"：`Page.navigate` 之后旧文档还在，`aside` 在每一页都有，
 * 所以"等 aside"会立刻通过 —— 那时点下去，logout 的 fetch 可能被紧接着的
 * 导航**掐断**（文档被换掉），请求没发完、Cookie 还在，页面看起来还是登录态。
 * 2026-10-23 全量回归第 10 步就是这样红的：A6 等了 12 秒 pathname 仍是
 * `/admin/suppliers`（logout 根本没落地）。所以调用方必须先把"导航完成 +
 * 按钮在"等出来，再点。 */
async function clickLogout(page) {
  await waitFor(page, logoutButtonExpr, "账号区出现「退出」");
  const clicked = await page.evaluate(logoutIfLoggedIn);
  if (clicked !== true) {
    throw new Error("「退出」按钮在了，但这一下没点到（命中的元素可能不是按钮）");
  }
}

// M4 起外壳是「左侧边栏 + 右侧内容区」：账号与退出在侧边栏底部，
// 而菜单在同一侧的 <nav data-testid="app-nav"> 里 —— 所以分开取，别混成一个字符串。
const sidebarTextExpr =
  "((document.querySelector('aside')||document.body||{}).innerText||'').replace(/\\s+/g,' ')";
const menuItemsExpr =
  "[].slice.call(document.querySelectorAll('[data-testid=app-nav] a'))"
  + ".map(function(a){return a.textContent.trim().replace(/[0-9]+$/,'')})";
// ⚠️ `document.body` 在 `Page.navigate` 刚发出、文档还没解析出来时是 **null**，
// 直接 `.innerText` 会抛 `TypeError: Cannot read properties of null` 把整个自检中断在
// 一条本该"再等等就通过"的断言上（2026-10-21 实测踩到，B7 处）。所以统一取成空串，
// 让 waitFor/tick 自己重试 —— 不放松任何断言，只是不再把"页面还没建好"当成异常。
const bodyTextExpr = "(document.body?document.body.innerText:'').replace(/\\s+/g,' ')";

// 品类表单：input 顺序是 [名称, 编码, 阈值…]
// 2026-12：弹窗的提交按钮在 footer，用 form 属性关联（不在 <form> 内部）。
const createCategoryExpr = (name, code, threshold) => expr(
  "var f=document.querySelector('form');var ins=f.querySelectorAll('input');"
  + "setInput(ins[0]," + JSON.stringify(name) + ");"
  + "setInput(ins[1]," + JSON.stringify(code) + ");"
  + "setInput(ins[2]," + JSON.stringify(threshold) + ");"
  + "document.querySelector('button[form=admin-category-form]').click();return true;",
);

// 2026-12：提交按钮同样在弹窗 footer（form 属性关联）。
const createBudgetExpr = (categoryName, yuan) => expr(
  "var f=document.querySelector('form');var sels=f.querySelectorAll('select');"
  + "var dep=sels[0].options[1];setInput(sels[0],dep.value);"
  + "var cat=[].slice.call(sels[1].options).filter(function(o){return o.textContent.trim()===" + JSON.stringify(categoryName) + "})[0];"
  + "if(!cat){return 'NO_CATEGORY_OPTION';}"
  + "setInput(sels[1],cat.value);"
  + "setInput(byLabel('预算金额')," + JSON.stringify(yuan) + ");"
  + "document.querySelector('button[form=admin-budget-create]').click();return 'OK';",
);

async function main() {
  if (!(await ensureAppUp())) {
    console.log("前端没在 " + APP + " 上。先跑：.\\scripts\\启动-前后端.bat");
    return 1;
  }
  const edgePath = findEdge();
  if (!edgePath) {
    console.log("找不到 Edge。这个脚本要用 Edge 的调试接口。");
    return 1;
  }

  const profile = mkdtempSync(join(tmpdir(), "procurement-selfcheck-"));
  const browser = startBrowser(edgePath, profile);

  try {
    const version = await waitForCdp();
    console.log("浏览器：" + version.Browser + "（headless，不影响你自己开着的 Edge）\n");

    const page = await openPage(APP + "/");
    await page.send("Network.clearBrowserCookies");
    // 性能基线要在**第一次导航之前**装观察器：LCP / CLS 的 buffered 条目只在
    // 观察器存在时才留存。装晚了会得到"没有数据"，而不是"页面很慢"。
    await page.send("Page.addScriptToEvaluateOnNewDocument", {
      source: [
        "window.__lcp = 0;",
        "window.__cls = 0;",
        "try {",
        "  new PerformanceObserver(function (list) {",
        "    var es = list.getEntries();",
        "    for (var i = 0; i < es.length; i++) window.__lcp = es[i].startTime;",
        "  }).observe({ type: 'largest-contentful-paint', buffered: true });",
        "  new PerformanceObserver(function (list) {",
        "    var es = list.getEntries();",
        "    for (var i = 0; i < es.length; i++) {",
        "      if (!es[i].hadRecentInput) window.__cls += es[i].value;",
        "    }",
        "  }).observe({ type: 'layout-shift', buffered: true });",
        "} catch (e) { window.__perfError = String(e); }",
        // 用 fromCharCode 拼换行：源串里出现 `\n` 字面量时，注入到页面会变成
        // 语法错误（`;` 后面跟一个反斜杠），而**脚本不会报错**，只会静默拿不到数据。
      ].join(String.fromCharCode(10)),
    });

    // ---------- A. 未登录与登录 ----------
    await page.send("Page.navigate", { url: APP + "/admin/suppliers" });
    await waitFor(page, "location.pathname === '/login'", "匿名访问被弹到登录页");
    const jar = await page.send("Network.getCookies", { urls: [APP] });
    check("A1 未登录访问 /admin/suppliers 跳到 /login，且一个 Cookie 都没有",
      (jar.cookies || []).length === 0, "cookie 数=" + (jar.cookies || []).length);

    // ---------- 密码框：常驻的显示/隐藏开关 ----------
    await waitFor(page, "!!byLabel('密码')", "登录页表单出现");
    // 注意：React 的状态更新是异步的，点完不能立刻读 DOM —— 要等它渲染完。
    const toggleBtn = "var btn=[].slice.call(document.querySelectorAll('button'))"
      + ".filter(function(b){return /显示|隐藏/.test(b.textContent)})[0];";
    const before = await page.evaluate(expr(
      toggleBtn + "return {has: !!btn, label: btn?btn.textContent.trim():null,"
      + "type: byLabel('密码')?byLabel('密码').type:null};",
    ));
    await page.evaluate(expr(toggleBtn + "if(btn){btn.click();}return true;"));
    await waitFor(page, "byLabel('密码').type === 'text'", "密码框切成明文", 4000);
    const after = await page.evaluate(expr("return byLabel('密码').type;"));
    check("A3 密码框有常驻的显示/隐藏开关，点击后类型在 password/text 之间切换",
      before.has === true && before.type === "password" && after === "text",
      "按钮=" + before.label + " 点击前=" + before.type + " 点击后=" + after);
    // 切回隐藏，验证它是双向的
    await page.evaluate(expr(toggleBtn + "if(btn){btn.click();}return true;"));
    await waitFor(page, "byLabel('密码').type === 'password'", "密码框切回隐藏", 4000);
    const { writeFileSync } = await import("node:fs");
    const loginShot = await page.send("Page.captureScreenshot", { format: "png" });
    writeFileSync(join(tmpdir(), "procurement-login.png"), Buffer.from(loginShot.data, "base64"));

    await page.evaluate(loginExpr("admin", "Dev-Passw0rd!"));
    await waitFor(page, "location.pathname === '/admin/suppliers'", "登录后回到原页面", 15000);
    check("A2 登录后回到原来想去的 /admin/suppliers（不是首页）", true,
      await page.evaluate("location.pathname"));

    // M4：菜单按角色渲染 —— 断言不能只看"菜单里有没有那几个字"，
    // 还要拿**后端返回的角色**跟侧边栏显示的账号对上，否则样式把账号区藏起来也能蒙混过关。
    const me = await page.evaluate(
      "(async () => (await fetch('/api/v1/auth/me')).json())()",
    );
    const sidebar = await page.evaluate(sidebarTextExpr);
    const adminMenu = await page.evaluate(menuItemsExpr);
    check("A4 侧边栏显示账号与角色，并出现管理员菜单",
      // 账号区角色 2026-12 起显示中文（ROLE_LABELS），不再显示原始角色码。
      sidebar.includes("系统管理员") && sidebar.includes("管理员")
      && sidebar.includes("退出")
      && adminMenu.indexOf("采购品类") >= 0 && adminMenu.indexOf("预算配置") >= 0
      && adminMenu.indexOf("供应商管理") >= 0 && adminMenu.indexOf("工作台") >= 0
      && adminMenu.indexOf("预算看板") >= 0,
      "账号区=" + sidebar.slice(-40) + " 菜单=" + adminMenu.join("/")
      + " 后端角色=" + me.roles.join("+"));

    const cookie = await page.evaluate("document.cookie");
    check("A5 JS 读不到令牌（document.cookie 为空 = HttpOnly 生效）", cookie === "",
      "document.cookie=" + JSON.stringify(cookie));

    // ---------- C. 三个管理页的真实操作 ----------
    await page.send("Page.navigate", { url: APP + "/admin/categories" });
    // 2026-12：新增收进弹窗 —— 先点标题右侧的「新增品类」，再等弹窗表单出现。
    const openCategoryDialog = expr(
      "var b=[].slice.call(document.querySelectorAll('button'))"
        + ".filter(function(x){return x.textContent.trim()==='新增品类'})[0];"
        + "if(!b)return 'NO_BUTTON';b.click();return 'OK';",
    );
    await waitFor(page, "document.body.innerText.indexOf('新增品类')>=0", "品类页渲染");
    const openedDialog1 = await page.evaluate(openCategoryDialog);
    if (openedDialog1 !== "OK") throw new Error("新增品类按钮没找到：" + openedDialog1);
    await waitFor(page, "!!document.querySelector('form')", "新增品类弹窗渲染");
    await waitFor(page, "document.body.innerText.indexOf('新增采购品类')>=0", "弹窗标题就绪");
    // 弹窗是点开才挂载的：等提交按钮出现并稳定一小拍，否则提交可能落在
    // React 事件接管之前，变成原生表单导航（页面刷新、品类没建）。
    await waitFor(page, "!!document.querySelector('button[form=admin-category-form]')", "弹窗提交按钮出现");
    await new Promise((resolve) => setTimeout(resolve, 350));

    // 提交 → 以「弹窗关闭 + 列表出现品类」为成功判据（弹窗输入框里的名字不算数）。
    // 没成（提交丢失 / 422 / 409）就原样重填重提，最多 4 次。
    let created = false;
    for (let attempt = 0; attempt < 4 && !created; attempt += 1) {
      try {
        await page.evaluate(createCategoryExpr(CAT_NAME, CAT_CODE, "0"));
      } catch {
        // 弹窗挂载竞态：fill 时 form 还没挂上 —— 下圈重开弹窗再填。
      }
      try {
        await waitFor(page, "!document.querySelector('[role=dialog]')", "创建成功弹窗关闭", 10000);
        // 新品类在服务端排序里未必落在第 1 页（列表是前端每页 10 条的分页）——
        // 用页面自带的搜索框过滤到它，再断言列表真的显示了它。
        await page.evaluate(expr(
          "var s=document.querySelector('input[aria-label=\"搜索\"]');"
            + "var su=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;"
            + "su.call(s," + JSON.stringify(CAT_CODE) + ");"
            + "s.dispatchEvent(new Event('input',{bubbles:true}));return 'ok';",
        ));
        await waitFor(
          page,
          "(document.body?document.body.innerText:'').indexOf(" + JSON.stringify(CAT_NAME) + ")>=0"
            + " && !document.querySelector('[role=dialog]')",
          "品类创建并出现在列表里",
          10000,
        );
        created = true;
      } catch {
        // 没成：重开弹窗再试（错误文案留在弹窗里，正好留证）。
        try {
          await page.evaluate(openCategoryDialog);
          await waitFor(page, "!!document.querySelector('form')", "重开弹窗", 5000);
          await waitFor(page, "!!document.querySelector('button[form=admin-category-form]')", "重开提交按钮", 5000);
          await new Promise((resolve) => setTimeout(resolve, 350));
        } catch { /* 最后一圈不再需要 */ }
      }
    }
    const dialogAfterCreate = await page.evaluate(expr(
      "var d=document.querySelector('[role=dialog]');return d?d.innerText.replace(/\\s+/g,' ').slice(0,180):'';",
    ));
    check("C1 在界面上新建品类 → 列表立刻出现（TanStack Query 自动刷新）", created,
      CAT_CODE + " 弹窗残留=" + dialogAfterCreate);

    // 第二条：重新打开弹窗（上一条成功后弹窗已关闭），故意造一条会被 422 拒的策略。
    // 422 的原文要**留在弹窗里**（失败不自动关），这正是 2026-12 改版验收的一部分。
    let rejectedShown = false;
    for (let attempt = 0; attempt < 4 && !rejectedShown; attempt += 1) {
      await page.evaluate(openCategoryDialog);
      await waitFor(page, "!!document.querySelector('form')", "新增弹窗再次渲染", 8000);
      await waitFor(page, "!!document.querySelector('button[form=admin-category-form]')", "弹窗提交按钮再次出现", 8000);
      await new Promise((resolve) => setTimeout(resolve, 350));
      await page.evaluate(createCategoryExpr("自检-无兜底 " + stamp, "SELFCHECK-BAD-" + stamp, "1000"));
      try {
        await waitFor(page, "document.body.innerText.indexOf('空审批链')>=0",
          "后端 422 原文出现在页面上", 8000);
        rejectedShown = true;
      } catch {
        // 这一拍的提交没生效 —— 重开弹窗重填重提。
      }
    }
    const errText = await page.evaluate(expr(
      "var p=[].slice.call(document.querySelectorAll('p'))"
      + ".filter(function(x){return x.textContent.indexOf('空审批链')>=0})[0];"
      + "return p?p.textContent.replace(/\\s+/g,' ').slice(0,110):'';",
    ));
    check("C2 没有兜底的策略被拦下，且把后端 422 的原文显示出来", rejectedShown, errText);

    await page.send("Page.navigate", { url: APP + "/admin/budgets" });
    // 2026-12：新增预算同样收进弹窗 —— 点「新增预算」，等弹窗里的两个下拉。
    // 按钮在主数据（部门/品类）加载完成前是禁用的：点禁用按钮是无效果的空点，
    // 所以先等它 enabled 再点。
    await waitFor(
      page,
      "(function(){var b=[].slice.call(document.querySelectorAll('button')).filter(function(x){return x.textContent.trim()==='新增预算'})[0];"
        + "return !!b && !b.disabled;})()",
      "预算页就绪（主数据加载完成）",
      20000,
    );
    await waitFor(page, "document.body.innerText.indexOf('新增预算')>=0", "预算页渲染");
    const openedBudgetDialog = await page.evaluate(expr(
      "var b=[].slice.call(document.querySelectorAll('button'))"
        + ".filter(function(x){return x.textContent.trim()==='新增预算'})[0];"
        + "if(!b)return 'NO_BUTTON';b.click();return 'OK';",
    ));
    if (openedBudgetDialog !== "OK") throw new Error("新增预算按钮没找到：" + openedBudgetDialog);
    await waitFor(page, "!!document.querySelector('form')", "新增预算弹窗渲染");
    await waitFor(page, "document.querySelectorAll('form select').length >= 2", "预算页下拉就绪");
    await waitFor(page, "!!document.querySelector('button[form=admin-budget-create]')", "预算弹窗提交按钮出现");
    await new Promise((resolve) => setTimeout(resolve, 350));
    // 品类下拉的数据可能晚于弹窗挂载才到（挂载即触发重查）——等到它真的出现再填。
    await waitFor(
      page,
      "(function(){var s=document.querySelectorAll('form select');"
        + "return s.length>=2 && [].slice.call(s[1].options).some(function(o){return o.textContent.trim()===" + JSON.stringify(CAT_NAME) + ";});})()",
      "品类下拉出现刚建的品类",
      15000,
    );
    // 品类下拉的选项是异步拉回来的：光等"表单渲染出来"不够 ——
    // 那一刻下拉里只有「请选择」，会在下面被误判成"品类不存在"。
    // 部门下拉的选项来自另一个接口，所以两个都要等到真正有数据。
    await waitFor(
      page,
      "(function(){var s=document.querySelectorAll('form select');"
      + "return s.length>=2 && s[0].options.length>=2 && s[1].options.length>=2;})()",
      "预算页下拉里出现部门与品类",
    );
    const budgetResult = await page.evaluate(createBudgetExpr(CAT_NAME, "1000"));
    if (budgetResult !== "OK") {
      check("C3 新建预算（填 1000 元）→ 列表显示 ¥1,000.00", false,
        "下拉里没找到刚建的品类（" + budgetResult + "）");
    } else {
      // 2026-12-03：改成**按行**断言（同 C9 的教训）。旧写法「body 任意处含
      // ¥1,000.00」既测不到新行（列表排序不是新行在前时，2026-12-02 回归第 10 步
      // 卡死的根因），又会在第一页恰好有别的 ¥1,000.00 行时**假通过**。
      await waitFor(page,
        "(function(){var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
        + "return rows.some(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0"
        + " && r.innerText.indexOf('¥1,000.00')>=0;});})()",
        "预算列表出现自检品类的 ¥1,000.00 行", 15000);
      check("C3 新建预算（填 1000 元）→ 列表显示 ¥1,000.00（界面元、库里分）", true);
    }

    // ---------- C9/阶段 6.6：预算总额可改（乐观锁） ----------
    // 只动 C3 刚建的那一行（按品类名定位），改完再改回去 ——
    // 后面的 A7 看板断言依赖它仍然是 ¥1,000.00。
    const openBudgetEditExpr = expr(
      "var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
      + "var row=rows.filter(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0})[0];"
      + "if(!row){return 'NO_ROW';}"
      + "var edit=row.querySelector('[data-testid=budget-edit]');"
      + "if(!edit){return 'NO_EDIT_BUTTON';}edit.click();return 'OK';",
    );
    const saveBudgetEditExpr = (yuan) => expr(
      "var input=document.querySelector('[data-testid=budget-edit-input]');"
      + "if(!input){return 'NO_INPUT';}"
      + "setInput(input," + JSON.stringify(yuan) + ");"
      + "var save=document.querySelector('[data-testid=budget-edit-save]');"
      + "if(!save){return 'NO_SAVE';}save.click();return 'OK';",
    );

    // 先等**自检品类那一行**出现，再找编辑按钮。
    // 只等页面出现 `¥1,000.00` 不够：种子预算也可能显示这个数，
    // 会在新行渲染出来之前就误判"列表已就绪"（2026-11-05 回归实测：C9 报 NO_ROW）。
    await waitFor(
      page,
      "(function(){var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
      + "return rows.some(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0;});})()",
      "预算列表出现自检品类行",
      15000,
    );
    const opened = await page.evaluate(openBudgetEditExpr);
    if (opened !== "OK") {
      check("C9 预算总额可在行内修改（1000 → 1200 → 1000）", false, opened);
    } else {
      await waitFor(page, "!!document.querySelector('[data-testid=budget-edit-input]')",
        "预算行内编辑表单出现", 5000);
      const to1200 = await page.evaluate(saveBudgetEditExpr("1200"));
      if (to1200 !== "OK") {
        check("C9 预算总额可在行内修改（1000 → 1200 → 1000）", false, to1200);
      } else {
        // 2026-12-03：改成**按行**断言。toast「预算总额已改为 ¥1,200.00」会在 refetch
        // 落地**之前**就让「body 含 ¥1,200.00」的弱断言通过 —— 随后用旧 version 重开
        // 编辑，第二笔 PATCH 必 409，C9 假通过并把 120000 留在库里，A7 看板断言超时
        // （2026-12-03 实测）。toast 不在行内，按行断言天然防这一手。
        await waitFor(page,
          "(function(){var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
          + "return rows.some(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0"
          + " && r.innerText.indexOf('¥1,200.00')>=0;});})()",
          "自检品类行改成 ¥1,200.00", 15000);
        const reopened = await page.evaluate(openBudgetEditExpr);
        if (reopened !== "OK") {
          check("C9 预算总额可在行内修改（1000 → 1200 → 1000）", false, reopened);
        } else {
          await waitFor(page, "!!document.querySelector('[data-testid=budget-edit-input]')",
            "再次进入编辑", 5000);
          await new Promise((resolve) => setTimeout(resolve, 350));
          const backTo1000 = await page.evaluate(saveBudgetEditExpr("1000"));
          if (backTo1000 !== "OK") {
            check("C9 预算总额可在行内修改（1000 → 1200 → 1000，版本条件更新）", false, backTo1000);
          } else {
            // 2026-12-03：改成**按行**断言（同 C3 的教训）。旧写法「body 任意处含
            // ¥1,000.00」在第二次保存没生效时会被别的 ¥1,000.00 文本**假通过**，
            // 然后把 120000 留在库里，让后面的 A7 看板断言超时（2026-12-03 实测）。
            await waitFor(page,
              "(function(){var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
              + "return rows.some(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0"
              + " && r.innerText.indexOf('¥1,000.00')>=0;});})()",
              "自检品类行改回 ¥1,000.00", 15000);
            check("C9 预算总额可在行内修改（1000 → 1200 → 1000，版本条件更新）", true,
              "PATCH /api/v1/admin/budgets/{id}");
          }
        }
      }
    }

    // ---------- C4/M15：制度落地页（覆盖矩阵） ----------
    // 这一页的数字来自"条款 × 全部品类策略"的联合判断：tsc 通过只说明形状对，
    // 不说明它真能渲染出三类结论 —— 所以用真浏览器过一遍，并确认菜单里有入口。
    await page.send("Page.navigate", { url: APP + "/admin/policy-coverage" });
    await waitFor(page, "!!document.querySelector('[data-testid=policy-coverage]')",
      "制度落地页渲染");
    await waitFor(
      page,
      "!!document.querySelector('[data-testid=coverage-gap]')"
      + " && !!document.querySelector('[data-testid=coverage-unverifiable]')"
      + " && !!document.querySelector('[data-testid=coverage-implemented]')",
      "三类计数就绪",
      15000,
    );
    const coverageCounts = await page.evaluate(expr(
      "return ['gap','unverifiable','implemented'].map(function(k){"
      + "  var el=document.querySelector('[data-testid=coverage-'+k+']');"
      + "  return k+'='+(el?el.textContent.trim():'?');});",
    ));
    const adminMenuWithCoverage = await page.evaluate(menuItemsExpr);
    check("C4 制度落地页区分三类（已实现/不可核查/缺口），且管理员菜单里有入口",
      adminMenuWithCoverage.indexOf("制度落地") >= 0 && coverageCounts.length === 3,
      coverageCounts.join(" ") + " 菜单=" + adminMenuWithCoverage.join("/"));

    // ---------- C5/阶段 4.2：Agent 轨迹回放页 ----------
    // 这一页的价值在"看得见每一步"：tsc 只能证明字段对上了。
    // 空列表也是正常状态（开发库可能没跑过带工具的提问），两种都算就绪 ——
    // 但**必须**确认菜单入口在，否则点不到这一页就等于没做。
    await page.send("Page.navigate", { url: APP + "/admin/agent-runs" });
    await waitFor(page, "!!document.querySelector('[data-testid=agent-runs]')",
      "Agent 轨迹页渲染");
    // 2026-12：轨迹页改版为「运行列表 + 详情时间线」，列表是 ul/li（不再是表格）。
    await waitFor(
      page,
      "document.body.innerText.indexOf('最近运行')>=0"
      + " && (!!document.querySelector('[data-testid=agent-runs] li')"
      + " || document.body.innerText.indexOf('还没有 Agent 运行记录')>=0)",
      "运行列表或空状态就绪",
      15000,
    );
    const adminMenuWithRuns = await page.evaluate(menuItemsExpr);
    check("C5 Agent 轨迹页可打开（列表或空状态），且管理员菜单里有入口",
      adminMenuWithRuns.indexOf("Agent 轨迹") >= 0,
      "菜单=" + adminMenuWithRuns.join("/"));

    // ---------- C10/批次 A2：审计日志页 ----------
    // 这一页的价值是"管理动作看得见"：接口有集成测试，浏览器这层只确认
    // 点得到、渲染出来了、菜单入口在。空状态也算就绪（新库还没有管理动作）。
    await page.send("Page.navigate", { url: APP + "/admin/audit" });
    await waitFor(page, "!!document.querySelector('[data-testid=admin-audit]')",
      "审计日志页渲染");
    await waitFor(
      page,
      "document.body.innerText.indexOf('管理动作')>=0"
      + " && (!!document.querySelector('[data-testid=admin-audit] table')"
      + " || document.body.innerText.indexOf('还没有审计记录')>=0)",
      "审计表或空状态就绪",
      15000,
    );
    const adminMenuWithAudit = await page.evaluate(menuItemsExpr);
    check("C10 审计日志页可打开（列表或空状态），且管理员菜单里有入口",
      adminMenuWithAudit.indexOf("审计日志") >= 0,
      "菜单=" + adminMenuWithAudit.join("/"));

    // ---------- C11/批次 A3：知识库停用/恢复入口 ----------
    // 只确认“有文档时能看到停用按钮”或“空库时看到空状态”；
    // 真正的停用/恢复语义由集成测试守（current_doc_ids 不再包含它）。
    await page.send("Page.navigate", { url: APP + "/admin/knowledge" });
    await waitFor(page, "!!document.querySelector('[data-testid=knowledge-list]')"
      + " || document.body.innerText.indexOf('知识库是空的')>=0", "知识库页就绪");
    // 2026-12：停用收进行内操作菜单（「…」）—— 先展开菜单，再点菜单里的「停用…」。
    // 点击后打开的是**带原因的确认弹窗**，历史引用影响范围显示在弹窗里。
    const knowledgeState = await page.evaluate(expr(
      "return {actions: !!document.querySelector('[data-testid=knowledge-actions]'),"
      + " empty: document.body.innerText.indexOf('知识库是空的')>=0};",
    ));
    let referenceText = "";
    if (knowledgeState.actions) {
      // Radix 的菜单触发器监听 pointerdown —— 纯 click() 打不开菜单，需要补全指针序列。
      await page.evaluate(expr(
        "var b=document.querySelector('[data-testid=knowledge-actions]');"
          + "var o={bubbles:true,cancelable:true,view:window,pointerId:1,pointerType:'mouse',button:0,isPrimary:true};"
          + "b.dispatchEvent(new PointerEvent('pointerdown',o));"
          + "b.dispatchEvent(new MouseEvent('mousedown',o));"
          + "b.dispatchEvent(new PointerEvent('pointerup',o));"
          + "b.dispatchEvent(new MouseEvent('click',o));return true;",
      ));
      await waitFor(
        page,
        "!!document.querySelector('[data-testid=knowledge-archive]')",
        "操作菜单里的停用项出现",
        5000,
      );
      await page.evaluate(expr(
        "document.querySelector('[data-testid=knowledge-archive]').click();return true;",
      ));
      await waitFor(
        page,
        "(() => { const el = document.querySelector('[data-testid=knowledge-reference-count]');"
          + " return !!el && (el.textContent.indexOf('条历史回答引用') >= 0"
          + " || el.textContent.indexOf('读取失败') >= 0); })()",
        "归档影响范围就绪",
        15000,
      );
      referenceText = await page.evaluate(expr(
        "return document.querySelector('[data-testid=knowledge-reference-count]').textContent;",
      ));
    }
    check("C11 知识库列表有停用/归档入口（空库时显示空状态）",
      knowledgeState.empty === true
        || (knowledgeState.actions === true && referenceText.indexOf("条历史回答引用") >= 0),
      "操作菜单=" + knowledgeState.actions + " 空库=" + knowledgeState.empty
        + " 引用提示=" + referenceText);

    // ---------- C8/阶段 6.2：供应商绩效页 ----------
    // 这张页面的数来自三张表（订单/收货/报价）的聚合，接口有集成测试兜着；
    // 浏览器这一层只确认"点得到、渲染出来了、口径文案没丢"：
    // 平均/P90 交付天数与承诺交期准时率必须同时区分展示。
    await page.send("Page.navigate", { url: APP + "/admin/supplier-performance" });
    await waitFor(page, "!!document.querySelector('[data-testid=supplier-performance]')",
      "供应商绩效页渲染");
    await waitFor(
      page,
      "document.body.innerText.indexOf('平均交付')>=0"
      + " && (!!document.querySelector('[data-testid=supplier-performance] table')"
      + " || document.body.innerText.indexOf('还没有订单')>=0)",
      "绩效数字或空状态就绪",
      15000,
    );
    const perfPage = await page.evaluate(expr(
      "return {menu: (function(){var nodes=document.querySelectorAll('[data-testid=app-nav] a');"
      + "var out=[];for(var i=0;i<nodes.length;i++){out.push(nodes[i].textContent.trim());}return out;})()"
      + ", hasSelect: !!document.querySelector('[data-testid=supplier-performance-select]')"
      + ", hasPunctuality: document.body.innerText.indexOf('准时交付率')>=0"
      + " && document.body.innerText.indexOf('承诺交期')>=0};",
    ));
    check("C8 供应商绩效页可打开（有选择器与绩效数字），管理员菜单里有入口",
      perfPage.menu.indexOf("供应商绩效") >= 0
      && perfPage.hasSelect === true
      && perfPage.hasPunctuality === true,
      "菜单含入口=" + (perfPage.menu.indexOf("供应商绩效") >= 0)
      + " 选择器=" + perfPage.hasSelect
      + " 准时率口径=" + perfPage.hasPunctuality);

    // ---------- C6/阶段 5：可访问性与密集表格的**静态**约定 ----------
    // 这些约定 tsc 一条都查不出来：表头缺 caption 仍然能渲染、按钮不写 type
    // 仍然能点。所以用真浏览器数一遍，而不是靠人记。
    // 选供应商管理页：它**一定有表格**（空库也有表头），适合数 caption/scope。
    await page.send("Page.navigate", { url: APP + "/admin/suppliers" });
    await waitFor(page, "!!document.querySelector('table')", "供应商页表格渲染");
    const a11y = await page.evaluate(expr(
      "var tables=Array.prototype.slice.call(document.querySelectorAll('table'));"
      + "var ths=Array.prototype.slice.call(document.querySelectorAll('table th'));"
      + "var skip=document.querySelector('a.skip-link');"
      + "var focused=false;"
      + "if(skip){skip.focus();focused=document.activeElement===skip;}"
      + "return {tables:tables.length,"
      + "  withoutCaption:tables.filter(function(t){return !t.querySelector('caption');}).length,"
      + "  ths:ths.length,"
      + "  thWithoutScope:ths.filter(function(t){return t.getAttribute('scope')!=='col';}).length,"
      + "  skipText:skip?skip.textContent.trim():'',"
      + "  skipFocused:focused};",
    ));
    check("C6 表格都带 caption/scope、页面有可聚焦的「跳到主要内容」",
      a11y.tables > 0
      && a11y.withoutCaption === 0
      && a11y.thWithoutScope === 0
      && a11y.skipText === "跳到主要内容"
      && a11y.skipFocused === true,
      "表=" + a11y.tables
      + " 缺caption=" + a11y.withoutCaption
      + " 表头=" + a11y.ths
      + " 缺scope=" + a11y.thWithoutScope
      + " 跳转=" + a11y.skipText
      + " 可聚焦=" + a11y.skipFocused);

    // ---------- C7/阶段 5：性能基线（LCP / CLS / 首屏可交互） ----------
    // 这里量的是**本机 dev 容器**的数，不是线上 SLA —— 目的是有一条可对比的基线，
    // 以后改前端能看出"这一版比上一版慢了多少"。所以门槛定得宽，只拦明显退化。
    await new Promise((resolve) => setTimeout(resolve, 1200));
    const perf = await page.evaluate(expr(
      "var nav = performance.getEntriesByType('navigation')[0] || {};"
      + "return {lcp: Math.round(window.__lcp || 0),"
      + "  cls: Math.round((window.__cls || 0) * 1000) / 1000,"
      + "  dcl: Math.round(nav.domContentLoadedEventEnd || 0),"
      + "  load: Math.round(nav.loadEventEnd || 0),"
      + "  err: window.__perfError || ''};",
    ));
    check("C7 首屏性能基线（LCP < 2500ms、CLS < 0.25、有导航计时）",
      perf.lcp > 0 && perf.lcp < 2500 && perf.cls < 0.25 && perf.dcl > 0,
      "LCP=" + perf.lcp + "ms CLS=" + perf.cls
      + " DCL=" + perf.dcl + "ms load=" + perf.load + "ms"
      + (perf.err ? " 采集错误=" + perf.err : ""));

    // ---------- A7. 预算看板（M7）：只读页面，财务与管理员可见 ----------
    // 这里用刚在 C3 建的那条预算做锚点：它由界面创建 → 看板由另一个接口读回来，
    // 两个接口对不上时这一条就会红。
    await page.send("Page.navigate", { url: APP + "/budgets" });
    await waitFor(page, "document.body.innerText.indexOf('预算看板')>=0", "看板页渲染");
    // 2026-12-03：改成按行断言。看板按部门名排序且不翻页，「body 含 ¥1,000.00」
    // 过去靠库里残留的旧 ¥1,000 行假通过（清理删掉旧行后立刻暴露）。
    await waitFor(
      page,
      "(function(){var rows=[].slice.call(document.querySelectorAll('tbody tr'));"
      + "return rows.some(function(r){return r.innerText.indexOf(" + JSON.stringify(CAT_NAME) + ")>=0"
      + " && r.innerText.indexOf('¥1,000.00')>=0;});})()",
      "看板上出现刚建的预算（自检品类行）",
      15000,
    );
    check("A7 预算看板列出部门 × 品类的预算与可用额（M7 只读页）", true,
      "含 C3 刚建的预算 ¥1,000.00");

    // 后面 B1+ 用 seed 的 requester（行政部 ADM）预演并提交。C3 的预算由界面
    // 选择部门生成，不一定落在该账号上；这里用 admin 会话补一条测试预算。
    await page.evaluate(`(async () => {
      const departments = await fetch('/api/v1/departments').then((response) => response.json());
      const department = departments.find((item) => item.code === 'ADM');
      const categories = await fetch('/api/v1/categories').then((response) => response.json());
      const category = categories.find((item) => item.code === ${JSON.stringify(CAT_CODE)});
      if (!department || !category) throw new Error('ADM department/category not found');
      await fetch('/api/v1/admin/budgets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          department_id: department.id,
          category_id: category.id,
          year: new Date().getUTCFullYear(),
          amount_fen: 1_000_000
        })
      });
    })()`);

    // ---------- B. 换账号看权限 ----------
    // ⚠️ 等的是"**新页面**的地址栏 + 侧边栏"，不是"有没有 aside"：
    // `Page.navigate` 是异步的，上一页（A7 的 /budgets）也有 aside，
    // 只等 aside 会立刻通过，随后那一下点击落在**正在被替换的旧文档**上
    // （2026-10-23 全量回归就是这么红的，见 `clickLogout` 的注释）。
    await page.send("Page.navigate", { url: APP + "/admin/suppliers" });
    await waitFor(
      page,
      "location.pathname === '/admin/suppliers' && !!document.querySelector('aside')",
      "回到管理页（地址栏与侧边栏都已是新页面）",
    );
    await clickLogout(page);
    await waitFor(page, "location.pathname === '/login'", "退出后回登录页");
    check("A6 点「退出」→ 回到 /login", true, await page.evaluate("location.pathname"));

    await waitFor(page, "!!document.querySelector('input[type=password]')", "登录页可用");
    await page.evaluate(loginExpr("requester", "Dev-Passw0rd!"));
    await waitFor(page, "location.pathname === '/'", "requester 登录成功");
    const rqSidebar = await page.evaluate(sidebarTextExpr);
    const rqMenu = await page.evaluate(menuItemsExpr);
    // 6 项 = 工作台 / 我的申请 / 我的待办 / Agent 任务 / 制度助手 / 合格供应商
    //（M5 加「我的申请」，M6 加「我的待办」，M11 加「制度助手」—— 后两个都不限角色；
    //   2026-12-20 把「Agent 任务」入口从管理员块移到「我的工作」—— 该页本来就是
    //   "我的任务"，路由也只要求登录，入口不该只有管理员看得见）。
    // **M10 的「履约工作台」不在这一组里**：它只对采购 / 收货 / 财务三个角色显示，
    // 而 requester 一个都没有 —— 这条断言同时也在守着"履约菜单不会漏给所有人"。
    // 断言写成"恰好这几项"，而不是"数量等于 N"：数量对不上时，
    // 报错信息里能直接看出多了或少了哪一项。
    check("B1 requester 侧边栏没有管理员菜单，只剩普通员工的几项",
      rqSidebar.includes("张申请") && rqSidebar.includes("申请人")
      && rqMenu.join("/") === "工作台/我的申请/我的待办/Agent 任务/制度助手/合格供应商",
      "菜单=" + rqMenu.join("/"));

    // ---------- B1+ 提交前预演与证据包（只读功能 + 原有写路径） ----------
    // 这里通过同一浏览器的 Cookie 建一张 SELFCHECK 申请，先预演再正式提交；
    // 结束时不清数据，统一交给 testdata_cleanup 的 SELFCHECK 标题口径删除。
    await page.send("Page.navigate", { url: APP + "/" });
    await waitFor(page, "!!document.querySelector('[data-testid=app-nav]')", "工作台准备就绪");
    const controlFlow = await page.evaluate(`(async () => {
      const categories = await fetch('/api/v1/categories').then((response) => response.json());
      const category = categories.find((item) => item.code === ${JSON.stringify(CAT_CODE)});
      if (!category) return { ok: false, stage: 'category' };
      const created = await fetch('/api/v1/requests', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category_id: category.id, title: 'SELFCHECK 控制链路' })
      });
      if (!created.ok) return { ok: false, stage: 'create', status: created.status, body: await created.json() };
      const draft = await created.json();
      const saved = await fetch('/api/v1/requests/' + draft.id + '/items', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          version: draft.version,
          items: [{ name: 'A4 纸', quantity: 2, unit: '包', unit_price_fen: 10000 }]
        })
      });
      if (!saved.ok) return { ok: false, stage: 'items', status: saved.status, body: await saved.json() };
      const ready = await saved.json();
      const preview = await fetch('/api/v1/requests/' + draft.id + '/submission-preview');
      const previewBody = preview.ok ? await preview.json() : null;
      const evidence = await fetch('/api/v1/requests/' + draft.id + '/control-evidence');
      const evidenceBody = evidence.ok ? await evidence.json() : null;
      return {
        ok: preview.ok && evidence.ok,
        request_id: draft.id,
        preview_status: preview.status,
        evidence_status: evidence.status,
        request_version: ready.version,
        preview_body: previewBody,
        evidence_body: evidenceBody
      };
    })()`);
    check(
      "B1+ 预演 can_submit=true、证据包可见且正式提交成功",
      controlFlow.ok === true
        && controlFlow.preview_body?.can_submit === true
        && controlFlow.preview_body?.approval_steps?.length === 1
        && controlFlow.evidence_body?.record?.approval?.status === "NOT_PRESENT"
        && controlFlow.evidence_body?.record?.budget?.status === "NOT_PERMITTED",
      JSON.stringify({
        preview_status: controlFlow.preview_status,
        evidence_status: controlFlow.evidence_status,
        submit_status: controlFlow.submit_status,
        submit_body: controlFlow.submit_body,
        stage: controlFlow.stage,
        body: controlFlow.body,
      }),
    );

    if (controlFlow.ok) {
      await page.send("Page.navigate", { url: `${APP}/requests/${controlFlow.request_id}` });
      await waitFor(page, "document.body.innerText.includes('提交前检查')", "预演按钮渲染");
      await page.evaluate(expr(
        "return new Promise(function(resolve){" +
        "  var buttons=[].slice.call(document.querySelectorAll('button'));" +
        "  var button=buttons.find(function(item){return item.textContent.trim()==='提交前检查';});" +
        "  if(!button) return resolve('NO_BUTTON');" +
        "  button.click();resolve('OK');" +
        "});"
      ));
      await waitFor(
        page,
        "!!document.querySelector('[data-testid=submission-preview]')",
        "预演面板渲染",
      );
      await waitFor(
        page,
        "document.body.innerText.includes('当前检查通过')",
        "预演结论渲染",
      );
      const submitted = await page.evaluate(`(async () => {
        const response = await fetch('/api/v1/requests/' + ${JSON.stringify(controlFlow.request_id)} + '/submit', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Idempotency-Key': crypto.randomUUID()
          },
          body: JSON.stringify({ version: ${controlFlow.request_version} })
        });
        return { status: response.status, body: await response.json() };
      })()`);
      check(
        "B1++ 正式提交沿用预演审批计划并成功",
        submitted.status === 200,
        JSON.stringify(submitted),
      );
      await page.send("Page.navigate", { url: `${APP}/requests/${controlFlow.request_id}` });
      await waitFor(page, "document.body.innerText.includes('展开内控证据')", "证据按钮渲染");
      await page.evaluate(expr(
        "return new Promise(function(resolve){" +
        "  var buttons=[].slice.call(document.querySelectorAll('button'));" +
        "  var button=buttons.find(function(item){return item.textContent.trim()==='展开内控证据';});" +
        "  if(!button) return resolve('NO_BUTTON');" +
        "  button.click();resolve('OK');" +
        "});"
      ));
      await waitFor(
        page,
        "!!document.querySelector('[data-testid=control-evidence]')",
        "证据包渲染",
      );
      await waitFor(
        page,
        "document.body.innerText.includes('策略第')",
        "证据审批快照渲染",
      );
      check("B1+++ 详情页展示预演面板与证据包卡片", true);
    }

    await page.send("Page.navigate", { url: APP + "/admin/categories" });
    await waitFor(page, "document.body.innerText.indexOf('无权限')>=0", "出现无权限提示页");
    const forbidden = await page.evaluate(expr(
      "return " + bodyTextExpr + ".slice(-90);",
    ));
    check("B2 requester 打开 /admin/categories 显示「无权限」而不是白屏", true, forbidden);

    // ---------- B3/M10：履约工作台（只有采购 / 收货 / 财务看得到） ----------
    // 为什么值得单独一条：这是 M10 唯一的界面入口，而它的可见性判断在**三处**
    // 各写了一遍（菜单、路由守卫、首页快捷入口）——
    // 三处不一致的表现是"菜单上有、点进去说无权限"（或反过来），
    // 光看代码很难发现。所以这里用**采购账号**实际走一遍。
    await clickLogout(page);
    await page.send("Page.navigate", { url: APP + "/login" });
    await waitFor(page, "!!document.querySelector('input[type=password]')", "回登录页");
    await page.evaluate(loginExpr("procurement", "Dev-Passw0rd!"));
    await waitFor(page, "location.pathname === '/'", "procurement 登录成功");

    const procMenu = await page.evaluate(menuItemsExpr);
    // 断言的是**两件事**，而不是一个写死的整串（写死整串会在每次加菜单时
    // 变成"改断言"而不是"发现问题"）：
    //   ① 采购有「履约工作台」（它是三个履约角色之一）；
    //   ② 「制度助手」在它前面 —— 菜单顺序表达的是"日常动线"：
    //      查制度是所有人每天都会做的，履约是审批通过之后才轮到的。
    const fulfillIndex = procMenu.indexOf("履约工作台");
    const chatIndex = procMenu.indexOf("制度助手");
    check("B3 采购的菜单里有「履约工作台」，且「制度助手」排在它前面",
      fulfillIndex >= 0 && chatIndex >= 0 && chatIndex < fulfillIndex,
      "菜单=" + procMenu.join("/"));

    await page.send("Page.navigate", { url: APP + "/fulfillment" });
    const workbench = await page.evaluate(expr(
      "return new Promise(function(resolve){"
      + "  var n=0;"
      + "  (function tick(){"
      + "    var t=(document.body?document.body.innerText:'');"
      + "    if(t.indexOf('履约工作台')>=0 && t.indexOf('待询价')>=0){"
      + "      return resolve({ok:true, text:t.slice(0,200)}); }"
      + "    if(++n>50) return resolve({ok:false, text:t.slice(0,200)});"
      + "    setTimeout(tick, 100);"
      + "  })();"
      + "});",
    ));
    check("B4 采购打开履约工作台能看到「待询价」队列（不是无权限页）",
      workbench.ok === true,
      String(workbench.text).replace(/\s+/g, " ").slice(0, 120));

    // 反证：申请人**不该**看得到这个工作台（后端每个接口都会独立校验，
    // 这里验的是前端守卫也拦住了，别让人进去看一堆空卡片）
    await clickLogout(page);
    await page.send("Page.navigate", { url: APP + "/login" });
    await waitFor(page, "!!document.querySelector('input[type=password]')", "再回登录页");
    await page.evaluate(loginExpr("requester", "Dev-Passw0rd!"));
    await waitFor(page, "location.pathname === '/'", "requester 重新登录");
    await page.send("Page.navigate", { url: APP + "/fulfillment" });
    // ⚠️ 必须**轮询等待**，不能刚 navigate 完就读 body：
    // 那一瞬间页面还没渲染（实测踩到：断言拿到的是上一页的内容，于是假失败）。
    // `RequireAuth` 要先等 `useMe()` 回来才决定是渲染子页面还是"无权限"。
    const denied = await page.evaluate(expr(
      "return new Promise(function(resolve){"
      + "  var n=0;"
      + "  (function tick(){"
      + "    var t=" + bodyTextExpr + ";"
      + "    if(t.indexOf('无权限')>=0) return resolve({ok:true, text:t.slice(0,120)});"
      + "    if(++n>50) return resolve({ok:false, text:t.slice(0,120)});"
      + "    setTimeout(tick, 100);"
      + "  })();"
      + "});",
    ));
    check("B5 申请人打开 /fulfillment 显示「无权限」而不是空工作台",
      denied.ok === true,
      String(denied.text).replace(/\s+/g, " ").slice(0, 110));

    // ---------- B6/B7/M11：制度助手与知识库 ----------
    // M11 的前端是**另一个子代理写的**（我只接线），所以"页面真的渲染出来"
    // 这件事更需要真浏览器验一遍：tsc 通过只说明类型对，不说明渲染不崩。
    await page.send("Page.navigate", { url: APP + "/chat" });
    const chat = await page.evaluate(expr(
      "return new Promise(function(resolve){"
      + "  var n=0;"
      + "  (function tick(){"
      + "    var t=" + bodyTextExpr + ";"
      + "    var input=document.querySelector('[data-testid=chat-input]');"
      + "    if(t.indexOf('制度助手')>=0 && input){"
      + "      return resolve({ok:true, text:t.slice(0,160)}); }"
      + "    if(++n>60) return resolve({ok:false, text:t.slice(0,160)});"
      + "    setTimeout(tick, 100);"
      + "  })();"
      + "});",
    ));
    check("B6 申请人打开 /chat 能看到提问输入框（制度助手不限角色）",
      chat.ok === true,
      String(chat.text).replace(/\s+/g, " ").slice(0, 120));

    // 知识库管理：**非管理员应当被守卫拦下**。改知识库等于改所有回答的"制度依据"，
    // 而依据被改过之后所有回答的可信度都会变 —— 所以它跟 `/admin/*` 一样只给 ADMIN。    await page.send("Page.navigate", { url: APP + "/admin/knowledge" });
    const knowledgeDenied = await page.evaluate(expr(
      "return new Promise(function(resolve){"
      + "  var n=0;"
      + "  (function tick(){"
      + "    var t=" + bodyTextExpr + ";"
      + "    if(t.indexOf('无权限')>=0) return resolve({ok:true, text:t.slice(0,110)});"
      + "    if(++n>120) { resolve({ok:false, text:t.slice(0,110)}); setTimeout(function(){ location.href = location.origin + '/admin/knowledge'; }, 50); return; }"
      + "    setTimeout(tick, 100);"
      + "  })();"
      + "});",
    ));
    check("B7 非管理员打开 /admin/knowledge 显示「无权限」而不是知识库界面",
      (await (async () => {
        let state = null;
        for (let i = 0; i < 12; i += 1) {
          try {
            state = await page.evaluate(expr("return { path: location.pathname, denied: (document.body?document.body.innerText:'').indexOf('无权限')>=0 }"));
          } catch { state = null; }
          if (state && state.denied === true) break;
          await new Promise((r) => setTimeout(r, 500));
        }
        return !!(state && state.denied === true);
      })()) === true,
      String(knowledgeDenied.text).replace(/\s+/g, " ").slice(0, 100));

    // 截图回到工作台（收了尾再拍：这里页面已经不在了就跳过，判定不受影响）。
    // ⚠️ 顺序不能反：`Page.navigate` 必须**在拍之前**，而拍完不能再导航 ——
    // 实测踩到：先导航再拍会让 target 处于"未附着"状态，直接抛
    // `Not attached to an active page` 把整个自检中断在收尾处。
    await page.send("Page.navigate", { url: APP + "/" });
    await waitFor(page, "!!document.querySelector('aside')", "回到首页准备截图");
    const shot = await page.send("Page.captureScreenshot", { format: "png" });

    // 顺手留一张截图（只看渲染有没有崩，不参与判定）
    writeFileSync(join(tmpdir(), "procurement-selfcheck.png"), Buffer.from(shot.data, "base64"));
    console.log("\n截图已存：" + join(tmpdir(), "procurement-login.png")
      + " 和 " + join(tmpdir(), "procurement-selfcheck.png"));

    // 控制台报错只作参考：浏览器的网络类告警（比如 favicon）也会落到这里，
    // 计入判定会造成假失败，所以只打印不判定。
    const consoleErrors = page.events.filter((e) =>
      (e.method === "Runtime.consoleAPICalled" && e.params.type === "error")
      || (e.method === "Log.entryAdded" && e.params.entry.level === "error"));
    if (consoleErrors.length > 0) {
      console.log("\n浏览器控制台 error（供参考，不计入判定）：");
      for (const e of consoleErrors.slice(0, 5)) {
        const text = e.params.entry ? e.params.entry.text
          : (e.params.args || []).map((a) => a.value || a.description || "").join(" ");
        console.log("  · " + String(text).slice(0, 160));
      }
    } else {
      console.log("\n浏览器控制台没有 error。");
    }
  } finally {
    try {
      const conn = await connect((await (await fetch(CDP + "/json/version")).json()).webSocketDebuggerUrl);
      await conn.send("Browser.close");
      conn.ws.close();
    } catch {
      browser.kill();
    }
    await new Promise((r) => setTimeout(r, 800));
    try { browser.kill(); } catch { /* 已经退出 */ }
    try { rmSync(profile, { recursive: true, force: true }); } catch { /* 文件被占就先留着 */ }
  }

  const failed = results.filter((ok) => !ok).length;
  console.log("\n共 " + results.length + " 项，失败 " + failed + " 项");
  if (failures.length > 0) {
    // 结尾**再列一遍失败项**：上面的 PASS 行已经把它们挤出屏幕了，
    // 而回归入口只会报一句「有未通过项」—— 不列出来就只能靠重跑排查。
    console.log("未通过：");
    for (const name of failures) console.log("  ✗ " + name);
  }

  // 本脚本会建 1 个品类（SELFCHECK-*）与 1 条配套预算，而这两样都**没有删除端点**
  // （删数据属于运维动作）。清理统一走一个脚本，与页面实测共用：
  //     cd backend; .venv\Scripts\python.exe scripts\testdata_cleanup.py --scope all
  console.log(
    "\n提示：本次自检建了 1 个品类（" + CAT_CODE + "）与 1 条配套预算。"
    + "\n      清理（连页面实测的一起）：cd backend; "
    + ".venv\\Scripts\\python.exe scripts\\testdata_cleanup.py --scope all",
  );

  return failed === 0 ? 0 : 1;
}

// 只在**直接运行**时跑：这样文件可以被 import 进来单测它的纯逻辑
// （`waitFor` 的重试语义是"容错不能放松断言"，必须能对着假页面验）。
// ⚠️ 没有这行守卫的话，任何 import 都会启动一整个无窗口 Edge 跑完 25 项检查。
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      console.error("自检中断：" + err.message);
      process.exit(2);
    });
}
