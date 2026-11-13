# RUNBOOK · 有依据的操作与验证步骤

> **用途**：执行对应操作前读这一份。它是**启动与验证流程的唯一权威** ——
> [README.md](README.md) 只留"第一次怎么跑起来"的摘要，[MAP.md](MAP.md) 只讲环境事实。
>
> ⚠️ **读法**：每条都标了验证状态。
> **`✅ 已执行验证`** = 本文档作者在本机实跑过；
> **`⚠️ 未执行`** = 命令写法有依据（脚本自身或官方文档），但本次未跑，第一次用请留意输出。
> **文档里的步骤不构成执行授权** —— 删数据、改环境这类操作仍按 [AGENTS.md](AGENTS.md) 第三章 3.2 节。
>
> 最后核实：2026-11-13（H-001–H-004 后完整 14 步回归退出码 0；后端 981 passed）

## 一、初始化与启动

### 1.1 最省事：一键（✅ 已执行验证）

```powershell
cd D:\procurement-app
.\scripts\dev-up.ps1 -WithApi -WithFrontend     # Docker + 数据库 + 后端 + 前端
```

**不包含**演示数据；需要时（新库第一次）先跑 `.\scripts\seed.ps1`，
再按需跑 `.\scripts\seed-demo.ps1`（12 条覆盖全状态的 `DEMO-` 采购单）。

**只想双击**（`.bat` 只是转发给同名 `.ps1`，启动逻辑只有一份）：

| 双击 | 等于 |
| --- | --- |
| `启动项目.bat` | `dev-up.ps1 -WithApi -WithFrontend` + 打开浏览器 |
| `scripts\启动-数据库.bat` | `dev-up.ps1` |
| `scripts\灌演示数据.bat` | `seed.ps1` |
| `scripts\启动-前后端.bat` | `start.ps1` |
| `scripts\启动-后端.bat` / `启动-前端.bat` | `run-api.ps1` / `run-web.ps1` |

### 1.2 分步做（四步，✅ 已执行验证）

```powershell
cd D:\procurement-app

.\scripts\dev-up.ps1        # ① Docker 引擎 + PostgreSQL 容器，等 healthy 才返回
.\scripts\seed.ps1          # ② 基础主数据（幂等，反复跑安全；新库建议跑一次）
.\scripts\seed-demo.ps1     #    端到端演示数据（12 条 DEMO-；重复跑跳过，-Reset 重建）
.\scripts\start.ps1         # ③ 前后端各开一个新窗口；端口已有服务就跳过
                            #    地址：前端 5173 / 后端 8000
```

④ 浏览器打开 <http://localhost:5173>，登录：

**演示账号的唯一权威表在 [docs/domain/权限矩阵.md](docs/domain/权限矩阵.md) 第四节**
（7 人 / 8 角色，`GM` 由 `ADMIN` 兼任；口令统一 `Dev-Passw0rd!`，仅本地合成数据，
换任何真实环境必须改）。两个坑记住：`admin` **没有部门，所以看不到「我的申请」**；
审批入口则所有人都有（含 `admin`）。
`start.ps1` 开的那两个窗口**不要关**，关掉就等于停服务。

### 1.3 只起一半（✅ 已执行验证）

```powershell
.\scripts\dev-up.ps1 -WithApi          # Docker + 数据库 + 后端
.\scripts\dev-up.ps1 -WithFrontend     # Docker + 数据库 + 前端
.\scripts\start.ps1 -ApiOnly           # 只后端
.\scripts\start.ps1 -WebOnly           # 只前端
```

分工：`dev-up.ps1` 管基础设施，`start.ps1` 管应用；`-WithApi/-WithFrontend` 只是转发给
`start.ps1`，**没有第二份实现**。

