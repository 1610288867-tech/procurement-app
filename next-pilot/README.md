# Next.js 受控试点（2026-12-04）

范围（用户圈定，仅两项）：**工作台 `/`** 与 **合格供应商列表 `/suppliers`**。
独立于现有 React 工作树（`frontend/` 不动）；FastAPI 仍是权限、业务写入与事务的唯一权威。

## 运行

```powershell
cd next-pilot
npm install            # npmmirror 已配为默认 registry
npm run dev            # http://localhost:3000（后端需在 8000 运行）
npm run build          # 产物与 First Load JS 用于对比
```

登录：admin / Dev-Passw0rd!（POST 经 app/api/auth/login/route.ts 原样转发 FastAPI 的 Set-Cookie）。

## 必验项对应

| 要求 | 落点 |
| --- | --- |
| App Router 嵌套路由 | app/layout.tsx → app/suppliers/page.tsx（根布局 + 页面段） |
| Server Components | app/page.tsx、app/suppliers/page.tsx 均为 RSC，数据在服务端取 |
| loading.tsx / error.tsx | app/ 与 app/suppliers/ 各一份 |
| Metadata | 根 layout（title 模板）+ 页面级覆盖 |
| 服务端读 FastAPI | lib/api.ts serverGet（cookies/headers 转发、no-store） |
| 不建无意义转发层 | 读接口全部服务端直连；唯一转发点是登录 POST（Cookie 下发必需） |
| 不引入 Prisma/Drizzle | 无 ORM；数据层只有 serverGet |
| 不迁移 SSE/审批/付款/Agent/附件 | 未实现 |

## 实测结论（2026-12-04，保留 Vite 主线）

| 维度 | Next 试点 | Vite 现行 |
| --- | --- | --- |
| 客户端 JS | First Load JS 106 kB/页（gzip，共享 103 kB），两页均 ƒ 动态 SSR | 单包 540 kB raw / ≈170 kB gzip，任意路由全量前置加载 |
| 首屏 | HTML 即含数据（SSR 直读 FastAPI），curl time_total 0.57–0.96 s | 空壳先渲染，数据等 JS 加载后再取（本机 JS 秒级到齐，感知差异小） |
| 认证转发 | Cookie 由登录 route handler 原样下发；服务端读取带 Cookie 直连 | vite proxy + client.ts 的 401 静默续期重放（RSC 模式无对应物，需重设计——迁移成本主项） |
| 测试 | 试点未建测试栈 | Vitest/Playwright/契约测试体系已成 |
| 部署 | 需要 Node 运行时（或 standalone 产物 + 容器） | 静态 dist + 既有反代即可 |

**决策：两页只读场景 Vite 已满足，Next 无明确收益 → 保留 Vite 主线，试点目录归档不迁移。**

实测留痕：browser-screenshots/next-试点/（未登录/公开列表/搜索/登录后工作台截图）；功能断言：登录 Cookie 链路 ✓、供应商 14 行 ✓、搜索 002→2 行 ✓、工作台 PR-2026 数据 ✓、Metadata 标题模板 ✓。

## 已知边界（对比结论见当轮报告）

- 401 静默续期重放（frontend/src/api/client.ts）在 RSC 模式没有对应物：服务端读取遇 401 直接当未登录处理；若迁移需要重新设计（这是成本项，不是试点能白嫖的）。
- 写操作、SSE、附件上传、Agent 流均不在试点内。
