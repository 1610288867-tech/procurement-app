# NOW · 当前目标、进展、阻塞、下一步

> **用途**：接续任务时**先读这一份**（它很短）。
> 历史过程不写在这里 —— 阶段验收去 [PROGRESS.md](PROGRESS.md)，决策去 [DECISIONS.md](DECISIONS.md)。
>
> 最后更新：2026-10-31

## 一、当前目标

**目标：做到"工程级完成"（定义③）。路线已拆成 M13–M18 六个可验收阶段，
权威清单在 [PROGRESS.md](PROGRESS.md) 的「工程级完成 · 阶段计划」一节。**

| | 内容 |
| --- | --- |
| 已完成 | M0–M11 + M11+ / M12+ / M12++ / 换 7B / 容灾第一步 / **A′ 第一段**（条款对齐，矩阵已能跑出缺口） / **M13 数据一致性** / **M14 审计与内控**（被拒留痕 + 可见性收一处） / **M15 A′ 闭环**（覆盖矩阵接口与页面、运行时 `clause_key`、偏差报告、条款确认接口） / **M16 功能补齐**（建号端点、退款冲正，含履约页退款入口） / **M17 容灾加固**（优雅停机、连接池上限、重试+熔断、WAL/PITR、共享限流） / **M18 压测与总验收**（并发压测 + 结项报告） / **P0 兜底补强**（共享熔断状态、结构化 `CIRCUIT_OPEN`、单一总预算） / **阶段 1 交付底座**（镜像 + compose 全栈 + GitHub Actions CI） / **阶段 2 可观测**（`/metrics` + 慢查询日志 + Prometheus/Grafana 看板） / **阶段 3 RAG 深度**（评测集 8 篇 47 条、`pg_trgm` 词面通道 + RRF 融合） / **阶段 4 Agent 可讲性**（轨迹接口与回放页、步骤耗时与 token、答前核对条文、MCP 只读工具） / **阶段 5 前端工程深度**（可访问性基线、密集表格、CSV 导出、E2E 21 项、LCP/CLS 基线） / **业务亮点 A · 供应商绩效**（绩效接口 + 页面 + 资质到期提醒，不占阶段编号） |
| **当前在做** | **阶段 1–5 全部 ✅（阶段 5 于 2026-10-30 完成）**。阶段 5 做的是"**像不像成品**"：可访问性基线（跳到主要内容、`role="alert"/"status"`、20 处表格补 `<caption>` 与 `th scope`、输入框恢复 `focus-visible` 焦点环）、高密度列表（表头贴顶 / 行高压缩 / 数字右对齐）、数据可带走（「共 N 条」+ CSV 导出）、E2E 冒烟（既有 `浏览器自检.mjs` 扩到 **21 项**，含 LCP/CLS 性能基线断言 C7）。业务亮点 **A（供应商绩效 + 到期提醒）已于 2026-10-31 落地**（详见 [PROGRESS.md](PROGRESS.md)「业务亮点 A」一节）；**B（发票 OCR）未开工**，阶段 6 的编号仍归前端体验改造（见第七节）。下一步由你定：B / 阶段 7 线上实例 / 其他 |
| 之后依次 | 阶段 6 业务亮点（A 供应商绩效 + 合同提醒 / B 发票 OCR，需先定）→ 阶段 7 线上实例（需服务器与域名）。另可随时插：P1 兜底（熔断开合事件、断点续跑重入器）、rerank（需先有"编号类问题占多数"的评测集） |
| 明确不做 | M12 桌面壳与移动端、多 Agent、**MCP 写操作**（只读工具已于阶段 4 落地）、部分收货、拆单、PDF 制度、视觉回归（理由见 [DECISIONS.md](DECISIONS.md) 第七节） |

**每个阶段的完成判据只有一条**：`.\scripts\回归验收.ps1` 退出码 0 + 该阶段验收项逐条打勾。

## 二、进展（实测，截至 2026-10-31）

