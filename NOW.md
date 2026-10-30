# NOW · 当前目标、进展、阻塞、下一步

> **用途**：接续任务时**先读这一份**（它很短）。
> 历史过程不写在这里 —— 阶段验收去 [PROGRESS.md](PROGRESS.md)，决策去 [DECISIONS.md](DECISIONS.md)。
>
> 最后更新：2026-10-30

## 一、当前目标

**目标：做到"工程级完成"（定义③）。路线已拆成 M13–M18 六个可验收阶段，
权威清单在 [PROGRESS.md](PROGRESS.md) 的「工程级完成 · 阶段计划」一节。**

| | 内容 |
| --- | --- |
| 已完成 | M0–M11 + M11+ / M12+ / M12++ / 换 7B / 容灾第一步 / **A′ 第一段**（条款对齐，矩阵已能跑出缺口） / **M13 数据一致性** / **M14 审计与内控**（被拒留痕 + 可见性收一处） / **M15 A′ 闭环**（覆盖矩阵接口与页面、运行时 `clause_key`、偏差报告、条款确认接口） / **M16 功能补齐**（建号端点、退款冲正，含履约页退款入口） / **M17 容灾加固**（优雅停机、连接池上限、重试+熔断、WAL/PITR、共享限流） / **M18 压测与总验收**（并发压测 + 结项报告） / **P0 兜底补强**（共享熔断状态、结构化 `CIRCUIT_OPEN`、单一总预算） / **阶段 1 交付底座**（镜像 + compose 全栈 + GitHub Actions CI） / **阶段 2 可观测**（`/metrics` + 慢查询日志 + Prometheus/Grafana 看板） / **阶段 3 RAG 深度**（评测集 8 篇 47 条、`pg_trgm` 词面通道 + RRF 融合） / **阶段 4 Agent 可讲性**（轨迹接口与回放页、步骤耗时与 token、答前核对条文、MCP 只读工具） |
| **当前在做** | **阶段 1–4 全部 ✅（阶段 4 于 2026-10-30 完成）**。阶段 4 做的是"**能说清为什么这么答**"：`GET /api/v1/admin/agent-runs`（只读；ADMIN 看全部、其他角色只看自己的、越界 **404**）+ 回放页（步骤时间线 / 耗时 / token）；`trace` 每步补 `duration_ms` / `total_tokens`（拿不到就 `None`，不估算）；**答前核对条文**（`domain/policy_support.py` 的量化属性清单）把 `near_miss` 拒答 **0/5 → 5/5**，`offtopic` 3/4 与回答成功率 0.974 未退化；MCP 只读工具（官方 SDK，`scripts/mcp_probe.py` 5/5，写工具不暴露）。下一步按 [PROGRESS.md](PROGRESS.md) 选：阶段 5 前端工程深度 / 阶段 6 业务亮点 / 阶段 7 线上实例 |
| 之后依次 | 阶段 5 前端工程深度 → 阶段 6 业务亮点 → 阶段 7 线上实例（无强制顺序，5/6 互不依赖）。另可随时插：P1 兜底（熔断开合事件、断点续跑重入器）、rerank（需先有"编号类问题占多数"的评测集） |
| 明确不做 | M12 桌面壳与移动端、多 Agent、MCP、部分收货、拆单、PDF 制度、视觉回归（理由见 [DECISIONS.md](DECISIONS.md) 第七节） |

**每个阶段的完成判据只有一条**：`.\scripts\回归验收.ps1` 退出码 0 + 该阶段验收项逐条打勾。

## 二、进展（实测，截至 2026-10-21）

| 维度 | 数值 | 证据 |
| --- | --- | --- |
| 后端源码 | **115** 个 `.py` | `Get-ChildItem backend\app -Recurse -Filter *.py` |
| 数据表 | **32** 张（ORM 模型，含 `agent_runs` / `denied_attempts` / `payment_refunds` / `rate_limit_events` / `rate_limit_leases` / `circuit_breaker_state`） | `records/*.py` 里的 `__tablename__` |
| 迁移 | **27** 个，head = `d8a4e71c2f36` | `python -m alembic heads` |
| HTTP 接口 | **67** 条路径 / **78** 个操作 | `app.openapi()["paths"]` |
| 前端源码 | **40** 个 `.ts/.tsx` | `Get-ChildItem frontend\src -Recurse` |
| 测试 | `pytest -m ""` **889 passed** | 实跑 |
| 一条命令回归 | `.\scripts\回归验收.ps1` **14 步，退出码 0** | 实跑（2026-10-30） |
| 模型与 Agent 路径 | **已接通并可用**（7B，2026-10-19 复验） | 见下面第四节「已核实的两件事」 |

