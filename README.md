# 企业采购审批系统

一套**个人学习项目**：从零重写一个企业采购审批系统，用来把「动态多级审批引擎、预算并发预留、三单匹配」这三件事真正做一遍。后端 FastAPI 模块化单体（边界 / 用例 / 领域 / 基础设施四层），前端 React SPA，PostgreSQL 是唯一数据源。

> **这不是生产系统，也不打算上线。**
> 没有真实供应商、没有真实资金、没有真实发票。全部数据为本地合成数据，仅用于学习与演示。
> 目标平台：Windows 浏览器优先，之后才考虑独立窗口与 Android。

## 为什么要做这个

参考项目是一套功能很全的政务演示系统（FastAPI + Android + MCP + Milvus + MinIO），它的**架构值得学，但功能过多**——官方数字人 SDK 一项就占了仓库 95% 的体积，还拖着 Milvus、etcd、LibreOffice 三个重依赖。本项目把它**砍到只剩骨架**，换一个更小的业务领域重写，用最少的基础设施去练最核心的那几个工程问题：

| 练什么 | 在哪一阶段 |
| --- | --- |
| 按金额动态生成审批链（数据驱动，不是硬编码 if/else） | M6 |
| 预算的并发预留与释放（条件更新，不是先查再写） | M7 |
| 三单匹配（订单 / 收货 / 发票对账） | M10 |
| 幂等、乐观锁、事件流、只追加审计 | M5 起贯穿 |
| 带权限继承与人工确认的 Agent 工具调用 | M12+ |

## 仓库组成

| 目录 / 文件 | 作用 |
| --- | --- |
| `backend/` | FastAPI 四层骨架、三个健康检查、pytest 分档、ruff、mypy |
| `frontend/` | React 18 + Vite + TypeScript + Tailwind v4 + TanStack Query |
| `docs/` | 专题文档（领域、AI、面试、参考项目、历史归档）—— 见下 |
| `scripts/` | 启动、回归、浏览器验收、本地模型管理 |
| `docker-compose.yml` | 薄封装，用 `include:` 引用仓库外的数据库编排 |
| `resume/` | 简历构建（交付物 + 构建脚本） |

## 文档导航（**按职责分工，不要重复读**）

| 我想…… | 去哪 |
| --- | --- |
| 知道现在做到哪、下一步做什么 | [NOW.md](NOW.md) |
| 查改造需求访谈：已确认、待确认、暂不改、优先级 | [REQUIREMENTS.md](REQUIREMENTS.md) |
| 找某个功能在哪个文件 | [PROJECT_INDEX.md](PROJECT_INDEX.md) |
| 跑起项目 / 提交前跑什么 | [RUNBOOK.md](RUNBOOK.md) |
| 查端口、版本、配置、环境坑 | [MAP.md](MAP.md) |
| 查"当初为什么这么选" | [DECISIONS.md](DECISIONS.md) |
| 查已知问题与真债 | [RISKS.md](RISKS.md) |
| 查某阶段的验收过了没有 | [PROGRESS.md](PROGRESS.md) |
| 查某阶段"学到了什么" | [Development progress.md](Development%20progress.md) |
| 懂业务规则 / 权限 / 接口 / 数据模型 | [docs/业务规则.md](docs/业务规则.md)、[docs/domain/权限矩阵.md](docs/domain/权限矩阵.md)、[docs/api/README.md](docs/api/README.md)、[docs/ER-图.md](docs/ER-图.md) |
| 做 AI 相关的事 | [docs/AI-评测baseline.md](docs/AI-评测baseline.md)、[docs/ai/](docs/ai/) |
| 准备面试 / 写简历 | [docs/interview/](docs/interview/) |
| AI 改动的规矩（**AI 必读**） | [AGENTS.md](AGENTS.md) |

## 快速开始

```powershell
cd D:\procurement-app
.\scripts\dev-up.ps1 -WithApi -WithFrontend     # Docker + 数据库 + 后端 + 前端
.\scripts\seed.ps1                              # 基础主数据（幂等；新库建议跑一次）
.\scripts\seed-demo.ps1                         # 端到端演示数据：12 条覆盖全状态的采购单
```

浏览器打开 <http://localhost:5173>，用 `admin` / `Dev-Passw0rd!` 登录
（7 个演示账号见 [docs/domain/权限矩阵.md](docs/domain/权限矩阵.md) 第四节）。

**完整步骤、每一步的验证状态、以及四条常见故障的处理**在 [RUNBOOK.md](RUNBOOK.md)。
**不想开终端**可以直接双击 `启动项目.bat`。

**AI 功能需要一个本地模型**（制度助手的 embedding 用它）：

```powershell
.\scripts\ollama.ps1 -Serve      # 一个窗口常驻
.\scripts\ollama.ps1 -Pull       # 另一个窗口：拉默认模型
```

不装它的话，知识库上传与问答会**明确报"embedding 调用失败"**，不会静默退回哈希。

## 容器化与持续集成（阶段 1 交付底座）

