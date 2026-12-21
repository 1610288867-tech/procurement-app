# RUNBOOK · 启动与验证操作手册

> 本文件是操作命令的唯一权威。环境事实看 `MAP.md`，当前状态看 `NOW.md`。
> “文档写有命令”不代表本次已执行；报告结果时必须附当前实测。
> 最后核实：2026-12-01（压缩操作说明；核心启动与分层测试于当天实测）

## 一、启动

### 1.1 本机一键启动

优先使用 PowerShell 7：

```powershell
cd D:\procurement-app
pwsh.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-up.ps1 -WithApi -WithFrontend
```

也可双击 `启动项目.bat`。批处理优先调用 `pwsh.exe`，没有 PowerShell 7 时回退 Windows PowerShell 5.1。

| 入口 | 用途 |
| --- | --- |
| `scripts/启动-数据库.bat` | 只调用 `dev-up.ps1` 启动 Docker 引擎和数据库容器，不构建或启动应用 |
| `scripts/启动-前后端.bat` | 调用 `start.ps1` |
| `scripts/启动-后端.bat` / `启动-前端.bat` | 单独启动一端 |
| `scripts/灌演示数据.bat` | 基础种子数据 |

`dev-up.ps1` 负责 Docker/compose，`start.ps1` 负责应用进程；`.bat` 不保存第二套启动逻辑。
启动后访问 `http://localhost:5173`，API 文档为 `http://127.0.0.1:8000/docs`。
演示账号以 `docs/domain/权限矩阵.md` 第四节为准。

### 1.2 首次初始化与演示数据

本机已有 `.venv` 和 `node_modules` 时跳过环境安装。换机器执行：

```powershell
cd backend
py -3.12 -m venv .venv
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m pip install -r requirements.txt --only-binary=:all:
.\.venv\Scripts\python.exe -m alembic upgrade head

cd ..\frontend
npm install
```

启动后按需灌数据：

```powershell
.\scripts\seed.ps1          # 基础账号、部门、品类、供应商和预算；幂等
.\scripts\seed-demo.ps1     # 可选：12 条 DEMO- 全状态演示单

cd backend
.\.venv\Scripts\python.exe scripts\seed_knowledge.py   # 可选：制度；需要可用的 embedding 运行时（默认 llama.cpp BGE）
```

`seed-demo.ps1` 的 `-Reset` 会重建 DEMO- 数据，`-Purge` 会清理该数据集；执行前先确认对象。

### 1.3 分步与换端口

```powershell
.\scripts\dev-up.ps1
.\scripts\start.ps1
.\scripts\start.ps1 -ApiOnly
.\scripts\start.ps1 -WebOnly
```

`start.ps1` 固定使用 8000/5173。需要换端口时分别运行：

```powershell
.\scripts\run-api.ps1 -Port 8001
.\scripts\run-web.ps1 -ApiPort 8001 -Port 5174
```

只改一端会导致前端代理仍访问旧端口。`run-web.ps1` 通过 `VITE_API_TARGET` 修改 Vite 的 `/api` 和 `/health` 代理。

`start.ps1` 会校验预期服务：后端要求 `/health/live` 返回 200 和 `status=ok`，前端要求根路径 200 且返回前端 HTML 标记；请求的服务未就绪或数据库未就绪时以非零状态退出。

### 1.4 AI 服务与配置

默认配置是本地 llama.cpp 运行时（`KNOWLEDGE_LLM_PROVIDER=llamacpp`、
`KNOWLEDGE_EMBEDDING_PROVIDER=llamacpp`），模型清单见 1.8。修改 `backend/.env` 后必须重启后端。

可选远端 OpenAI 兼容服务（云端或外部 llama-model 服务）：

```ini
KNOWLEDGE_LLM_PROVIDER=openai
KNOWLEDGE_LLM_BASE_URL=http://127.0.0.1:8081/v1
KNOWLEDGE_LLM_API_KEY=llama.cpp-local
KNOWLEDGE_LLM_MODEL=qwen3-4b-instruct-2507-q4km
```

- `provider=openai` 时上述三项齐全才启用远端对话 Agent；`provider=llamacpp` 时由清单与本地运行时提供。
- 全容器路径不运行宿主机 Ollama 或 Windows 可执行文件：compose 默认把 `KNOWLEDGE_LLM_PROVIDER` / `KNOWLEDGE_EMBEDDING_PROVIDER` 设为 `openai`，指向外部 OpenAI 兼容 llama-model 服务（默认 `host.docker.internal:8081/8082`）；embedding 地址由 `KNOWLEDGE_EMBEDDING_BASE_URL` 指定。
- 没有 embedding 服务时明确失败，不静默退回另一套向量空间。