**换端口**（`start.ps1` 把 8000/5173 写死，就绪探测与代理都按它配）：
别用 `start.ps1`，分别起 `run-api.ps1 -Port 8001` 与
`run-web.ps1 -ApiPort 8001 -Port 5174` —— `run-web.ps1` 会设 `VITE_API_TARGET`，
Vite 的 `/api`、`/health` 代理跟着改。只改一边的表现：页面一直转圈、日志里 `ECONNREFUSED 127.0.0.1:8000`。

### 1.4 本地模型（AI 功能需要）（✅ 已执行验证）

```powershell
.\scripts\ollama.ps1 -Serve     # 一个窗口常驻：起服务（Ctrl+C 停止）
.\scripts\ollama.ps1 -Pull      # 另一个窗口：拉 embedding 模型（48 MB）
.\scripts\ollama.ps1            # 看状态：模型目录 / 已装模型 / 该配什么
```

- **对话模型（7B）不走 `-Pull`**：本机到 registry 只有 50–210 KB/s，拉 4.4 GB 试过 4 次全失败。
  正确路径是从 ModelScope 下 GGUF，再 `.\scripts\导入GGUF.ps1`（导入后名字 `qwen2.5-7b-instruct`）。

- 模型目录是**项目内** `.ollama\models`（已 gitignore）；本脚本只在**自己的进程里**设
  `OLLAMA_MODELS`，**不碰用户环境变量**。
- ⚠️ **两种启动方式不要同时用**：从开始菜单/托盘启动的 Ollama 读的是**用户级**环境变量，
  **不会**用项目内的模型目录。
- **不装它**：知识库上传与问答会**明确报"embedding 调用失败"**，不会静默退回哈希。

### 1.5 AI 配置（`backend/.env`）（✅ 已执行验证）

```ini
KNOWLEDGE_LLM_BASE_URL=http://127.0.0.1:11434/v1
KNOWLEDGE_LLM_API_KEY=ollama
KNOWLEDGE_LLM_MODEL=qwen2.5-7b-instruct      # 本机当前模型（3B 已于 2026-10-17 删除）
```

- **三项齐了才会开启 Agent（工具调用）路径**；缺任何一项都退回本地抽取式兜底，
  那时问业务数据问题只会得到"制度中没有找到相关规定"。
- **模型名要写成 `qwen2.5-7b-instruct`**（`导入GGUF.ps1` 导入后的名字）。
  `ollama pull qwen2.5:7b` 在本机拉不动（registry 50–210 KB/s），拉下来的名字也对不上。
- **必须放在 `backend/.env`**（不是仓库根）——原因见 [MAP.md](MAP.md) 第四节。
- 改完**要重启后端**：运行中的实例不会重读 `.env`。
- 完整键表与本机实际值见仓库根 [.env.example](.env.example)。

### 1.6 换机器时的一次性步骤（⚠️ 未执行：本机 `.venv` 与 `node_modules` 已就绪）

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PYTHONUTF8 = "1"                                        # 中文注释会撞 GBK 解码
python -m pip install -r requirements.txt --only-binary=:all: # 不加会尝试源码编译并挂死
python -m alembic upgrade head                                # 用 -m 调，别调 alembic.exe（本机会静默退出 1）

cd ..\frontend
npm install
```

### 1.7 容器方式起全栈（✅ 已执行验证，2026-10-22）

不用装 Python/Node，只要有 Docker：

```powershell
cd D:\procurement-app
docker compose up -d --build          # db + migrate + api + web
docker compose ps                     # api/web 要 healthy；migrate 应该是 Exited (0)
docker compose logs -f api
docker compose down                   # 停全部（**不要加 -v**：会删数据卷）
```

- 本机 8000/5173 已被开发服务器占用时：`$env:API_PORT='8010'; $env:WEB_PORT='5174'`。
- 打开 `http://localhost:5173`（或 `WEB_PORT`）—— 前端容器里的 nginx 同源反代 `/api`、`/health`，
  浏览器不直连后端，所以**没有第二套 CORS 配置**。