不用 Python/Node 环境也能起全栈：数据库、迁移、后端、前端各一个容器，前端容器里的 nginx 同源反代 `/api` 与 `/health`。

```powershell
cd D:\procurement-app
docker compose up -d --build          # db + migrate + api + web
docker compose ps                     # 四个容器都 healthy / migrate 是 Exited(0)
docker compose logs -f api
docker compose down                   # 停全部（**不要加 -v**，会删数据卷）
```

本机 8000/5173 已被开发服务器占用时，换端口：

```powershell
$env:API_PORT='8010'; $env:WEB_PORT='5174'; docker compose up -d --build api web
```

打开 <http://localhost:5173>（或 `$env:WEB_PORT`）即可。三处设计取舍：

| 决定 | 为什么 |
| --- | --- |
| 迁移放进一次性的 `migrate` 容器，而不是 `api` 启动时顺手跑 | 多副本时不会并发跑同一个迁移；迁移失败时 api 根本不启动 |
| 前端容器自带 nginx 反代，不让浏览器直连后端 | 同源 = 不需要 CORS，也没有第二套跨域配置要维护 |
| 镜像装 `requirements.lock.txt` | 构建可复现；代价是镜像里带 pytest/ruff（宁可大一点） |

**CI**（`.github/workflows/ci.yml`）三组并行任务：后端（ruff / mypy / 迁移**升-回滚-再升** / 全部 pytest）、前端（tsc / vitest / build）、镜像可构建。
**知识库评测门禁不进 CI** —— 它依赖本机 Ollama 真模型，runner 上没有；假装跑会让绿色变成假信号，所以只在有模型的机器上跑（[RUNBOOK.md](RUNBOOK.md) 第 2.1 节）。

## 可观测（阶段 2）

`/metrics` 按 Prometheus 文本格式暴露五组数，加上一个可选的 Prometheus + Grafana 看板：

| 指标 | 回答 |
| --- | --- |
| `http_requests_total{method,route,status}` | 哪条路由、什么状态码、多少请求（路由是**模板**，不会因 id 炸成几千条线） |
| `http_request_duration_seconds{method,route}` | 延迟分位（P50/P95/P99 由 `histogram_quantile` 算） |
| `http_inflight_requests` | 此刻多少请求在途 |
| `db_query_duration_seconds{operation}` | 数据库慢不慢（按语句类型） |
| `db_slow_queries_total{operation}` | 有多少次查询慢到需要看日志（阈值 0.5s，日志带 `request_id`） |

```powershell
docker compose up -d --build migrate api web                 # api 要重建才带 /metrics
docker compose --profile monitoring up -d prometheus grafana
# Prometheus http://127.0.0.1:9090 · Grafana http://127.0.0.1:3000（admin/admin）
```

`/metrics` **不经 nginx**（nginx 只反代 `/api/` 与 `/health/`），所以浏览器和公网拿不到它；也没有配鉴权 —— Prometheus 抓取端发不了登录态，真要对外应在反代层限网段。指标是进程内的，多副本时每个副本各一份（细节见 [RUNBOOK.md](RUNBOOK.md) 1.9）。

## 目录结构与四层依赖

```
backend/app/
├── domain/          纯 Python 业务逻辑 —— 禁止 import 任何框架
├── application/     用例编排 —— 事务边界在这一层（ports.py + coordinators/）
├── boundaries/http/ HTTP 边界 —— 只解析 / 校验 / 鉴权
└── infrastructure/  适配器与组合根（records/ ORM、repositories/ 数据访问）

frontend/src/
├── api/client.ts    统一 HTTP 客户端（401 续期重放、统一错误体）
├── components/      跨页组件（ui.tsx 界面原语、两个时间轴）
├── lib/money.ts     元 ⇄ 分**唯一入口**；lib/sse.ts SSE 切帧
├── pages/           页面
└── index.css        设计令牌（Tailwind v4 @theme）—— 换风格只动这一个文件
```

**依赖方向是单向的**：`boundaries` → `application` → `domain`；`infrastructure` 实现端口，不反向依赖。

各层"允许 / 禁止"的对照表、完整目录职责（含容器与监控栈）、当前 33 张表逐表清单，
唯一权威在 [MAP.md](MAP.md) 第五、八节；按任务找文件在 [PROJECT_INDEX.md](PROJECT_INDEX.md)。
上面的树只是给新人的第一屏，不单独维护。

## 阶段与进度

M0–M12 十三个阶段为规划基线，之后追加 M13–M18 与"工程级之后"的阶段 1–6；M12 暂不做。
主干 + M13–M18 + 阶段 1–6 + 业务亮点 A（供应商绩效）全部 ✅（结项报告见 [docs/工程级完成-结项报告.md](docs/工程级完成-结项报告.md)），
阶段 6（前端体验改造）于 2026-11-03 完成 —— 详见 [NOW.md](NOW.md)。

**逐阶段状态、完成日期与验收证据的唯一权威在 [PROGRESS.md](PROGRESS.md)**（顶部进度总览）；
**"学到了什么、为什么这么选"**在 [Development progress.md](Development%20progress.md)。这里不复制阶段表。