**回归 14 步各自的数字**（最近一次全绿）：

```
一键回归 14 步      exit 0（2026-10-30）
三条分层自查        命中 0 处（自证探针通过）
pytest -m ""        889 passed
ruff + mypy         0 问题 / 115 files
前端 tsc            0 错误
前端 vitest         28 passed
前端 build          built
确保前后端在跑       （不在就起，最多等 90 秒）
m6_smoke.py         19/19
regression_probes   22/22
浏览器自检.mjs      19/19
m11-知识库实测.mjs   6/6
窄屏自检.mjs        20/20（375×812）
知识库评测门禁      通过（47 条 Golden QA，真 embedding）
testdata_cleanup    ✅ 干净
```

**单独跑（不在 14 步入口里的两个）**：`node scripts\m6-页面实测.mjs` —— **51/51**（需外部已开好的 Edge，9222 端口，与"自起自收"的生命周期不同）；`backend\scripts\concurrent_stress.py` —— **8/8 并发断言**（QPS/P50/P95/P99/错误率，数字与口径见[结项报告](docs/工程级完成-结项报告.md)第三节）。

## 三、阻塞

**当前没有阻塞项。**

两条需要注意的环境前提（不算阻塞，但会让相关步骤红）：

| 前提 | 影响 | 怎么处理 |
| --- | --- | --- |
| 本机 Ollama 没起 | 评测门禁**明确报错**（不会静默退回哈希） | `.\scripts\ollama.ps1 -Serve` |
| **8000 上是容器（`procurement-api-1`），而 Ollama 只听 `127.0.0.1`** | Agent 路径连不上模型 → 接缝⑧（"回答里要带单号"）拿到**空回答**变红，其它步骤全绿，很像代码回归（2026-10-26 实测踩到） | `.\scripts\ollama.ps1 -Serve -Container`（监听 `0.0.0.0:11434`）；验证：`docker compose exec api python -c "import urllib.request;print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags').status)"` 要出 `200` |
| **`backend/.env` 是本机文件、不进仓库**（`.gitignore` 挡着） | 新克隆或换机器时它**不存在** → 对话模型没配 → Agent 路径关闭，问业务数据问题只回"制度中没有找到相关规定"（**不报配置错误**，看起来像功能没做） | 按 [RUNBOOK.md](RUNBOOK.md) 第 1.5 节建 `backend/.env`（三项 `KNOWLEDGE_LLM_*` 齐了才开 Agent）；模板见仓库根 [.env.example](.env.example)，它 **14 个键与 `config.py` 逐项对齐** |
| 数据库容器没起 | `pytest -m integration` 与冒烟全红（`ConnectionRefusedError`） | `.\scripts\dev-up.ps1` |

> ⚠️ **`.env` 一配上对话模型，Agent 路径就开了 —— 有几条验收的前提会跟着变**
> （原来写着"本机没配 LLM 密钥 → 走本地兜底"）。已处理的见 [RISKS.md](RISKS.md) 第五节；
> **新写测试时注意**：不要断言"本机配置"，要**读后端真实状态**再决定断言什么。

## 四、下一步（按优先级）

### 已核实的四件事（2026-10-17，避免重复判断）