- **容器里要用模型，Ollama 必须改监听地址**：默认 `127.0.0.1` 时容器连过去是
  `Connection refused`。另开一个窗口跑：

  ```powershell
  .\scripts\ollama.ps1 -Serve -Container    # 监听 0.0.0.0:11434（同局域网也能访问，演示后关掉）
  ```

  这时 `docker compose` 里的 api 默认走 `host.docker.internal:11434`。
  ⚠️ 别在 compose 里加 `extra_hosts: host-gateway` —— Docker Desktop 上反而 `Network is unreachable`（实测）。
- 迁移在**一次性容器**里跑（`migrate`），不是 api 启动时顺手跑：多副本不会并发迁移，
  迁移失败时 api 干脆不启动。
- ⚠️ **改过迁移之后，`api` 和 `migrate` 都要重建**：两者是**两个镜像**
  （`procurement-api` / `procurement-migrate`）。只 `build api` 再 `up -d api` 时，
  `migrate` 仍用旧镜像 —— 症状是 `FAILED: Can't locate revision identified by '<新 head>'`
  （2026-10-26 实测踩到，api 还因此被停掉）。正确做法：

  ```powershell
  docker compose build api migrate
  docker compose up -d migrate api
  ```

- 镜像按 `requirements.lock.txt` 装（47 个包，可复现）。构建时 pip 走清华镜像
  （`ARG PIP_INDEX_URL`），海外/CI 可以 `--build-arg PIP_INDEX_URL=https://pypi.org/simple` 覆盖。

### 1.8 CI（✅ 已执行验证：actionlint + 本地等价命令）

`.github/workflows/ci.yml` 三个并行 job：后端（ruff / mypy / 迁移**升-回滚-再升** / 全部 pytest）、
前端（tsc / vitest / build）、镜像可构建（api / web）。

```powershell
# 不联网也能验的等价命令（与 CI 同一套）
cd backend
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\mypy.exe app --ignore-missing-imports
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic downgrade -1
.\.venv\Scripts\python.exe -m alembic upgrade head
```

⚠️ **知识库评测门禁不在 CI 里**：它依赖本机 Ollama 真模型，GitHub runner 上没有。
假装跑会让"绿色"变成假信号 —— 门禁只在有模型的机器上跑（第 2.1 节的第 13 步）。

### 1.9 可观测：指标与看板（✅ 已执行验证，2026-10-23）

```powershell
cd D:\procurement-app
docker compose up -d --build migrate api web          # api 必须重建：新代码才带 /metrics
docker compose --profile monitoring up -d prometheus grafana

# 看抓取是否通（Targets 页也可以）
curl.exe -sS http://127.0.0.1:9090/api/v1/targets | Select-String '"health":"[a-z]+"'
curl.exe -sS http://127.0.0.1:8000/metrics | Select-Object -First 20
```

- Prometheus `http://127.0.0.1:9090`（`PROMETHEUS_PORT` 可覆盖）；
  Grafana `http://127.0.0.1:3000`（`GRAFANA_PORT`），本机账号 `admin` / `admin`
  —— **首次登录会让改密码，可以 Skip；真实环境必须设 `GRAFANA_PASSWORD`**。
  看板已自动装载在「采购系统」目录：**采购系统 · 运行概览**。
- 两个容器只在 `--profile monitoring` 下起（默认不占资源）；停掉用
  `docker compose --profile monitoring stop prometheus grafana`。
- **`/metrics` 不经 nginx**：它只反代 `/api/` 与 `/health/`，所以从 5173 访问
  `/metrics` 拿到的是前端首页（实测正文里没有指标）。要抓就直连 api 端口。
- 指标是**进程内**的：多副本部署时每个副本各有一份数，Prometheus 会按
  `instance` 分开抓（本机只有一份，暂不涉及 `multiprocess` 模式）。
- 慢查询阈值写死在 `app/infrastructure/metrics.py` 的 `SLOW_QUERY_SECONDS = 0.5`；
  改口径就改这一行，别加开关。