### 1.8 llama.cpp 本地运行时

默认配置：

```ini
KNOWLEDGE_LLM_PROVIDER=llamacpp
KNOWLEDGE_EMBEDDING_PROVIDER=llamacpp
LLAMACPP_CHAT_MANIFEST=config/models/qwen3-4b-instruct-2507-q4km.json
```

- runtime 默认检测 `backend/.llamacpp/llama-server.exe`；该目录与权重不进 Git。运行时会自动加载同目录 `cuda_v12/ggml-cuda.dll`（设置 `GGML_BACKEND_PATH` 并补充 `PATH`）；手工指定 `GGML_BACKEND_PATH` 时以显式值为准。2026-12-19 阶段 5 已移出未使用的 `cuda_v13`/`rocm_v7_1`/`vulkan` 后端，仅保留 `cuda_v12`；更新运行时包时需一并恢复所需后端目录。
- 模型资产由 `backend/config/models/*.json` 钉住 URL、大小、SHA256、模板、上下文、许可证和 runtime version；缺失时 HTTPS 下载到临时文件、校验后原子改名（也支持清单声明的仓库内离线包）。
- chat / embedding 懒加载在 8081 / 8082，仅监听 `127.0.0.1`；应用 lifespan 统一停机回收。
- 真实协议冒烟：

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\llamacpp_smoke.py --chat --embedding
```

- 本机没有 `ollama` 提供商、回退脚本或 `.ollama` 运行时依赖；默认模型为 Qwen3-4B-Instruct-2507 Q4_K_M。

### 1.5 全容器与监控

```powershell
docker compose up -d --build
docker compose ps
docker compose logs -f api
```

- 启动 db、一次性 migrate、api、web；migrate 应 Exited (0)，api/web 应 healthy。
- 全容器首次启动后灌基础数据：`docker compose exec api python -m scripts.seed`（镜像已包含 backend/scripts，不需要宿主机 Python）。
- 端口冲突时可先设 `$env:API_PORT='8010'`、`$env:WEB_PORT='5174'`。
- 改迁移后同时重建两个镜像：

```powershell
docker compose build api migrate
docker compose up -d migrate api
```

可选监控：

```powershell
docker compose --profile monitoring up -d prometheus grafana
curl.exe -sS http://127.0.0.1:9090/api/v1/targets
curl.exe -sS http://127.0.0.1:8000/metrics
```

Prometheus 默认 9090，Grafana 默认 3000。`/metrics` 不经前端 nginx，必须直连 API；真实环境需另行限制暴露并更换 Grafana 凭据。

## 二、验证

### 2.1 固定完整回归

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1
```

固定 14 步、无开关，退出码 0 才表示全过：

1. 三条分层自查与自证探针；
2. 后端全量 pytest；
3. Ruff + Mypy；
4. 前端 tsc；
5. 前端 Vitest；
6. 前端生产构建；
7. 确保前后端运行；
8. 真实服务冒烟；
9. 静默失败与接缝探针；
10. 浏览器自检；
11. 知识库实测；
12. 窄屏自检；
13. AI 质量门禁；
14. 测试数据清理与残留回查。