## 规模（2026-11-12 实测）

| 维度 | 数值 |
| --- | --- |
| 后端源码 | **124** 个 `.py` |
| 数据表 / 迁移 | **33** 张（ORM 模型）/ **31** 个迁移，head `b3e8f1a6c9d2` |
| HTTP 接口 | **73** 条路径 / **84** 个操作 |
| 前端源码 | **52** 个 `.ts/.tsx` |
| 测试 | `pytest -m ""` **958 passed**（unit + integration） |
| 一条命令回归 | `.\scripts\回归验收.ps1` **14 步，退出码 0** |

## 验收与测试

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1        # 14 步：分层自查 → 后端全量 → ruff/mypy → 前端三件
                              # → 起服务 → 冒烟 → 探针 → 浏览器自检 → 知识库实测
                              # → 窄屏自检 → 知识库评测门禁 → 清理与残留回查
```

**退出码 0 = 全过**；任何一步失败会**停在那一步**并打印原始输出。
它**没有任何开关** —— 有开关就一定会出现"这次时间紧、少跑一项"。

**14 步的清单与各步实测数字**只在 [RUNBOOK.md](RUNBOOK.md) 第 2.1 节维护一份（最近一次全绿 2026-11-12：`958 passed`、浏览器 25/25、门禁 113 条、退出码 0）。

**单独跑（不在回归入口里的两个）**：
`node scripts\m6-页面实测.mjs` —— **51/51**，含截图（需外部已开好的 Edge，9222 端口）；
`backend\scripts\concurrent_stress.py` —— **8/8 并发断言** + QPS/P50/P95/P99/错误率
（数字与口径、容量边界见 [结项报告](docs/工程级完成-结项报告.md) 第三节）。

> 想单独跑某一项、或想清测试数据：见 [RUNBOOK.md](RUNBOOK.md) 第二、三节。

## 停止与数据

```powershell
cd D:\develop\procurement
docker compose stop        # 停止但保留数据
```

**绝对不要用 `docker compose down -v`。** 本项目用 bind mount，
`down -v` 其实删不掉 `data\postgres`，但别养成这个习惯——换个项目就是数据全没了。

数据库数据落在 `D:\develop\procurement\data\postgres`，与代码仓库解耦。

## 协作约定

本仓库有 AI 助手参与开发，因此对"改动边界"有明确约定，写在 [AGENTS.md](AGENTS.md)：

- 改动只允许落在**用户点名的对象**，以及**为完成它必须动用的工具**上；其余一律只提不做。
- 点名的改动做完即停，不做"顺手优化"和"进一步完善"。
- 顺带发现的问题写进「待你确认的改动」清单（标 P1/P2/P3），当场不改。
- 不得用推测补足需求；需要更多信息时先问清，或只做能确定的部分。

**技术纪律十一条**（`domain/` 不依赖框架、仓库只 `flush()`、金额整数分、幂等、乐观锁条件更新、
事件只追加、附件 UUID 存盘、权限写进 `WHERE` 等）以及**文档读写规则**同样在 [AGENTS.md](AGENTS.md)。

## 已知限制

完整清单（含真债与保护措施）在 [RISKS.md](RISKS.md)。最需要知道的四条：

| 限制 | 说明 |
| --- | --- |
| **恢复链路的边界** | 全量备份、恢复演练、**WAL 归档 + PITR 都已就位**（M17.4，见 [RUNBOOK.md](RUNBOOK.md) 2.7–2.8）。剩下的边界是**备份与归档同盘**：本机坏了一起没，上生产要把归档挪到另一块盘或对象存储。见 [RISKS.md](RISKS.md) 第一节第 11 条 |
| Docker Desktop **刻意**未设开机自启 | 每次开工要手动启动引擎（`dev-up.ps1` 一条命令搞定） |
| `docker-compose.yml` 依赖目录布局 | `include:` 用相对路径，要求代码仓库与基础设施目录**同级**；否则需改一行 |
| M12 桌面壳与移动端暂不做 | 加分项，不影响主干学习目标 |

## 参考项目

本项目在架构上参考了一套下载来的政务演示系统（**只当参考书，绝不改动它**）：

- 位置：`D:\项目代码\-AI--main`
- 技术档案：[docs/reference/AI--main/项目技术清单.md](docs/reference/AI--main/项目技术清单.md)
- 裁剪与替换思路：[docs/reference/AI--main/改造与轻量化方案.md](docs/reference/AI--main/改造与轻量化方案.md)

主要借鉴的是它的**分层方式**（边界 / 协调者 / 领域 / 基础设施、端口抽象、组合根）、
**受限规则 DSL**、**幂等与乐观锁的写法**、**事件与审计只追加**，
以及**「没有来源就不回答」的溯源策略**。代码全部重写，不复制。

刻意不借鉴的：它的巨型文件（单个 `repositories.py` 3,589 行）、
它的重依赖（Milvus / etcd / MinIO / LibreOffice）、它 60 多个环境变量。

## 许可

个人学习项目，未声明开源许可。参考项目的许可以其自身仓库为准。