- 看板上的"慢查询"为 0 是常态；要验证整条链路，跑
  `pytest tests\test_metrics.py -m integration`（它会执行一次 `pg_sleep(0.6)`）。

## 二、验证（提交前必跑）

### 2.1 一条命令跑完（✅ 已执行验证，退出码 0）

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1
```

**14 步、不接受任何开关、退出码 0 = 全过**；失败会**停在那一步并打印原始输出**。

```
[1]  三条分层自查（应无任何输出）
[2]  后端全量 pytest -m ""（unit + integration）
[3]  后端静态检查 ruff + mypy
[4]  前端 tsc --noEmit
[5]  前端 vitest run
[6]  前端 npm run build（生产构建）
[7]  确保前后端在跑（不在就起，最多等 90 秒）
[8]  真实服务冒烟 m6_smoke.py（19 项，跑完自清理）
[9]  静默失败与接缝探针 regression_probes.py（22 项，跑完自清理）
[10] 浏览器自检 浏览器自检.mjs（25 项，无窗口 Edge）
[11] 知识库实测 m11-知识库实测.mjs（6 项，无窗口 Edge）
[12] 窄屏自检 窄屏自检.mjs（20 项，375×812）
[13] 知识库评测质量门禁（113 条 Golden QA = 旧 47 + 20 identifier + 46 复杂用例；MRR 门禁只看旧 47，另加 follow_up_top1 / long_doc_top1）
[14] 测试数据清理与残留回查
```

**跑之前先做两件事**（都踩过）：

| # | 事项 | 为什么 |
| --- | --- | --- |
| 1 | `backend\scripts\testdata_cleanup.py --scope all`（且**不要与测试并发跑**） | 并发跑会造成**假失败**（实测：清理把集成测试正在用的制度文档删了） |
| 2 | 起 Ollama：`.\scripts\ollama.ps1 -Serve` | 第 13 步依赖它；没起会**明确报 embedding 调用失败**，不会悄悄退回哈希 |
| 3 | 若 **8000 上是容器**（`docker ps` 里看得到 `procurement-api-1`），Ollama 要用 `-Serve -Container` | 容器默认连 `host.docker.internal:11434`，只听 `127.0.0.1` 时连不上 → 第 9 步**接缝⑧**拿到空回答变红（看起来像代码回归，其实只是监听地址） |

**不要同时跑两个用浏览器的脚本**：`浏览器自检` / `窄屏自检` 共用调试端口 **9222**、
`知识库实测` 用 **9333**。手动同时跑两个同端口脚本，后启动的会去驱动**前一个的浏览器**，
症状是"页面里看到的和我点的不一样"，且极难定位（实测踩到过一次）。

### 2.2 手工分步跑（✅ 每条都执行验证过）

```powershell
$env:PYTHONUTF8 = "1"
cd backend
.\.venv\Scripts\Activate.ps1
pytest -m unit                # 纯函数，不连数据库，毫秒级（不带参数的默认档）
pytest -m integration         # 需要 PostgreSQL 在跑
pytest -m ""                  # 全量：958 passed
ruff check app tests scripts  # scripts/ 里也有代码
mypy app --ignore-missing-imports

cd ..\frontend
npx tsc --noEmit
npx vitest run
npm run build
```

**不允许**：跳过后端测试只跑前端、或跳过集成档就宣布阶段完成。

### 2.3 三条分层自查（✅ 已执行验证，且带**自证探针**）

```powershell
$appDir = (Resolve-Path .\backend\app).Path

# ① domain 层不许 import 框架
Get-ChildItem "$appDir\domain" -Recurse -Filter *.py |
  Select-String -Pattern "import (fastapi|sqlalchemy|redis|httpx|minio)"

# ② 不许有**浮点金额列**（口径 = ORM 记录里的 Mapped[float，不是"出现 float 这个词"）
$allowedFloatColumns = @("support_rate", "top_score")
Get-ChildItem "$appDir\infrastructure\records" -Recurse -Filter *.py |
  Select-String -Pattern "^\s*(\w+):\s*Mapped\[float" |
  Where-Object { $n = ($_.Line -split ":")[0].Trim(); $n -notin $allowedFloatColumns }