运行前：

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\testdata_cleanup.py --scope all
```

- 清理不得与测试并发。
- 先确保本机 llama.cpp 运行时与模型权重就绪（默认 4B + BGE-small，清单见 1.8）；后端按需懒启动 8081/8082。运行时不可用会导致知识库与 Agent 相关步骤明确失败。
- 受限环境（DSH 沙箱）下，生产构建的 esbuild 清理 `%TEMP%` 会被拒绝：以重定向 `TMP/TEMP/TMPDIR` 到仓库内目录（如 `.tmp\regression-tmp`）的方式启动本脚本。
- 浏览器脚本不得同时占用 9222；m11 使用 9333。
- 最近一次完整通过记录见 `NOW.md`，不能当作当前自动证据。

### 2.1.1 Agent 任务 Worker

Worker 是独立进程，只执行 `agent_tasks` 里的只读问答 handler；不要把它当作业务写 Worker 使用。

```powershell
# 先启动 db/api，再在 backend 目录启动 Worker
cd D:\procurement-app
.\scripts\dev-up.ps1 -WithApi -WithFrontend
cd backend
.\.venv\Scripts\python.exe scripts\agent_task_worker.py
```

- 每个 Worker 随机命名；同一任务由 `FOR UPDATE SKIP LOCKED` + 版本栅栏保证只被一个 Worker 执行。
- 过期 `RUNNING` 只能被显式恢复事件接管；不要手工把 RUNNING 改成 QUEUED。
- 每用户同时最多 2 个活跃任务；当前最多尝试 2 次。
- 四类崩溃检查点、通知合并与客户端去重已于 2026-12-16 专项验收通过；仍不得接审批、付款、定标等业务写任务。恢复只续接任务创建后的 Agent run，`FINISHED` 结果直接交付，不重复执行。
- 阶段 4 的业务事件通知走 `event_outbox` / `event_deliveries`；客户端从 `GET /api/v1/event-notifications` 按收件人 `seq` 水位增量读取。该接口只读、只投应用内通知，不接外部信道。
- 并行只读实验见 `backend/scripts/agent_parallel_read_experiment.py`：独立会话结果一致，但共享 AsyncSession 抛 `InvalidRequestError`，因此当前不采纳并行；证据在 `backend/scripts/eval/agent-parallel-read-experiment-2026-12-15.json`。

### 2.2 手工分层验证

```powershell
cd backend
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m pytest -m unit
.\.venv\Scripts\python.exe -m pytest -m integration
.\.venv\Scripts\python.exe -m pytest -m ""
.\.venv\Scripts\python.exe -m ruff check app tests scripts
.\.venv\Scripts\python.exe -m mypy app --ignore-missing-imports

cd ..\frontend
npx tsc --noEmit
npx vitest run
npm run build
```

纯文档改动只运行：

```powershell
node scripts\检查文档链接.mjs
```

### 2.3 三条分层自查

```powershell
$appDir = (Resolve-Path .\backend\app).Path

Get-ChildItem "$appDir\domain" -Recurse -Filter *.py |
  Select-String -Pattern "import (fastapi|sqlalchemy|redis|httpx|minio)"

$allowedFloatColumns = @("support_rate", "top_score")
Get-ChildItem "$appDir\infrastructure\records" -Recurse -Filter *.py |
  Select-String -Pattern "^\s*(\w+):\s*Mapped\[float" |
  Where-Object { $n = ($_.Line -split ":")[0].Trim(); $n -notin $allowedFloatColumns }

Get-ChildItem "$appDir\infrastructure\repositories" -Recurse -Filter *.py |
  Select-String -Pattern "\.commit\(\)"
