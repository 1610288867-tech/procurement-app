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

- AI 问答依赖本机 Ollama（embedding + 对话模型）。启动与模型准备见 [RUNBOOK 1.4/1.7](RUNBOOK.md)；没有它，知识库上传/问答会**明确报 embedding 失败**，不会静默退回哈希。
- 完整启动、故障处理、换端口见 [RUNBOOK](RUNBOOK.md)；不想开终端可双击 `启动项目.bat`。
- 不想装 Python/Node：`docker compose up -d --build`（db + migrate + api + web 四容器）。

## 技术栈与规模

| 层 | 技术 |
| --- | --- |
| 后端 | Python 3.12 / FastAPI / SQLAlchemy 2 async / Alembic。四层：`boundaries` → `application` → `domain`，`infrastructure` 实现端口 |
| 数据 | PostgreSQL 16 + pgvector；**33 张表 / 31 个迁移** |
| 前端 | React 18 / TypeScript / Vite / Tailwind v4 / TanStack Query |
| 交付 | Docker Compose（db + migrate + api + web）/ GitHub Actions / Prometheus + Grafana |

| 规模（2026-11-13 实测） | 值 |
| --- | --- |
| 后端源码 / 前端源码 | **126** 个 `.py` / **55** 个 `.ts,.tsx` |
| HTTP 接口 | **74** 条路径 / **85** 个操作 |
| 测试 | `pytest -m ""` **981 passed**；前端 44 passed |
| 一条命令回归 | `.\scripts\回归验收.ps1` **14 步，退出码 0** |

技术约束：不引入 Redis / 消息队列 / 独立向量库；容器、CI、监控与配置的细节在 [RUNBOOK](RUNBOOK.md) 与 [MAP](MAP.md)，这里不重复。

## 文档导航

| 我想…… | 去哪 |
| --- | --- |
| 现在做到哪、下一步做什么 | [NOW](NOW.md) |
| 跑起来 / 提交前跑什么 | [RUNBOOK](RUNBOOK.md) |
| 端口、版本、配置、环境坑 | [MAP](MAP.md) |
| 阶段验收 / 学到了什么 | [PROGRESS](PROGRESS.md) / [Development progress](Development%20progress.md) |
| 规则与硬约束（AI 必读） | [AGENTS](AGENTS.md) |
| 改造需求 / 关键决策 / 结项报告 | [REQUIREMENTS](REQUIREMENTS.md) / [DECISIONS](DECISIONS.md) / [结项报告](docs/工程级完成-结项报告.md) |
| 找某个功能在哪个文件 | [PROJECT_INDEX](PROJECT_INDEX.md) |
| 业务规则 / 权限 / API / 数据模型 | [业务规则](docs/业务规则.md) / [权限矩阵](docs/domain/权限矩阵.md) / [API](docs/api/README.md) / [ER 图](docs/ER-图.md) |
| AI 评测 / 面试材料 | [AI baseline](docs/AI-评测baseline.md) / [docs/ai](docs/ai/) / [docs/interview](docs/interview/) |

## 验证

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1
```

**退出码 0 = 全过**；任一步失败会停在那一步并打印原始输出。它覆盖分层自查、后端全量、静态检查、前端三件、真实服务冒烟、静默失败探针、浏览器 / 知识库 / 窄屏、AI 质量门禁、清理。14 步清单与各步数字的唯一权威在 [RUNBOOK 2.1](RUNBOOK.md)。

单独跑：`m6-页面实测.mjs`（51 项，需外部 Edge 9222，**未纳入 14 步**）、`concurrent_stress.py`（8 项并发）——见 RUNBOOK 2.4。

## 停止与数据

```powershell
cd D:\develop\procurement
docker compose stop        # 停止但保留数据
```

**不要用 `docker compose down -v`**（会删数据卷）。数据库数据在 `D:\develop\procurement\data\postgres`，与代码仓库解耦。

## 已知限制

完整清单在 [RISKS](RISKS.md)。最需要知道的四条：

- **备份与 WAL 归档同盘**：本机坏了一起没；上生产要把归档挪到另一块盘或对象存储。
- Docker Desktop 刻意未设开机自启；`docker-compose.yml` 用相对路径引用仓库外编排，要求目录同级。
- 默认 JWT 密钥、演示账号、Cookie `secure=False` —— **不能直接用于公网**。
- M12 桌面壳 / 移动端、部分收货、拆单、MCP 写操作：明确不做（理由见 [DECISIONS](DECISIONS.md) 第七节）。

## 协作约定

改动只落在用户点名的对象上；做完即停；顺带发现写进「待你确认」清单。技术纪律（`domain/` 不依赖框架、仓库只 `flush()`、金额整数分、幂等、乐观锁条件更新、事件只追加、附件 UUID 存盘、权限写进 `WHERE`）全文在 [AGENTS](AGENTS.md)。

## 参考项目与许可

架构参考一套下载来的政务演示系统：借它的分层、规则 DSL、幂等/乐观锁、事件/审计只追加、「没有来源不回答」；代码全部重写。技术档案见 [项目技术清单](docs/reference/AI--main/项目技术清单.md)。

个人学习项目，未声明开源许可。