# ③ 仓库层不许 commit
Get-ChildItem "$appDir\infrastructure\repositories" -Recurse -Filter *.py |
  Select-String -Pattern "\.commit\(\)"
```

三条**均应无任何输出**。

> ⚠️ **为什么必须用 `Get-ChildItem -Recurse`，不能用 `Select-String -Path app\**\*.py`**：
> PowerShell 的 `-Path` 只把 `**` 当**一层**通配、**不递归**。实测 `backend\app\**\*.py`
> 只扫到深度 1–2，`app\infrastructure\records\knowledge.py`（深度 3）**从来没被扫过** ——
> 而那里早就写了 `Mapped[float | None]`，自查却一直报"0 命中"：**自查一直是假通过**。
>
> ⚠️ **改自查逻辑时，"自证探针"必须一起保留**：`回归验收.ps1` 第 1 步每次都会造一个
> **必然违约的临时文件**，确认扫描器真的抓得到，抓不到就报错。
> 没有这一步，"0 命中"可能只是"什么都没扫到" —— 上面那条 bug 正是如此。

### 2.4 单独的验收脚本（✅ 已执行验证）

```powershell
cd D:\procurement-app
node scripts\浏览器自检.mjs          # 25 项；自起无窗口 Edge（9222），不碰你自己的 Edge
node scripts\m11-知识库实测.mjs      # 6 项；自起 Edge（9333）
node scripts\窄屏自检.mjs            # 20 项；自设视口 375×812（9222，**别与浏览器自检同时跑**）
node scripts\m6-页面实测.mjs         # 51 项 + 截图；⚠️ 需外部已开好 9222 端口的 Edge

cd backend
.\.venv\Scripts\python.exe scripts\m6_smoke.py            # 19 项，对着真实服务打 HTTP
.\.venv\Scripts\python.exe scripts\regression_probes.py   # 22 项，静默失败与接缝
.\.venv\Scripts\python.exe scripts\concurrent_stress.py   # 8 项并发断言 + QPS/P50/P95/P99/错误率（约 30 秒，跑完自清理）
.\.venv\Scripts\python.exe scripts\knowledge_eval.py --gate  # 只看 AI 质量门禁（旧 47 条 MRR + 全量拒答）
.\.venv\Scripts\python.exe scripts\knowledge_eval.py --top-k 20  # 候选池审计：量 Recall@20（阶段 7.1）
.\.venv\Scripts\python.exe scripts\knowledge_eval.py --compare scripts\eval\baseline-2026-11-03-pre-rerank.json
.\.venv\Scripts\python.exe scripts\shutdown_probe.py      # 优雅停机：独立起 8021，发 CTRL_BREAK 后回查半截事务
.\.venv\Scripts\python.exe scripts\mcp_probe.py           # MCP 只读工具：initialize / tools/list / tools/call（5 项）
```

> 评测是**批处理**：脚本登录后把最小提问间隔设为 0（113 条连发不再互相 429），
> **token 上限不变**；429 重试保留为兜底。见 `knowledge_eval.py` 的 `token_quota.configure`。
>
> `shutdown_probe.py` 会**自己起一个 8021 端口的服务**（不碰 8000），跑完自清理；
> Windows 上进程按优雅停机路径退出时**退出码是 3**（uvicorn 0.54.0 的现状），不是 0 —— 别当成失败。
>
> `concurrent_stress.py` **故意不进 14 步回归**（它会抢预算、造并发、占满连接池）；
> 数字口径与容量边界见 [docs/工程级完成-结项报告.md](docs/工程级完成-结项报告.md) 第三节 ——
> 它是**本机 dev 单进程**的参考值，不是生产容量。跑它时别同时跑回归或别的压测
> （同机抢负载会把 QPS 压到一半，实测过），否则数字不可对照。

### 2.5 清理测试数据（✅ 已执行验证）

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\testdata_cleanup.py --dry-run     # 先看会删什么
.\.venv\Scripts\python.exe scripts\testdata_cleanup.py               # 真删（默认只清页面实测那批）
.\.venv\Scripts\python.exe scripts\testdata_cleanup.py --scope all   # 连浏览器自检/探针那批一起清
```