```

三条均应无输出。不得改成不递归的 `Select-String -Path app\**\*.py`。
完整回归会额外创建必然违约的临时文件，证明扫描器确实能命中；修改扫描逻辑时必须保留该自证探针。

### 2.3.1 依赖方向（import-linter，2026-12-03 起）

```powershell
cd backend
.venv\Scripts\lint-imports
.venv\Scripts\python.exe scripts\import_linter_probe.py
```

- 契约在 `backend\.importlinter`（**纯 ASCII**：Windows 按 GBK 读 INI，中文会炸）；版本钉在 `requirements.lock.txt`。
- 第一批只固化 domain 的依赖方向（禁 application/boundaries/infrastructure 与 fastapi/sqlalchemy/redis/httpx/minio/alembic）；其余三层的规则先盘点真实违规再扩。
- 探针在 `app/domain` 种必然违约样本，断言 import-linter 真的会失败后还原；基线与探针都要绿。
- CI 后端作业在 mypy 之后跑 `lint-imports`。

### 2.4 专项验收入口

| 目标 | 命令 / 注意事项 |
| --- | --- |
| 浏览器主链 | `node scripts/浏览器自检.mjs`，自起独立 Edge |
| 窄屏 | `node scripts/窄屏自检.mjs`，不得与主浏览器自检并行 |
| 知识库 | `node scripts/m11-知识库实测.mjs`，使用 9333 |
| chat 集成测试 | pytest 的 `test_chat_session_persistence.py` / `test_api_chat_feedback.py` 走真实 SSE 聊天：需 8081/8082 空闲且不与其它负载并行，否则静默挂起（2026-12-19 实测） |
| m6 页面 | `node scripts/m6-页面实测.mjs`，需外部已开启 9222 Edge，不在固定回归内 |
| 真服务冒烟 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/m6_smoke.py` |
| 接缝探针 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/regression_probes.py` |
| 并发压测 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/concurrent_stress.py`；会占连接池，不与回归并行 |
| AI 门禁 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/knowledge_eval.py --gate` |
| Agent 独立评测 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/agent_eval.py --runs 3`；默认 diagnostic，真模型有波动，不属于固定门禁。阶段 0 任务级 holdout 用 `--suite holdout --runs 3 --save scripts/eval/<结果>.json`；`--save` 默认拒绝覆盖，只有明确替换证据才加 `--overwrite` |
| 偏差解释 verifier v2 | 在 backend 且模型运行时可用时执行 `./.venv/Scripts/python.exe scripts/policy_explanation_eval_v2.py --runs 3 --set all --save scripts/eval/policy-explanation-v2-baseline-<日期>-r3.json`；只评测，不改业务数据 |
| 实验 A · 强类型契约 | 在 backend 且模型运行时可用时执行 `./.venv/Scripts/python.exe scripts/policy_explanation_eval_contract.py --runs 3 --set all --save scripts/eval/policy-explanation-typed-contract-<日期>-r3.json`；负结果也保留 |
| 实验 B · Coordinator/Worker | 在 backend 且模型运行时可用时执行 `./.venv/Scripts/python.exe scripts/policy_explanation_eval_worker.py --runs 3 --set all --save scripts/eval/policy-explanation-bounded-worker-<日期>-r3.json`；串行 Worker，不并发占模型 |
| 优雅停机 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/shutdown_probe.py`；独立使用 8021，Windows 优雅退出码可能为 3 |
| MCP 只读面 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/mcp_probe.py` |
| 附件保留期治理 | 在 backend 运行 `./.venv/Scripts/python.exe -m scripts.attachment_retention --retention-days <天数>`；默认 dry-run，加 `--execute` 才物理删除已软删且超过保留期的文件。数据库审计记录保留 |
| WAL 归档盘点 | 在 backend 运行 `./.venv/Scripts/python.exe scripts/wal_archive_inventory.py`（可加 `--json`）；只读清单，不做删除 |
| 阶段 1 合成边界诊断 | 在 backend 运行 `./.venv/Scripts/python.exe -m scripts.stage1_diagnostic --save scripts/eval/stage1-synthetic-boundaries-<日期>.json`；不调用真实模型，只压 6/50/200 历史、前缀稳定、并发重试账本和大工具结果。真实业务压力继续跑下方既有专项与固定回归 |
| 阶段 1 失败归因 | 在 backend 运行 `./.venv/Scripts/python.exe -m scripts.stage1_attribution --diagnostic scripts/eval/<diagnostic>.json --holdout scripts/eval/<holdout>.json --synthetic scripts/eval/<合成诊断>.json --save scripts/eval/stage1-failure-attribution-<日期>.json`；`manual_pending` 保持未归因，不得自动算成模型失败 |
| 阶段 1 资源趋势 | 先确保 API 在跑，再在 backend 运行 `./.venv/Scripts/python.exe -m scripts.resource_trend --samples 30 --interval-seconds 1 --save scripts/eval/stage1-resource-trend-<日期>.json`；采样 API 常驻内存、DB 查询/连接和慢查询，DB/Worker 内存拿不到时保持 null |

### 2.5 清理与迁移

```powershell
cd backend
.\.venv\Scripts\python.exe scripts/testdata_cleanup.py --dry-run
.\.venv\Scripts\python.exe scripts/testdata_cleanup.py
.\.venv\Scripts\python.exe scripts/testdata_cleanup.py --scope all
```

清理只匹配写死的测试前缀，不应用于业务数据。先 dry-run，再决定是否真删。

```powershell
.\.venv\Scripts\python.exe -m alembic heads
.\.venv\Scripts\python.exe -m alembic upgrade head
```

当前 head 见 `NOW.md`。使用 `python -m alembic`，不要依赖本机可能静默失败的 `alembic.exe`。
新增枚举时同步修改 Python、状态机和数据库 CHECK；Alembic autogenerate 不会可靠发现 CHECK 内容变化。
迁移的回滚验证须在明确授权和可恢复数据前提下执行。

### 2.6 契约生成与漂移检查（2026-12-02 起）

```powershell
cd backend
.\.venv\Scripts\python.exe -m scripts.export_openapi   # 导出 backend\openapi.json（进程内，不需要起服务）
cd ..\frontend
npm run generate:api                                     # 生成 src/api/generated（类型 + 客户端）
```

