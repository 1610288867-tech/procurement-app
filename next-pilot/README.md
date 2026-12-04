# Next.js 试点 v2（2026-12-04 底盘再评估中）

按用户 2026-12-04 计划，把本目录从「两页技术演示」升级为「可支撑迁移决策的对照实现」。
冻结约束不变：`frontend/`、FastAPI、数据库、业务规则都不动；所有实验只在本目录与 `eval/` 进行。

## 范围

六条垂直切片（两栈同口径）：

| 场景 | 路径 | 验证点 |
| --- | --- | --- |
| 登录/登出 | `/login` + 布局账号区 | 双 Cookie、续期、失效、登出清两张 |
| 工作台 | `/` | 多查询聚合、分区失败隔离、角色差异（FINANCE/ADMIN 预算卡） |
| 合格供应商 | `/suppliers` | 搜索 + 分页 + URL 状态 + 两种空结果（与 Vite 同 PAGE_SIZE=10） |
| 申请详情 | `/requests/[id]` | 多分区（概要/明细/审批进度/附件/时间线）、404/403、长内容 |
| 写操作 | `/requests/new` → 详情页提交 | 幂等键（一次动作一把、重试复用）、双击保护、401 续期、422/409 如实显示 |
| 制度助手 | `/chat` | SSE meta/delta/step/done、停止（AbortController）、断流如实报错 |

## 认证职责表（v2 核心）

```
浏览器 ──(同源 /api/v1/*)──▶ Next 代理 app/api/v1/[...path]/route.ts ──▶ FastAPI :8000（唯一权威）
                              │ headers.getSetCookie() 逐条转发全部 Set-Cookie
                              │ （login 两条 / refresh 一条 / logout 两条删除头，属性原样保留）
```

- **谁读 Cookie**：RSC（lib/api.ts）只读 access_token——refresh 的 `Path=/api/v1/auth/refresh`
  使浏览器永远不会把它发给页面路由；RSC 拿不到、也不该拿到。
- **谁刷新**：浏览器。refresh cookie 只在浏览器 POST `/api/v1/auth/refresh` 时携带；
  因此 RSC/中间件都无法服务端续期（这是 Path 属性的安全价值，也是 RSC 模式的真实成本）。
- **谁更新响应**：代理路由（getSetCookie 逐条 append，不合并、不丢属性）。
- **谁重放**：RSC 401 → `components/renew-on-401.tsx` 触发 `lib/auth-client.ts` 的
  `refreshOnce()` 单飞 → `router.refresh()` 让 RSC 带新 access 重放原请求；
  客户端 fetch 由 `sendWithRenewal` 401 → 单飞续期 → 只重放一次；
  并发的多个 401 共享同一次刷新，失败则如实进入"请重新登录"。

## 已验证事实（2026-12-04，curl 级）

| 检查 | 结果 |
| --- | --- |
| 经代理登录 | 200 + **两条** Set-Cookie（access path=/；refresh path=/api/v1/auth/refresh） |
| /auth/me | 200，返回账号 JSON |
| /auth/refresh | 200 + 一条新 access Set-Cookie；refresh cookie 确实只出现在这条路径 |
| RSC 工作台 HTML | 含业务数据；`eyJhbGci`（JWT 前缀）0 次、`access_token` 字样 0 次 |
| 经代理登出 | 204 + 两条删除头（Path 与下发一致）；登出后 /me 401 |
| next build | ✓ 8 条动态路由；First Load JS 103–109 kB gzip |

## 契约与同口径

- 类型全部来自生成契约拷贝 `lib/generated/types.gen.ts`（源：`frontend/src/api/generated/types.gen.ts`，
  由 CI 契约漂移门禁守护；两栈同一份类型，删除了试点手写的 `ReqItem`/`Supplier` 等）。
- SSE 帧解析 `lib/sse.ts` 与 Vite 版逐字同源；金额换算仍只有 `lib/money.ts` 一处。

## 运行

```powershell
cd next-pilot
npm install
npm run dev          # http://localhost:3000（后端需在 8000 运行）
npm run build && npm run start
```

## 待办（按用户计划顺序）

1. ✅ 浏览器功能矩阵（2026-12-04 完成，42 项断言 39 通过）：并发 401 单飞计数、RSC 续期重放、写操作幂等链、
   403/404 断言、SSE 停止与断流。agent-browser 在本环境不可用（daemon exit 126），实际用 Playwright 1.65.2 + 系统 Edge
   （frontend 既有依赖）；脚本 [scripts/browser-matrix.mjs](scripts/browser-matrix.mjs)，证据 [browser-matrix-2026-12-04.log](browser-matrix-2026-12-04.log)。
   两项实测缺口记录在案（submit 无 owner 守卫；UI 建单无法产出可提交草稿），待硬门槛阶段定性。
2. 功能/安全硬门槛核验（权限、幂等、SSE 语义、缓存隔离、既有测试通过）。
3. 同口径性能实测：Vite 现状 / Vite 懒加载（`eval/vite-lazy`，仅 router 改 React.lazy+Suspense）/
   Next（本目录）；冷热缓存、≥5 次中位数、浏览器证据。
4. 迁移成本清单 → 决策报告（停止点 = 提交报告供审核，不开始迁移）。

## 已知边界

- 附件上传进度条、Agent 会话管理完整 UI 不在试点内（详情页只列附件 + 下载链接）。
- 登录失败限流：后端连错 5 次 429，验证脚本必须用正确口令。
- `eval/vite-lazy` 的 npm 警告 allow-scripts（esbuild postinstall）不影响构建，已实测 `vite build` ✓。