判据是**写死的测试前缀**：申请标题以「M6 页面实测」开头，品类 `TCAT-PAGE-` / `SELFCHECK-` / `TCAT-`，
部门 `TDEP-`，账号 `t-`，知识库 `M11PAGE-` / `M11TEST-` / `EVAL-` / `PROBE%`。
**种子数据和你自己建的数据不在删除范围内。**

### 2.6 迁移（⚠️ 未执行：本次不改表结构，仅记录标准用法）

```powershell
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head     # 当前 head：b3e8f1a6c9d2
.\.venv\Scripts\python.exe -m alembic heads            # 应只有一个 head
```

> ⚠️ 用 `python -m alembic`，不要直接调 `alembic.exe`：本机实测它**静默退出码 1**
> （没有任何输出），看起来像"什么都没发生"。迁移文件、连接与权限都是好的。

> ⚠️ **新增枚举值必须同时改三处**，漏一处会被包装成"数据库暂不可用"（完全指错方向）：
> Python 枚举、状态机转移表、**数据库 CHECK 约束**。
> Alembic autogenerate **看不见 CHECK 约束的内容变化** —— 至今已手工补过四次
> （`AWARDED` / `ORDERED`+`RECEIVED` / `INVOICED` / `PAID`+`CLOSED`）。

### 2.7 备份与恢复演练（✅ 已执行验证，2026-10-15）

```powershell
cd D:\procurement-app
.\scripts\备份数据库.ps1        # pg_dump 全量 + gzip → D:\develop\procurement\backups
.\scripts\恢复演练.ps1          # 真恢复进临时库 + 逐表核对行数 + 自动 DROP
```

**实测数字**（2026-10-15）：备份 **31.5 KB**；演练恢复 **26 张表**、
**12 张关键表行数全部一致**、**RTO 下界 4.1 秒**。

**为什么必须跑第二个脚本**：备份没恢复过就等于没有备份。
`恢复演练.ps1` 才回答"这份备份能不能用、要多久、数据对不对"。

| 判据 | 值 |
| --- | --- |
| 备份落盘目录 | `D:\develop\procurement\backups`（**仓库外**，默认留 14 份） |
| 临时库命名 | `{源库}_restore_check_{UTC 时间戳}`，**跑完自动 DROP**（失败也清理） |
| 拒绝条件 | `-BackupFile` 不存在、容器没跑、临时库名与源库相同 |
| 源库只读 | 演练对源库**只做 SELECT**（数行数）；所有写操作都在临时库上 |

> ⚠️ **本机两条实测约束**（换环境时会影响实现方式）：
> 1. **宿主机没有 `pg_dump` / `psql`** —— 只能用容器里的（`pg_dump 16.15`）。
> 2. **二进制不能走 PowerShell 管道**：`docker exec ... cat 二进制 | Set-Content -AsByteStream`
>    实测得到 **0 字节**。所以两个脚本都是"**容器内落盘 → `docker cp` 取出**"。

**这份演练不覆盖**：备份与本机同盘（本机坏了一起没）；时间点恢复（PITR）走 2.8 的 `-Pitr`。

### 2.8 时间点恢复演练（PITR）（✅ 已执行验证，2026-10-20）

```powershell
cd D:\procurement-app
.\scripts\恢复演练.ps1 -Pitr
```

它做的是"**回到某个时刻**"，不是"重灌一份备份"：