- 两个产物**都进版本库**；改了后端接口不重新生成提交，CI 的 contract job 直接失败（git diff 门禁）。
- 生成的客户端经 `src/api/contract.ts` 绑到 client.ts 的传输层：Cookie、401 静默续期重放、幂等键头与手写 api 完全一致（`contract.test.ts` 钉住）。
- 关键接口的请求 / 响应 / 错误样例见 `docs/api/契约样例.md`。

## 三、备份与恢复

```powershell
cd D:\procurement-app
.\scripts\备份数据库.ps1
.\scripts\恢复演练.ps1
.\scripts\恢复演练.ps1 -Pitr
```

- 备份使用容器内 `pg_dump` + gzip，落在仓库根 `backups\`（`.gitignore` 已排除，不进版本库），默认保留 14 份并校验。
- 普通恢复演练恢复进临时数据库、核对表和行数，结束后清理临时库。
- PITR 演练验证指定时间点恢复，使用临时 5433 实例；源库会留下两行标记的 `pitr_probe` 证据表。
- 备份与 WAL 当前同盘，生产必须改为异盘或对象存储。
- WAL 归档回收必须先核对最新基础备份、PITR 窗口和归档器状态；不要按文件年龄自动删除。`wal_archive_inventory.py` 只生成清单。2026-12-19 阶段 5 已按此流程完成一次回收：新全量备份 `procurement-20261219T144237Z.sql.gz`、新基础备份 `base-20261219T144341Z`、恢复演练与 PITR 演练通过，旧 WAL 归档移出隔离区，`data/archive` 仅保留新基础备份之后的段。
- 改迁移、备份或恢复实现后，应重新执行相应演练；不得使用 `docker compose down -v`。

## 四、常见故障

| 现象 | 判断与处理 |
| --- | --- |
| 页面 500 且响应体为空 | 常为后端未运行或代理不可达；检查 8000，再看后端日志 |
| `/health` 404 | 该路由不存在；使用 `/health/live` 或 `/health/ready` |
| `/health/ready` 503 | 后端存活但数据库不可用；检查 db 容器和 DSN |
| 前端 127.0.0.1 不通 | 改用 `localhost`，Vite 可能只监听 IPv6 |
| 端口被占用 | 先识别 PID 和实际服务；不要仅因有监听就认定当前应用就绪 |
| 页面不是最新源码 | 区分 Vite 与旧 web 容器，按需重建 web |
| 登录失败或 429 | 核对种子账号；登录失败计数在数据库，重启后端不会清除 |
| embedding 调用失败 | 检查 llama.cpp 运行时 `backend/.llamacpp/llama-server.exe`、模型清单与权重文件；容器路径检查外部 `KNOWLEDGE_EMBEDDING_BASE_URL` 与 llama-model 服务 |
| WAL 归档卡死 | `pg_stat_archiver.failed_count` 增长且 `last_failed_wal` 不变：多为迁移残留同名段或陈旧 `.ready`。清理 `pg_wal/archive_status` 里指向已不存在段的 `.ready`，旧段移入 `data/archive/premigration/`；`SELECT pg_switch_wal()` 后看 `archived_count` 前进 |
| WAL 写入 PANIC | `could not write to file "pg_wal/xlogtemp.*": Interrupted system call` → 后端 SIGABRT、全库崩溃恢复数分钟；是 Windows 绑定挂载 I/O 抖动，不是业务回归（RISKS「数据库 I/O」）。恢复后重跑受影响步骤即可 |
| Agent 能启动但答非所问 | 先看 `/health/ai`，再区分依赖不可达、路由和模型效果 |
| 中文脚本输出编码错误 | 按 AGENTS 的 Python UTF-8 模板修正，不替换为 ASCII 符号 |
| 一键启动报「请求的服务未全部就绪」 | 子窗口可能闪退看不到报错：失败时 `start.ps1` 会把日志尾部贴进主窗口，完整日志在仓库 `logs\run-api.latest.log` 与 `logs\run-web.latest.log`（每次启动覆盖） |

## 五、停止

```powershell
# 结束 run-api/run-web 所在窗口，或在其中按 Ctrl+C
cd D:\procurement-app
docker compose stop
```

停止保留数据。禁止 `docker compose down -v`。

## 六、维护规则

- 启动、参数、验证方法变化时更新本文件；README 和其他文档只保留摘要与链接。
- 新脚本写入对应入口表，固定回归增减步骤时同步 14 步清单。
- 未执行的命令明确标“未验证”；实测结果写日期、范围和退出码，不把历史结果写成当前通过。