| 维度 | 数值 | 证据 |
| --- | --- | --- |
| 后端源码 | **118** 个 `.py` | `Get-ChildItem backend\app -Recurse -Filter *.py` |
| 数据表 | **32** 张（ORM 模型，含 `agent_runs` / `denied_attempts` / `payment_refunds` / `rate_limit_events` / `rate_limit_leases` / `circuit_breaker_state`） | `records/*.py` 里的 `__tablename__` |
| 迁移 | **27** 个，head = `d8a4e71c2f36` | `python -m alembic heads` |
| HTTP 接口 | **68** 条路径 / **79** 个操作 | `app.openapi()["paths"]` |
| 前端源码 | **49** 个 `.ts/.tsx`（2026-10-31 实测；含业务亮点 A 的 `admin/SupplierPerformance.tsx`） | `Get-ChildItem frontend\src -Recurse` |
| 测试 | `pytest -m ""` **912 passed** | 实跑 |
| 一条命令回归 | `.\scripts\回归验收.ps1` **14 步，退出码 0** | 实跑（2026-10-31） |
| 模型与 Agent 路径 | **已接通并可用**（7B，2026-10-19 复验） | 见下面第四节「已核实的四件事」 |

**回归 14 步清单与各步数字**：唯一权威在 [RUNBOOK.md](RUNBOOK.md) 第 2.1 节；
最近一次全绿为 **2026-10-31、退出码 0**（`912 passed` / 浏览器自检 **22/22** / 门禁 47 条）。

**单独跑（不在 14 步入口里的两个）**：`node scripts\m6-页面实测.mjs` —— **51/51**（需外部已开好的 Edge，9222 端口，与"自起自收"的生命周期不同）；`backend\scripts\concurrent_stress.py` —— **8/8 并发断言**（QPS/P50/P95/P99/错误率，数字与口径见[结项报告](docs/工程级完成-结项报告.md)第三节）。

## 三、阻塞

**当前没有阻塞项。**

两条需要注意的环境前提（不算阻塞，但会让相关步骤红）：

| 前提 | 影响 | 怎么处理 |
| --- | --- | --- |
| 本机 Ollama 没起 | 评测门禁**明确报错**（不会静默退回哈希） | `.\scripts\ollama.ps1 -Serve` |
| **8000 上是容器（`procurement-api-1`），而 Ollama 只听 `127.0.0.1`** | Agent 路径连不上模型 → 接缝⑧（"回答里要带单号"）拿到**空回答**变红，其它步骤全绿，很像代码回归（2026-10-26 实测踩到） | `.\scripts\ollama.ps1 -Serve -Container`（监听 `0.0.0.0:11434`）；验证：`docker compose exec api python -c "import urllib.request;print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags').status)"` 要出 `200` |
| **`backend/.env` 是本机文件、不进仓库**（`.gitignore` 挡着） | 新克隆或换机器时它**不存在** → 对话模型没配 → Agent 路径关闭，问业务数据问题只回"制度中没有找到相关规定"（**不报配置错误**，看起来像功能没做） | 按 [RUNBOOK.md](RUNBOOK.md) 第 1.5 节建 `backend/.env`（三项 `KNOWLEDGE_LLM_*` 齐了才开 Agent）；模板见仓库根 [.env.example](.env.example)（`config.py` 实测共 **18 项**，模板须与之逐项同步） |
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
> **仍未覆盖**：备份与本机同盘（本机坏了一起没）。WAL 归档与 PITR **已在 M17.4 补齐**（见 RUNBOOK 2.8）。

### 优先级

| # | 事项 | 性质 | 说明 |
| --- | --- | --- | --- |
| 1 | **阶段 6 · 前端体验改造收尾**（进行中） | 当前主线 | 详见第七节：起服务补跑两个浏览器自检、`RequestNew` 两栏、`Knowledge` FAILED 重试入口 |
| 2 | 阶段 6 业务亮点 → 阶段 7 线上实例 | 后续段 | 业务亮点走 A 还是 B 等你定；验收项只在 [PROGRESS.md](PROGRESS.md)，这里不复制 |
| 3 | A′ 的已完成部分 | 差异化主线 | 先例调研 + `domain/clause.py` + `clauses` 表 + 抽取规则层 + 种子制度 + 4 条条款生效；缺口矩阵已跑出真实缺口（见下面「四之二」）。闭环动作（接口/页面/运行时/偏差/确认）**已在 M15 完成** |
| 4 | rerank（重排） | **补到业界基线** | 混合检索（pg_trgm + RRF）**阶段 3 已做**；rerank 未做——需先有"编号类问题占多数"的评测集（口径见 [DECISIONS.md](DECISIONS.md) 六·六） |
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
| 精简两份大文档（当时 `PROGRESS` **1415 → 228**、`Development progress` **1598 → 318**；此后随新阶段增长，当前行数见 `wc -l`） | ✅ 完成（原文已归档到 `docs/history/`） |
| 新增 `scripts\检查文档链接.mjs`（相对链接巡检；`history/` 默认跳过） | ✅ 完成 |
| **2026-10-31 全量文档审计与修正**：AGENTS 章节重编号（补回缺失的"第二章"并同步全部跨文件引用）、回归各步数字与阶段表收敛到唯一权威、配置项统一为 **18**（`config.py` 实测）、浏览器脚本端口改回代码真值 **9222/9333**、alembic head、MCP/确认按钮/限流存储/授权留痕四处状态修正、`遗留矛盾与盲点` 重写为「未决问题」并把 C1–C28 快照归档、`AI模块-可做清单` 与 `浏览器测试-启动说明` 归档、API 清单补齐到 78 个操作 | ✅ 完成 |