1. `pg_basebackup` 取一份基础备份到容器内 `/tmp/pitr-base-<stamp>`；
2. 建 `pitr_probe` 表，写 `before` → 取 `clock_timestamp()` 当目标 → 睡 1 秒 → 写 `after`；
3. `pg_switch_wal()` 并轮询 `pg_stat_archiver.archived_count` 确认 WAL 已归档；
4. 在恢复副本的 `postgresql.auto.conf` 写 `restore_command` / `recovery_target_time` /
   `recovery_target_action=promote`，放 `recovery.signal`；
5. 用 **5433** 端口起一个临时实例（socket 在 `/tmp`），轮询到 `pg_is_in_recovery()=f`；
6. **断言只剩 `before` 那一行**（`after` 必须不存在）→ 停实例、删副本。

**实测数字**（2026-10-20）：`archive_mode=on`、基础备份 52 MB、`archived_count=5`、
`recovery_target_time=2026-10-20 21:24:46.826688+08`、`in_recovery=f`、
`labels=before`、`after_rows=0`、日志含 `archive recovery complete`。

前置条件（缺了这一步 `-Pitr` 会直接报"没有归档"）：
`D:\develop\procurement\docker-compose.yml` 里开了
`archive_mode=on` + `archive_command` + `archive_timeout=60s`，
归档目录是宿主机 `D:\develop\procurement\data\archive`（挂进容器 `/var/lib/postgresql/archive`）。
改了这行要 `docker compose up -d` 重建容器，再用

```powershell
docker exec procurement-db psql -U app -d procurement -tAc "show archive_mode; select archived_count from pg_stat_archiver;"
```

确认归档开始工作。

> ⚠️ **演练会在源库留下 `pitr_probe` 表**（两行标记）—— 这是脚本故意留的证据，
> 不影响业务表；要清掉就 `drop table pitr_probe;`。

> ⚠️ **归档与数据在同一块盘**：本机容器只能这样。生产必须放到另一块盘或对象存储，
> 否则磁盘坏了备份和 WAL 一起没 —— 见 [RISKS.md](RISKS.md) 第一节第 11 条。

### 2.9 限流/配额表的自动清理（✅ 已执行验证，2026-10-20）

`rate_limit_events` / `rate_limit_leases` 由**进程内的后台任务**每小时清一次
（7 天前的行），不需要手工跑脚本，也不依赖外部 cron：

```powershell
# 后端是前台进程（run-api.ps1 的那个窗口），日志直接打在窗口里 ——
# 在那个窗口搜 `rate limit sweep` 即可。有行被删时形如：
#   level=INFO logger=procurement.ratelimit rate limit sweep events=12 leases=3 retention_days=7
```

- 启动时**不会**立刻扫（先睡一小时再扫），避免与迁移抢锁；
- 有行被删时打 `rate limit sweep events=… leases=… retention_days=7`；
- 扫描失败只打 `rate limit sweep failed error=<类型>` 并继续跑 —— **保洁失败不该让服务起不来**；
- 停机顺序里它排在 `engine.dispose()` **之前**（先停任务、再关池）。

验证：`backend/tests/test_rate_limit_sweeper.py`（7 passed，含"跨桶删过期 / 保留期内不删 / 租约过期 / start-stop 幂等 / 失败只记 warning"）。

## 三、出问题时先看这四条（✅ 均已验证）

| 现象 | 真因 | 处理 |
| --- | --- | --- |
| 页面「请求失败：500 —— 后端可能没启动」 | **后端没跑**。Vite 代理在后端不可达时返回的是**空响应体的 500**，不是连接错误，看起来像后端 bug | 跑 `.\scripts\start.ps1`。**判断口诀：看响应体长度是不是 0** |
| 页面「请求失败：503」/「数据库暂不可用」 | 后端在跑，但连不上数据库 | 跑 `.\scripts\dev-up.ps1` 拉起容器 |
| 端口被占用 | 脚本会直接告诉你被哪个 PID 占了（8000 后端 / 5173 前端） | `Stop-Process -Id <PID>` |
| 登录报"用户名或密码不正确"/"次数过多" | 账号是 `seed.ps1` 建的（确认跑过）；连错 5 次锁 5 分钟 | 等窗口过去即可。**限流计数在库里**（`rate_limit_events`），重启后端**不会**解锁；急着解锁就按账号删那几行（`bucket='LOGIN_FAILURE'`） |