| 事实 | 证据 |
| --- | --- |
| **对话模型：7B 已启用且可用** | `backend/.env` 指向 `qwen2.5-7b-instruct`（GGUF 分片合并后用 Modelfile 导入，4466 MB 在 Ollama 模型库）。重启后复验：问"我提过哪些采购申请？"**7.3 秒**答出 3 张单（单号 / 状态 / 金额齐全）；问"紧急采购事后说明要几个工作日内提交？"**2.1 秒**带引用答出 |
| **知识库：10 份种子制度 / 10 片** | `knowledge_docs` / `knowledge_chunks` 各 10 行，`EVAL-` 残留 0；[scripts/seed_knowledge.py](backend/scripts/seed_knowledge.py) 幂等重灌（`seed.py` 仍不灌知识库，这是独立脚本） |
| **3B 已删除** | `ollama list` 只剩 `qwen2.5-7b-instruct` 与 `quentinz/bge-small-zh-v1.5`（腾出 **2.0 GB**）；`.env` 早已不指向它，要回退用 [scripts/导入GGUF.ps1](scripts/导入GGUF.ps1) 重灌 |
| **评测门禁已隔离语料池** | `KNOWLEDGE_SOURCE_PREFIX`（默认空）：门禁跑在 `EVAL-` 前缀的池子里。此前"语料一增长门禁就红"（MRR 0.932 → 0.848、丢 1 条 Recall@5，**代码一个字没改**）不再发生 |

### 已完成的容灾第一步（2026-10-15）

| 工具 | 做什么 | 实测证据 |
| --- | --- | --- |
| [scripts/备份数据库.ps1](scripts/备份数据库.ps1) | `pg_dump` 全量 + gzip，落 `D:\develop\procurement\backups`（**仓库外**），默认留 14 份；校验 gzip 完整性、gzip 魔数、`pg_dump` 标志行 | 31.5 KB / 一次通过 |
| [scripts/恢复演练.ps1](scripts/恢复演练.ps1) | 把备份**真恢复进一个临时库**，核对表数与关键表行数，跑完自动 DROP（失败也清理） | **26 张表全部恢复 / 12 张关键表行数一致 / RTO 下界 4.1 秒** |

> 这两条补掉了 [RISKS.md](RISKS.md) 第一节第 11、12 条里的**备份与演练**部分。
> **仍未覆盖**：备份与本机同盘（本机坏了一起没）、没有 WAL 归档所以做不到"恢复到任意时刻"。

### 优先级

| # | 事项 | 性质 | 说明 |
| --- | --- | --- | --- |
| 1 | **M17 · 容灾加固**（下一段） | 收尾三段 | 优雅停机、备份链路等。**验收项只在 [PROGRESS.md](PROGRESS.md)** |
| 2 | M18 | 收尾三段 | 压测与总验收。**清单与验收项只在 [PROGRESS.md](PROGRESS.md) 里**，这里不复制 |
| 3 | A′ 的已完成部分 | 差异化主线 | 先例调研 + `domain/clause.py` + `clauses` 表 + 抽取规则层 + 种子制度 + 4 条条款生效；缺口矩阵已跑出真实缺口（见下面「四之二」）。闭环动作（接口/页面/运行时/偏差/确认）**已在 M15 完成** |
| 4 | 混合检索 + 重排 | **补到业界基线** | `Precision@5 = 0.500`；⚠️ 是**补基线**，不是创新（PG 内 RRF 已有现成做法）。**未排进 M13–M18**（不影响"工程级完成"的定义） |
| 5 | 演示账号的聊天残留 | 工具卫生 | `requester`（种子演示账号）名下有会话/运行记录，清理脚本只认 `t-*` 与 `admin` → 要不要把 `requester` 也纳入"演示账号"口径，仍需你定 |

**不建议现在做**（已判定不值得）：M12 桌面壳与移动端、**多 Agent 协作**（自研单 agent + 显式状态机更好，见 [DECISIONS.md](DECISIONS.md) 第七节）、MCP。

## 四之二、A′ 矩阵第一次跑出来的**真实缺口**（2026-10-17）

这是"制度 ↔ 审批策略"第一次真的被机器比对。生效条款 4 条（`SEED-2AC2-1..4`，全部来自
《采购审批权限与金额分级规定》），对 3 个品类各算一遍审批链：

