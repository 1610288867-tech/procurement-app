// 同口径性能实测（2026-12-05）：三组（Vite 主线 4173 / Vite 懒加载 4174 / Next RSC 3000）
// x 两页（登录后工作台 / 与 /suppliers）x 冷缓存（全新 context+登录，5 次）与热缓存（同 context 重复 goto，5 次）。
// 串行测量；顺序 vite -> vite-lazy -> next。进程内存由外部在测量前后采样（node/python 全实例 WorkingSet 合计）。
// 口径：TTFB/FCP/LCP 取 performance API（LCP buffered 取最后一次）；可读时间=readySelector 出现-导航开始（墙钟）；
//       传输量=导航窗口内响应 body 字节合计（Playwright 解压后口径）；/api/ 请求数；RSC 载荷（text/x-component 或 _rsc）单独统计。
// 局限：Vite preview 监听 ::1 用 localhost；缓存命中无法与网络响应区分，热缓存传输量仅供参考；单机波动报告中位数+min-max。
// 登录选择器三版通用：首个 input=用户名、type=password=密码（Vite 无 name 属性，Next 有）。
import { createRequire } from "node:module";

const require = createRequire(new URL("../../frontend/package.json", import.meta.url).href);
const { chromium } = require("playwright");

const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const PASS_PWD = "Dev-Passw0rd!";
const ITER = 5;

const TARGETS = [
  { key: "vite", base: "http://localhost:4173" },
  { key: "vite-lazy", base: "http://localhost:4174" },
  { key: "next", base: "http://127.0.0.1:3000" },
];
const PAGES = [
  { path: "/", name: "workbench", readySel: 'a[href*="/requests/"]' },
  { path: "/suppliers", name: "suppliers", readySel: "table td" },
];

async function login(page, base) {
  await page.goto(base + "/login", { waitUntil: "domcontentloaded" });
  await page.locator("input").first().fill("requester");
  await page.locator('input[type="password"]').first().fill(PASS_PWD);
  await Promise.all([
    page.waitForURL(base + "/", { timeout: 30000 }),
    page.click('button[type="submit"]'),
  ]);
}

function newCollectors(page) {
  const entries = [];
  const onResponse = (r) => {
    const url = r.url();
    let contentType = "";
    try { contentType = r.headers()["content-type"] || ""; } catch (err) { contentType = ""; }
    entries.push({
      url,
      type: String(r.request().resourceType() || "").toLowerCase(),
      isApi: url.includes("/api/"),
      isRsc: contentType.includes("text/x-component") || url.includes("_rsc"),
      bodyPromise: r.body().then(b => b.length).catch(() => 0),
    });
  };
  page.on("response", onResponse);
  return {
    async settle() {
      page.off("response", onResponse);
      let bytes = 0;
      let count = 0;
      let apiCount = 0;
      let rscCount = 0;
      let rscBytes = 0;
      const byType = {};
      for (const e of entries) {
        const b = await e.bodyPromise;
        count += 1;
        bytes += b;
        if (e.isApi) apiCount += 1;
        if (e.isRsc) { rscCount += 1; rscBytes += b; }
        byType[e.type] = (byType[e.type] || 0) + b;
      }
      return { bytes, count, apiCount, rscCount, rscBytes, byType };
    },
  };
}

async function measureNavigation(page, url, readySel) {
  const navStartWall = Date.now();
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
  await page.waitForSelector(readySel, { timeout: 45000 });
  const readyWall = Date.now();
  const perf = await page.evaluate(() => {
    const nav = performance.getEntriesByType("navigation")[0];
    const fcpList = performance.getEntriesByName("first-contentful-paint");
    const fcp = fcpList.length > 0 ? fcpList[0].startTime : 0;
    return new Promise((resolve) => {
      let lcp = 0;
      try {
        const obs = new PerformanceObserver((list) => {
          const items = list.getEntries();
          for (const e of items) if (e.startTime > lcp) lcp = e.startTime;
        });
        obs.observe({ type: "largest-contentful-paint", buffered: true });
      } catch (err) { /* LCP unavailable */ }
      setTimeout(() => resolve({ ttfb: nav ? nav.responseStart : 0, fcp, lcp }), 400);
    });
  });
  return {
    ttfbMs: Math.round(perf.ttfb),
    fcpMs: Math.round(perf.fcp),
    lcpMs: Math.round(perf.lcp),
    readableMs: Math.round(readyWall - navStartWall),
  };
}

const browser = await chromium.launch({ headless: true, executablePath: EDGE });
const stats = [];

for (const target of TARGETS) {
  for (const pg of PAGES) {
    for (let i = 1; i <= ITER; i++) {
      const context = await browser.newContext();
      const page = await context.newPage();
      const col = newCollectors(page);
      await login(page, target.base);
      const m = await measureNavigation(page, target.base + pg.path, pg.readySel);
      const transfer = await col.settle();
      const row = {
        target: target.key, page: pg.name, mode: "cold", i,
        ttfbMs: m.ttfbMs, fcpMs: m.fcpMs, lcpMs: m.lcpMs, readableMs: m.readableMs,
        transferBytes: transfer.bytes, transferCount: transfer.count,
        apiCount: transfer.apiCount, rscCount: transfer.rscCount, rscBytes: transfer.rscBytes,
        byType: transfer.byType,
      };
      stats.push(row);
      console.log("COLD " + target.key + " " + pg.name + " #" + i + " ttfb=" + m.ttfbMs + " fcp=" + m.fcpMs + " lcp=" + m.lcpMs + " readable=" + m.readableMs + " bytes=" + transfer.bytes + " api=" + transfer.apiCount);
      await context.close();
    }
    const context = await browser.newContext();
    const page = await context.newPage();
    await login(page, target.base);
    await page.goto(target.base + pg.path, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(pg.readySel, { timeout: 45000 });
    for (let i = 1; i <= ITER; i++) {
      const col = newCollectors(page);
      const m = await measureNavigation(page, target.base + pg.path, pg.readySel);
      const transfer = await col.settle();
      const row = {
        target: target.key, page: pg.name, mode: "hot", i,
        ttfbMs: m.ttfbMs, fcpMs: m.fcpMs, lcpMs: m.lcpMs, readableMs: m.readableMs,
        transferBytes: transfer.bytes, transferCount: transfer.count,
        apiCount: transfer.apiCount, rscCount: transfer.rscCount, rscBytes: transfer.rscBytes,
        byType: transfer.byType,
      };
      stats.push(row);
      console.log("HOT " + target.key + " " + pg.name + " #" + i + " ttfb=" + m.ttfbMs + " fcp=" + m.fcpMs + " lcp=" + m.lcpMs + " readable=" + m.readableMs + " bytes=" + transfer.bytes + " api=" + transfer.apiCount);
    }
    await context.close();
  }
}

console.log("RAW_JSON_BEGIN");
console.log(JSON.stringify({ stats }));
console.log("RAW_JSON_END");
await browser.close();