**另一个高频现象**：评测门禁报"embedding 调用失败" → Ollama 没起，跑 `.\scripts\ollama.ps1 -Serve`。

## 四、收工（✅ 已执行验证）

```powershell
# 关掉 start.ps1 开的那两个窗口（或窗口里按 Ctrl+C）
cd D:\develop\procurement
docker compose stop        # 停库但保留数据
```

**绝对不要用 `docker compose down -v`** —— 本项目用 bind mount，它其实删不掉 `data\postgres`，
但换个项目就是数据全没了。

## 五、脚本清单

| 脚本 | 作用 |
| --- | --- |
| `scripts\dev-up.ps1` | Docker 引擎 + 数据库（可加 `-WithApi -WithFrontend`） |
| `scripts\start.ps1` | 前后端（`-ApiOnly` / `-WebOnly`） |
| `scripts\run-api.ps1` / `run-web.ps1` | 只起后端 / 只起前端 |
| `scripts\seed.ps1` | 基础主数据（幂等） |
| `scripts\seed-demo.ps1` | 12 条 `DEMO-` 全状态演示数据（`-Reset` / `-Purge`） |
| `scripts\ollama.ps1` | 本地模型启停与拉取（`-Serve` / `-Pull` / `-Status`） |
| `scripts\回归验收.ps1` | **★ 一条命令 14 步回归，无开关，退出码 0 = 全过** |
| `scripts\备份数据库.ps1` | `pg_dump` 全量 + gzip + 三重校验（落仓库外，默认留 14 份） |
| `scripts\恢复演练.ps1` | 真恢复进临时库 + 逐表核对行数 + 自动 DROP（**备份没恢复过等于没有备份**）；`-Pitr` = 按时间点恢复演练（见 2.8） |
| `scripts\浏览器自检.mjs` | 25 项浏览器验收（自起 Edge） |
| `scripts\m6-页面实测.mjs` | 51 项 + 截图（需外部 9222 Edge） |
| `scripts\m11-知识库实测.mjs` | 6 项知识库全链路 |
| `scripts\窄屏自检.mjs` | 20 项，375×812 |
| `backend\scripts\m6_smoke.py` | 19 项真实服务 HTTP 冒烟 |
| `backend\scripts\regression_probes.py` | 22 项静默失败与接缝探针 |
| `backend\scripts\shutdown_probe.py` | 优雅停机验证：独立 8021 起服务，`CTRL_BREAK` 后回查"非 DRAFT 必有审批链、有链必有任务" |
| `backend\scripts\concurrent_stress.py` | 并发压测：抢预算 / 同键重放 / 并发撤回 / 读风暴 + QPS·P50·P95·P99·错误率（8 项断言，自清理） |
| `backend\scripts\knowledge_eval.py` | 113 条 Golden QA 评测（`--gate` = 只跑门禁；`--category` 可分桶；`--top-k 20` = 候选池审计） |
| `backend\scripts\mcp_probe.py` | MCP 只读工具探针：`initialize` / `tools/list` / `tools/call`；断言写工具不在列表里、未登记工具被拒 |
| `backend\scripts\testdata_cleanup.py` | 清测试前缀数据（`--dry-run` 可选） |

## 六、这份手册的维护规则

- **方法变化时更新**；**未执行的命令必须标注**（不要让人以为它验证过）
- 启动流程**只在这里写一份** —— [README.md](README.md) 给摘要与指针，
  脚本注释只解释脚本自身
- 新增脚本时在第五节加一行；从第 2.1 节的回归里加/减步骤时，同步更新那份编号清单
