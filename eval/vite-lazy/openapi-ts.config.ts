import { defineConfig } from "@hey-api/openapi-ts";

// 契约 → 前端代码的生成配置。
// 输入是 backend/scripts/export_openapi.py 导出的 openapi.json（进程内计算，
// 不依赖起服务）；输出整目录提交进版本库，CI 用 git diff 检查它是否过期。
// 传输层不换成 hey-api 自带 client：contract.ts 把生成客户端绑定到
// client.ts 的 sendWithRenewal（Cookie / 401 续期重放 / 幂等键 / 统一同源）。
export default defineConfig({
  input: "../backend/openapi.json",
  output: "src/api/generated",
  plugins: ["@hey-api/client-fetch"],
});
