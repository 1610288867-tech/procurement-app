# 企业采购审批系统

一套**个人学习项目**：从零实现「采购申请 → 动态审批 → 预算 → 询价 → 履约 → 三单匹配 → 付款」，并配套一个带引用溯源的制度问答助手。

**练的是**：按金额动态生成审批链（数据驱动）、预算并发预留/释放（条件更新）、三单匹配、幂等与乐观锁、只追加事件与审计、带权限继承和人工确认的 Agent 工具调用。

## 5 分钟跑起来

```powershell
cd D:\procurement-app
.\scripts\dev-up.ps1 -WithApi -WithFrontend   # Docker + 数据库 + 后端 + 前端
.\scripts\seed.ps1                           # 首次建库：基础主数据与账号（幂等）
.\scripts\seed-demo.ps1                       # 可选：12 条全状态演示数据
```

打开 <http://localhost:5173>，用 `admin` / `Dev-Passw0rd!` 登录；演示账号见 [权限矩阵](docs/domain/权限矩阵.md)。
5173 被其它服务占用时启动脚本会报错退出；被已运行的前端占用时会识别并跳过。需要时先停止占用进程，或按 RUNBOOK 1.3 换端口。

- AI 问答默认使用本地 llama.cpp 运行时（Qwen3-4B-Instruct-2507 Q4_K_M + BGE-small；模型清单见 `backend/config/models/`）。按 `KNOWLEDGE_LLM_PROVIDER` / `KNOWLEDGE_EMBEDDING_PROVIDER` 可切换 OpenAI 兼容远端或 `local` 离线 embedding；没有模型运行时会**明确报 embedding 失败**，不会静默退回哈希。准备与冒烟命令见 [RUNBOOK 1.8](RUNBOOK.md)。
- 完整启动、故障处理、换端口见 [RUNBOOK](RUNBOOK.md)；不想开终端可双击 `启动项目.bat`。
- 不想装 Python/Node：`docker compose up -d --build`（db + migrate + api + web 四容器）。

## 技术栈与规模

| 层 | 技术 |
| --- | --- |
| 后端 | Python 3.12 / FastAPI / SQLAlchemy 2 async / Alembic。四层：`boundaries` → `application` → `domain`，`infrastructure` 实现端口 |
| 数据 | PostgreSQL 16 + pgvector；**42 张表（2026-12-20 实测）/ 43 个迁移（alembic history 实测）** |
| 前端 | React 18 / TypeScript / Vite / Tailwind v4 / TanStack Query |
| 交付 | Docker Compose（db + migrate + api + web）/ GitHub Actions / Prometheus + Grafana |

当前源码规模、接口数量、测试与最近完整回归统一见 [NOW.md](NOW.md)；本文件不另存一组会漂移的数字。

技术约束：不引入 Redis / 消息队列 / 独立向量库；容器、CI、监控与配置的细节在 [RUNBOOK](RUNBOOK.md) 与 [MAP](MAP.md)，这里不重复。

## 先理解项目

[项目导览](docs/项目导览.md) 按“业务闭环 → 架构模块 → 三个核心 → 学习顺序 → 固定演示”组织，适合从头理解本项目。

## 文档导航

| 我想…… | 去哪 |
| --- | --- |
| 现在做到哪、下一步做什么 | [NOW](NOW.md) |
| 跑起来 / 提交前跑什么 | [RUNBOOK](RUNBOOK.md) |
| 端口、版本、配置、环境坑 | [MAP](MAP.md) |
| 阶段验收与复盘 | [PROGRESS](PROGRESS.md) |
| 规则与硬约束（AI 必读） | [AGENTS](AGENTS.md) |
| 改造需求 / 关键决策 / 历史归档 | [REQUIREMENTS](REQUIREMENTS.md) / [DECISIONS](DECISIONS.md) / [history](docs/history/README.md) |
| 找某个功能在哪个文件 | [PROJECT_INDEX](PROJECT_INDEX.md) |
| 业务规则 / 权限 / API / 数据模型 | [业务规则](docs/业务规则.md) / [权限矩阵](docs/domain/权限矩阵.md) / [API](docs/api/README.md) / [ER 图](docs/ER-图.md) |
| AI 评测 / 面试与简历 | [AI baseline](docs/AI-评测baseline.md) / [面试与简历](docs/interview/面试与简历.md) |

## 验证

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1
```

**退出码 0 = 全过**；任一步失败会停在那一步并打印原始输出。它覆盖分层自查、后端全量、静态检查、前端三件、真实服务冒烟、静默失败探针、浏览器 / 知识库 / 窄屏、AI 质量门禁、清理。14 步清单与各步数字的唯一权威在 [RUNBOOK 2.1](RUNBOOK.md)。

单独跑：`m6-页面实测.mjs`（51 项，需外部 Edge 9222，**未纳入 14 步**）、`concurrent_stress.py`（8 项并发）——见 RUNBOOK 2.4。

## 停止与数据

```powershell
cd D:\procurement-app
docker compose stop        # 停止但保留数据
```

**不要用 `docker compose down -v`**。数据库数据在仓库内 `data\postgres`、WAL 归档在 `data\archive`（`.gitignore` 已排除，不进版本库）；`docker compose stop` 停止后数据原样保留。

## 已知限制

完整清单在 [RISKS](RISKS.md)。最需要知道的四条：

- **备份与 WAL 归档同盘**：本机坏了一起没；上生产要把归档挪到另一块盘或对象存储。
- Docker Desktop 刻意未设开机自启，由 `dev-up.ps1` 按需拉起；compose 已自包含在仓库里，克隆后无需调整路径。
- 默认 JWT 密钥、演示账号、Cookie `secure=False` —— **不能直接用于公网**。
- M12 桌面壳 / 移动端、部分收货、拆单、MCP 写操作：明确不做（理由见 [DECISIONS](DECISIONS.md) 第七节）。

## 协作约定

改动只落在用户点名的对象上；做完即停；顺带发现写进「待你确认」清单。技术纪律（`domain/` 不依赖框架、仓库只 `flush()`、金额整数分、幂等、乐观锁条件更新、事件只追加、附件 UUID 存盘、权限写进 `WHERE`）全文在 [AGENTS](AGENTS.md)。

## 参考项目与许可

架构参考一套下载来的政务演示系统：借它的分层、规则 DSL、幂等/乐观锁、事件/审计只追加、「没有来源不回答」；代码全部重写。技术档案见 [项目技术清单](docs/reference/AI--main/项目技术清单.md)。

个人学习项目，未声明开源许可。