| 品类 | 实际策略（分） | 结果 |
| --- | --- | --- |
| `CAT-OFFICE` 办公用品 | `DEPT_MANAGER@0, DEPT_HEAD@100000, PROCUREMENT@1000000, FINANCE@1000000, GM@10000000` | **4/4 通过** |
| `CAT-IT` 电脑设备 | ~~`DEPT_MANAGER@0, DEPT_HEAD@500000`~~ → 现为 `DEPT_MANAGER@0, DEPT_HEAD@100000, PROCUREMENT@1000000, FINANCE@1000000, GM@10000000`（**13.1 已从三档补到四档，v1→v2**） | **4/4 通过**（原记录：3 条缺口 —— 缺 PROCUREMENT、FINANCE、GM，且部门负责人门槛是 5000 元而非制度写的 1000 元） |
| `0111` 笔记本 | ~~`FINANCE@0, DEPT_HEAD@100000`（没有部门主管）~~ | ✅ **按残留删除**（13.2，删前整行导出到 `backend/.tmp/deleted-category-0111.json`；原记录：3 条缺口） |

> **三件事以前没有任何一处会发现**，现在一条命令就能列出来。
> `CAT-IT` 那三条尤其要紧：它意味着"电脑设备类超过 1 万元的采购"在那套策略下
> **永远不会经过采购、财务、总经理**。这是内控缺口，不是显示问题。
> **两条都已处置**（13.1 补策略 / 13.2 删残留），本节保留为第一次比对的原样记录 ——
> 处置之后的口径以 [PROGRESS.md](PROGRESS.md) 的 M13 一组为准。

> **记忆链路：短期已通，长期未做。**
> `_recent_history`（最近 3 轮，6 条消息）已接进 `run_agent` 的 `history`，
> 所以"那第 2 张单子呢"这种追问能接上；工具调用与结果**不在**那里（它们在 `agent_runs.trace`），
> 所以重建不出完整工具上下文。**跨会话的长期记忆完全没有** —— 这是你问过的"memory"里
> 唯一还是空的那一格。

## 五、证据入口（复核用）

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1                              # 14 步，退出码 0 = 全过
.\scripts\备份数据库.ps1                            # 备份 + 三重校验（落仓库外的备份目录）
.\scripts\恢复演练.ps1                              # 真恢复进临时库 + 逐表核对行数 + 自动清理
cd backend
.\.venv\Scripts\python.exe scripts\knowledge_eval.py --gate    # 只看 AI 质量门禁
.\.venv\Scripts\python.exe scripts\regression_probes.py        # 只看静默失败探针（22 项）
```

详细过程与逐条验收证据在 [PROGRESS.md](PROGRESS.md)；"学到了什么、为什么这么选"在
[Development progress.md](Development progress.md) 与 [DECISIONS.md](DECISIONS.md)。

## 六、本次规范化的进行状态

| 动作 | 状态 |
| --- | --- |
| 建 6 个新文档骨架（本文件、`PROJECT_INDEX`、`MAP`、`RUNBOOK`、`DECISIONS`、`RISKS`）+ `history/` | ✅ 完成 |
| `AGENTS.md` 补"文档结构与读写规则"、移走环境知识（341 → 416 行） | ✅ 完成 |
| `README.md` 瘦身（667 → 222 行；业务规则/权限矩阵/API 移入 `docs/`） | ✅ 完成 |
| 移动求职与 AI 文档到 `docs/{interview,ai,reference}/` | ✅ 完成 |
| `resume/` 清理 24 个渲染检查残留目录（**9.7 MB → 0.5 MB**） | ✅ 完成 |
| 精简两份大文档（`PROGRESS` **1415 → 228**、`Development progress` **1598 → 318**） | ✅ 完成（原文已归档到 `docs/history/`） |
| 新增 `scripts\检查文档链接.mjs`（相对链接巡检；`history/` 默认跳过） | ✅ 完成 |

**完成后的数字**：根目录 10 个规范文档 + `docs/` 六个主题子目录；
Markdown 共 34 个（含归档）；**175 个内部链接 0 断链**；回归 14 步退出码 0、`pytest` **712 passed**。

## 七、维护规则

- **状态实质变化时更新**（不是每次提交都改）——它是"当前快照"，不是日志
- 旧的快照**直接改写**，不追加；有价值的过程挪进 `docs/history/`
- 数字必须**实测**（跑一次或读一次），不写"应该差不多"
- **换窗口 / 换会话 / 收工前，把状态更新到这里**（目标 / 进展 / 阻塞 / 下一步各一行）——
  新会话读不到这次对话，只读得到 `NOW.md`。读的顺序见
  [AGENTS.md](AGENTS.md) 第 3.5 节