**规范化当时的数字（2026-10-14 快照，已不再逐次维护）**：根目录 10 个规范文档 + `docs/` 六个主题子目录；
**当前链接与测试数字以实跑为准**（2026-10-31：`node scripts/检查文档链接.mjs` 0 断链；全量 `pytest -m ""` **889 passed**）。

## 七、阶段 6 · 前端体验改造（2026-10-31，进行到一半）

按"主流网页的页面构成"重排各页，同时补掉上一轮审计里的 P1/P2。**只动了前端**。

| 已完成 | 内容 |
| --- | --- |
| 共享底座 | `lib/datetime.ts`（UTC `Z` → 本地，统一 `formatDateTime/formatDate/formatSmartTime`）、`components/Feedback.tsx`（Toast + 站内确认框取代 `window.*`）、`components/Pagination.tsx`、`components/ErrorBoundary.tsx`、`pages/NotFound.tsx` + `path="*"` |
| 页面重排 | `Home`（工作台式：待办注意力条 + 最近申请 + 快捷入口 + 概况）、`RequestList`（搜索/筛选进 URL、分页、导出当前页）、`RequestDetail`（右栏概要卡 + 目录，`form_data` 渲染成字段而不是 JSON）、`RequestNew`（数量整数校验、两段式失败交代）、`TaskList`/`TaskDetail`（分页 + 通过/驳回确认 + 人话错误）、`Fulfillment`（付款/退款/作废/归档改为内联表单 + 确认 + toast）、`Chat`（停止、滚动跟随、Enter 发送、字数、切会话清理、`aria-live`）、管理页（`Categories` 空策略可编辑、`Budgets` 区分"接口失败"与"没配"、`Suppliers` 资质到期徽标 + 停用确认）、`BudgetBoard`（使用率配色改成越用越紧张） |
| 一致性与安全 | 全站时间统一（不再 `slice(0,16)` 截 UTC）；`Field` 支持 `aria-invalid/aria-describedby`；`faint` 对比度 2.66:1 → 4.8:1；`csv.ts` 防 Excel 公式注入；登出 `client.clear()` |

**验证（实测）**：`npx tsc --noEmit` exit 0；`npx vitest run` **32 passed**；`npm run build` exit 0（js gzip 120.17 kB）。**未验证**：`scripts\浏览器自检.mjs`（21 项）与 `scripts\窄屏自检.mjs` —— 本机 8000/5173/5432 均未启动，Docker 也没起。

**第二批（2026-10-31 晚）**：`RequestNew` 改两栏（左：基本信息 / 品类表单 / 明细；右：粘性「概要」含品类、行数、紧急程度、合计与保存/取消按钮，无部门提示移到表单上方）；`index.css` 新增令牌 `--text-xs: 0.8125rem`（13px + 1.25rem 行高），一处覆盖全站 159 处 `text-xs`。改后 `tsc` exit 0、`vitest` 32 passed、`build` exit 0（css gzip 6.40 kB），并在产物 CSS 里核对到 `--text-xs:.8125rem`。

**下一步**：起服务后补跑两个自检脚本；`Knowledge` 的 FAILED 文档没有重试入口（需后端接口）；`Budgets` 只能新增不能改（需后端 PATCH）。

## 八、维护规则

- **状态实质变化时更新**（不是每次提交都改）——它是"当前快照"，不是日志
- 旧的快照**直接改写**，不追加；有价值的过程挪进 `docs/history/`
- 数字必须**实测**（跑一次或读一次），不写"应该差不多"
- **换窗口 / 换会话 / 收工前，把状态更新到这里**（目标 / 进展 / 阻塞 / 下一步各一行）——
  新会话读不到这次对话，只读得到 `NOW.md`。读的顺序见
  [AGENTS.md](AGENTS.md) 第 2.5 节
