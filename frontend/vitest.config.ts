import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { playwright } from "@vitest/browser-playwright";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// esbuild 依赖预打包要在系统临时目录里建/删工作目录；在受限环境（如 DSH 沙箱）
// 删除工作区外的目录会被拒（2026-12-02 实测：Access is denied）。把临时目录
// 固定到仓库内 .tmp（已 gitignore），配置求值早于 esbuild 服务启动，全环境一致。
const esbuildTmp = resolve(dirname(fileURLToPath(import.meta.url)), ".tmp/esbuild-tmp");
mkdirSync(esbuildTmp, { recursive: true });
process.env.TMPDIR = esbuildTmp;
process.env.TMP = esbuildTmp;
process.env.TEMP = esbuildTmp;

// 两个测试项目：
//   node    —— 既有纯逻辑测试（client / 契约 / lib），无 DOM 环境，最快。
//   browser —— 真实浏览器里的组件交互测试（*.browser.test.tsx）：
//              弹窗焦点、键盘、点击序列只有真浏览器才算数。
// 浏览器用系统 Edge（channel: "msedge"），不下载 Playwright 自带浏览器；
// 这也是浏览器自检脚本（9222）之外的独立通道，互不冲突。
export default defineConfig({
  test: {
    projects: [
      {
        plugins: [react(), tailwindcss()],
        test: {
          name: "node",
          include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
          exclude: ["src/**/*.browser.test.tsx", "node_modules/**"],
          environment: "node",
        },
      },
      {
        plugins: [react(), tailwindcss()],
        // vitest/browser 必须走 client-inject 插件替换，不能被预打包成假模块
        optimizeDeps: {
          include: ["@xyflow/react", "dagre"],
          exclude: ["@vitest/browser"],
        },
        test: {
          name: "browser",
          include: ["src/**/*.browser.test.tsx"],
          browser: {
            enabled: true,
            // launchOptions.channel：用系统 Edge，不下载 Playwright 自带浏览器
            provider: playwright({ launchOptions: { channel: "msedge" } }),
            headless: true,
            instances: [{ browser: "chromium" }],
          },
        },
      },
    ],
  },
});
