# PROGRESS · 阶段验收清单与进度

> **用途**：核对每个阶段的验收工作，记录工作进度。
> **本文件记「验收过了没有」**；「学到了什么、为什么这么做」在 [Development progress.md](Development%20progress.md)。
>
> ⚠️ **M0–M11 的逐条验收明细已归档**（本文件原 1415 行）：
> 完整证据（逐条测试名、报错原文、当时的数字）在
> [docs/history/PROGRESS-M0-M11-全文-2026-10-14.md](docs/history/PROGRESS-M0-M11-全文-2026-10-14.md)。
> 当前状态速查在 [NOW.md](NOW.md)；真债与风险在 [RISKS.md](RISKS.md)。
>
> 最后更新：2026-11-13（**H-004 引用结构化指代校验完成**；阶段 10 等服务器/域名）

## 进度总览

| 阶段 | 主题 | 状态 | 完成日期 |
| --- | --- | --- | --- |
| M0 | 准备与设计定稿 | ✅ 完成 | 2026-10-01 |
| M1 | 骨架贯通 | ✅ 完成 | 2026-10-02 |
| M2 | 主数据 | ✅ 完成 | 2026-10-02 |
| M3 | 账号与权限 | ✅ 完成 | 2026-10-02 |
| M4 | 前端设计系统 | ✅ 完成 | 2026-10-02 |
| M5 | 采购申请 | ✅ 完成 | 2026-10-02 |
| M6 | 审批引擎 ★ | ✅ 完成 | 2026-10-03 |
| M7 | 预算并发预留 ★ | ✅ 完成 | 2026-10-04 |
| M8 | 回归验收 | ✅ 完成 | 2026-10-04 |
| M9 | 附件与时间线 | ✅ 完成 | 2026-10-04 |
| M10 | 履约链（8.1–8.4 后端 + 履约工作台前端） | ✅ 完成 | 2026-10-06 |
| M11 | AI 制度助手 | ✅ 完成 | 2026-10-06 |
| **M11+** | AI 模块增强（真 embedding / 评测门禁 / 引用支撑性 / 可观测 / 限流） | ✅ 完成 | 2026-10-14 |
| **M12+** | Function Calling 与最小 ReAct（工具层 + 权限继承 + 两段式写工具） | ✅ 完成 | 2026-10-14 |
| **M12++** | Agent 运行落库与断点续跑（+ 短期记忆）+ **回答复杂度断言** | ✅ 完成 | 2026-10-15 |
| **换模型** | 对话模型 3B → **7B**（GGUF 分片合并 + 本地导入） | ✅ 完成 | 2026-10-15 |
| **容灾第一步** | 备份（`pg_dump` + 三重校验）与恢复演练（真恢复 + 逐表核对，RTO 下界 4.1 秒） | ✅ 完成 | 2026-10-15 |
| **A′ 第一段** | 条款对齐：`clauses` 表 + 纯函数判定 + 抽取规则层 + 种子制度 + 4 条条款生效（矩阵已能跑出缺口） | ✅ 完成 | 2026-10-17 |
| **M13** | 收口：结构债 + 数据一致性（组合根、品类策略与制度对齐、清理脚本认新表） | ✅ 完成 | 2026-10-18 |
| **M14** | 审计与内控补强（被拒留痕、可见性收一处） | ✅ 完成 | 2026-10-18 |
| **M15** | A′ 闭环（覆盖矩阵接口 + 管理页面、运行时 `clause_key`、偏差报告、条款确认接口） | ✅ 完成 | 2026-10-18 |
| **M16** | 功能补齐（建号端点、`payments` 退款冲正） | ✅ 完成 | 2026-10-19 |
| **M17** | 容灾加固（优雅停机、连接池上限、重试+熔断、WAL/PITR、共享限流） | ✅ 完成 | 2026-10-20 |
| **M18** | 压测与工程级验收（并发压测数据 + 全量回归 + 收尾报告） | ✅ 完成 | 2026-10-21 |
| M12 | 桌面壳与移动端 | ⏸️ **暂不做**（加分项，不影响主干） | — |
| 阶段 1–5 | 交付底座 / 可观测 / RAG 深度 / Agent 可讲性 / 前端工程深度 | ✅ 完成（逐节见下） | 2026-10-22 ~ 10-30 |
| 阶段 6 | 前端体验改造（含预算改总额、知识库失败重试） | ✅ 完成（逐条见下） | 2026-11-03 |
| 阶段 7 | 检索重排（rerank，规则 v1；模型重排未进入） | ✅ 完成（逐条见下） | 2026-11-03 |
| 阶段 8 | 多轮上下文检索（追问改写） | ✅ 完成（逐条见下） | 2026-11-06 |
| 阶段 9 | 长文档片段级排序（口径修正 + 补样本） | ✅ 完成（逐条见下） | 2026-11-06 |
| 阶段 10 | 线上实例 | ⏳ 未开工（需服务器与域名，验收项待定；不阻塞 11/12） | — |
| 阶段 11 | Prompt 版本化 / A-B | ✅ 完成（V1 默认、V2 负结果；逐条见下） | 2026-11-06 |
| 阶段 12 | 小债清理 | ✅ 完成（12.3 选 B；12.4 人工暂缓、CDP 辅助已做） | 2026-11-09 |
| **批次 A** | 可演示底座（A1 端到端演示数据 + A2 管理动作审计 + A3 知识库停用/恢复） | ✅ 完成（12 条全状态 DEMO- 数据；`audit_logs` + `/admin/audit`；知识库 `active` 停用/恢复；952 passed / 浏览器 25/25） | 2026-11-09 |
| **H-001** | 部分退款请求级幂等 + 业务/幂等状态原子提交 | ✅ 完成（958 passed；退款专项 10/10；前端 36 passed；14 步回归退出码 0） | 2026-11-12 |
| **H-002** | 知识库上传/重试管理审计（受理成功 + `failure_reason` 快照 + 测试语料审计清理） | ✅ 完成（958 passed；知识库/审计专项 33 passed；14 步回归退出码 0） | 2026-11-12 |
| **H-003** | AI 依赖就绪状态与失败诊断（`/health/ai` + 环境自检卡片；不调用推理） | ✅ 完成（968 passed；前端 44 passed；14 步回归退出码 0） | 2026-11-12 |
| **H-004** | 引用结构化指代校验（第三层：章/条与片段一致性；不阻断） | ✅ 完成（981 passed；专项 12 unit + 1 integration；14 步回归退出码 0） | 2026-11-13 |

## H-001 · 部分退款原子幂等 ✅

| 验收项 | 证据 |
| --- | --- |
| 退款强制 `Idempotency-Key`，缺失 422 | `backend/tests/test_api_payments.py::test_refund_requires_idempotency_key` |
| 同键同载荷只退一次并返回首个响应 | `test_same_refund_key_replays_without_another_refund` |
| 同键不同载荷 409 | `test_same_refund_key_with_different_payload_is_409` |
| 不同键允许独立部分退款 | `test_different_refund_keys_allow_independent_partial_refunds` |
| 同键并发只执行一次 | `test_concurrent_same_refund_key_executes_once` |
| 幂等完成失败时退款与预算回滚 | `test_refund_business_rolls_back_when_idempotency_completion_fails` |
| 前端发送请求头 | `frontend/src/api/fulfillment.test.ts` |
| 完整回归 | 2026-11-12：`.\scripts\回归验收.ps1` 退出码 0；958 passed；门禁 113 条 |

## H-002 · 知识库上传/重试管理审计 ✅

| 验收项 | 证据 |
| --- | --- |
| 上传受理即留痕，处理失败（502）不撤销 | `test_failed_upload_stays_visible_and_retry_makes_it_ready`：UPLOAD 审计 `before=None`、`after.status=PENDING`、`request_id` 非空 |
| 同版本重复上传 409 不留痕 | 同上：`KNOWLEDGE_DOC_UPLOAD` 仍为 1 条 |
| 重试认领成功才留痕 | 同上：`KNOWLEDGE_DOC_RETRY` 的 `before.status=FAILED`、`before.failure_reason` 保留、`after.status=PENDING` |
| 非 `FAILED` 重试 409 不留痕 | `test_retry_only_accepts_failed_docs_and_requires_admin`：RETRY 审计 0 条 |
| 审计与业务同事务 | `upload_doc` / `retry_doc` 在 commit 前调 `AuditTrail.record()`；审计写失败则动作回滚 |
| 测试语料不污染审计 | `knowledge_eval.py` / `testdata_cleanup.py` 按 `source_key` 前缀清 UPLOAD/RETRY 审计行 |
| 完整回归 | 2026-11-12：`.\scripts\回归验收.ps1` 退出码 0；958 passed；门禁 113 条 |

> 回归期间 `m11-知识库实测` 的验收 5/6 各偶发红过一次（模型走 Agent / 回答延迟）。
> **验收 5/6 均已修**（2026-11-12）：6 = 等 `chat-turn[data-status=done]` + 消息接口有界轮询；
> 5 = 断言结构化事实（离线固定话术 / 在线拒答语义 + 引用编号真实）。m11 连续三轮 **6/6**。
> 判据见 [RISKS.md](RISKS.md) 第五节。

## H-003 · AI 依赖就绪状态与失败诊断 ✅

| 验收项 | 证据 |
| --- | --- |
| 公开只读端点 | `GET /health/ai` 返回 `status` / `llm` / `embedding` / `checked_at` / `cached`；未登录可访问 |
| 不调用推理 | 只 GET `/api/tags`；单元测试用 `MockTransport`，不碰真 Ollama |
| 不泄漏配置 | 载荷只含布尔 / 模型名 / 枚举原因 / 耗时；单测断言无密钥、无内网 URL |
| 探测不放大 | 30s TTL + 单飞；实测第二次请求 `cached=true` |
| 降级可识别 | 连不上 / 超时 / 模型未安装 / 地址无效都归 `degraded`，并给出 `detail` |
| 环境自检展示 | 首页“系统状态”卡片显示对话模型 / Embedding 两行，30s 刷新 |
| 完整回归 | 2026-11-12：14 步退出码 0；**968 passed**；前端 44 passed；浏览器 25/25；窄屏 20/20；m11 6/6；门禁 113 条 |

> **未单列浏览器断言**：给 `浏览器自检.mjs` 加一条会把“25 项”这个契约扩散到 RUNBOOK/README/NOW 与历史快照，
> 收益（卡片多一行文字）与维护面不成比例；卡片文案与降级分支由 8 条 Vitest 覆盖。

## H-004 · 引用结构化指代校验 ✅

| 验收项 | 证据 |
| --- | --- |
| 真实失败样本 | `test_real_invented_chapter_is_reported`：答“第四章第三条”、源“第二章第三条”→ 报“第4章 vs 第2章” |
| 一致样本 | `test_matching_chapter_and_article_passes` → 不报 |
| 不可验证跳过 | `test_missing_chapter_marker_is_unverifiable_not_wrong`：片段无章标记 → 不报 |
| 多来源并集 | `test_union_of_cited_sources`：任一被引来源含声称值即通过 |
| 外部法规不误报 | `test_other_document_title_is_skipped`：`《招标投标法》第四十条` 不被拿去和来源比对 |
| 接入与落库 | `test_invented_chapter_reference_is_caught_and_recorded`：`citation_problems` 出现、警告追加、DB 可读 |
| 离线扫描 | 开发库 7 条带来源的历史回答，0 条被判（样本小，不能据此断言误报率） |
| 完整回归 | 2026-11-13：14 步退出码 0；**981 passed**；前端 44；浏览器 25/25；窄屏 20/20；m11 6/6；门禁 113 条 |

> **保留边界**：跨句指代不查（v1 只查同句）；片段从章中间开始时判不了章；
> 不新增表/字段/迁移，问题仍走 `citation_problems`（不阻断）。详见 [REQUIREMENTS.md](REQUIREMENTS.md) 的 H-004 保留边界。

## 工程级完成 · 阶段计划（M13–M18，2026-10-17 定）

> **为什么要有这一段**：主干（M0–M11 + 三个增强段）已全绿，但"能跑"与"工程级完成"之间
> 还隔着 15 条已知缺口（内控 2 条、功能 2 条、结构 1 条、容灾 5 条、质量 5 条）。
> 零散地修会让"现在到底做完没有"永远说不清 —— 所以先分成可验收的阶段，再逐个关闭。
>
> **顺序不是随意的**：先**收口**（M13，把已知的矛盾数据与结构债清掉，否则后面每个阶段都要在
> 不一致的数据上做判断）→ 再**补审计**（M14）→ 再**闭 A′**（M15，它是差异化主线，但依赖 M13 的
> 数据是对的）→ 再**补功能**（M16）→ 再**加固容灾**（M17，必须在功能冻结之后做，否则改一处
> 就要重测一次）→ 最后**压测与总验收**（M18，给出 QPS/P95 才算有性能证据）。
>
> 每个阶段的完成判据只有一条：**`.\scripts\回归验收.ps1` 退出码 0，且该阶段验收项逐条打勾**。

### M13 · 收口：结构债 + 数据一致性

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 13.1 | `CAT-IT` 审批策略与制度对齐 | `CAT-IT` 矩阵 4/4 通过；策略版本 +1 有留痕 | ✅ 2026-10-17（策略改四档，v1→v2） |
| 13.2 | `0111`「笔记本」品类定性 | 明确它是**残留**还是**业务数据**；残留→清掉并回查 0；业务数据→补齐审批策略使其 4/4 通过 | ✅ 2026-10-18 **按残留清掉**（你批准）。清前查证：`created_at=2026-10-02 20:15:56`，比种子品类（`CAT-IT`/`CAT-OFFICE`，10-03 15:52:33 同毫秒批量插入）**早 19 小时**；`form_schema={}` 而种子有完整 schema；**申请 0 / 预算 0 引用**；全仓搜 `笔记本` 只命中 `tools.py` 一句示例文案、搜 `0111` 无命中；测试品类码都带前缀（`TCAT-`/`TCAT-PAGE-`/`SELFCHECK-`）→ 判定为**开发期手工冒烟数据**。删除前把整行（含策略 JSON）导出到 `backend/.tmp/deleted-category-0111.json`（`.tmp/` 已 gitignore），可据此还原。删除后：`remaining_0111=0`、品类剩 `CAT-IT`/`CAT-OFFICE`、矩阵两者均 **4/4** |
| 13.3 | 组合根：`coordinators/` 不再直接依赖会话工厂 | `Get-ChildItem app\application\coordinators -Recurse \| Select-String "from app\.database import"` **0 命中**；协调者里 `SessionFactory(` **0 处调用**（只允许出现在解释性注释里）；新增 [app/infrastructure/runtime.py](backend/app/infrastructure/runtime.py) 作为唯一注入点；回归全绿 | ✅ 2026-10-18（`purchase` 改注入 `new_session`、`knowledge` 改成 session 必填） |
| 13.4 | 清理脚本认新表 | `testdata_cleanup.py` 能清 `clauses`（判据：**出处制度要删** 或 **确认人是测试账号**，取并集）；残留回查里多出"条款"一项 | ✅ 2026-10-18（回查 7 项，实测 `条款: 0`；种子条款 6 条未被误删） |
| 13.5 | 文档口径对齐 | `RISKS#6`、`AI-评测baseline` 门禁口径、`MAP` 环境坑 15–17（2026-10-31 重编号后为坑 18–20）均已更新；`node scripts\检查文档链接.mjs` 0 断链 | ✅ 2026-10-17 |

### M14 · 审计与内控补强

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 14.1 | **被拒尝试留痕**（越权 403 / 越级 403 / 无权） | 新增审计事件表（`actor/action/resource/timestamp/result=DENIED/request_id`），**不混进 `request_events`**；探针新增一条"403 之后审计表里有记录" | ✅ 2026-10-18。新表 `denied_attempts`（迁移 `c4a9e2f17b83`，无外键、只追加），字段 `actor_id/actor_role/method/path/status_code/code/detail/request_id/occurred_at`；写入走 `infrastructure/audit_sink.py` 的**独立事务**（拒绝发生时业务事务正在回滚，跟着回滚等于没记），失败只记 warning、不把 403 变成 500（fail-open）。挂点在 `main.py` 的 `BusinessError` 处理器（`status_code == 403`），actor 由 `deps.get_current_user` 写进 `request.state`。**刻意只记 403 不记 404**：404 同时表示"不存在"与"不可见"，两者不可区分，记了就是噪声。验证：`tests/test_denied_audit.py` 2 条（403 留痕字段全对 / 404 不留痕）+ 探针「接缝③」（用响应头 `request_id` 反查，actor/路径/缺哪个角色全对）+ `testdata_cleanup.py` 增加"孤儿痕迹"清理与回查。探针 21 → **22/22 全绿** |
| 14.2 | 履约可见性判断收成一处 | 前端只保留一个常量来源（`lib/roles.ts`）；现有 3 条浏览器断言全绿 | ✅ 2026-10-18。新增 `frontend/src/lib/roles.ts`（`FULFILLMENT_ROLES` / `BUDGET_ROLES` / `canFulfill()` / `canSeeBudgets()`），`App.tsx` 菜单、`router.tsx` 两处守卫（`/budgets`、`/fulfillment`）、`pages/Home.tsx` 快捷入口全部改为引用 —— 原先三处各写一份字面量、靠注释提醒"一起改"。`npx tsc --noEmit` 无错、`vitest` 28 条通过 |

### M15 · A′ 闭环（差异化主线）

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 15.1 | 覆盖矩阵接口 | `GET /api/v1/admin/policy/coverage` 返回**三类**：已实现 / 不可机械核查（带原因）/ 缺口；有集成测试 | ✅ 2026-10-18。路由在 `boundaries/http/policy.py`（ADMIN 组），判定是纯函数 `domain/clause.py::classify_coverage`：空策略库 / 无 `required_roles` / 条件引用非金额字段 → **不可机械核查并带原因**；任一品类策略在临界金额上缺角色 → **缺口**（逐条 `policy_code: detail`）；不可机械核查**优先于**缺口（不知道能不能判，就不能说它没落地）。验证：`tests/test_api_policy_audit.py::test_coverage_matrix_three_classes`（三类齐全、计数自洽）+ `tests/test_clause.py` 6 条覆盖分类单测 |
| 15.2 | 覆盖矩阵页面 | 管理员页面上能看到"哪条制度没落到策略上"，并区分三类；浏览器自检 +1 条断言 | ✅ 2026-10-18。新页 `/admin/policy-coverage`（`pages/admin/PolicyCoverage.tsx`，菜单「制度落地」，仅 ADMIN）：三个分色计数 + 逐条「条款 / 状态 / 制度要求 / 结论依据」，缺口一条条写清是哪个品类缺哪一级。`HintNote` 明写"不可机械核查 ≠ 通过"。验证：浏览器自检新增 **C4**（进页面、等三个计数、断言菜单项与三类都在），17 → **18/18 全绿** |
| 15.3 | 运行时写 `clause_key` | `approval_tasks` 迁新增 `clause_key` 列；提交时按策略步骤回填；历史行为不变（可空） | ✅ 2026-10-18。迁移 `e8f2b7a10c43` 加列（`String(64)` 可空 + 索引，**不回填历史**、不加外键——锚的是业务键不是版本 id，换版不该让历史任务失联）。`ApprovalStep` 增 `clause_key`，`_plan_tasks` 原样带进任务，`TaskOut` 暴露给待办页。形状校验在 `catalog._assert_policy_valid`：唯一权威是 `domain/clause.clause_key_is_valid`，放进 `rules` 会与 `clause` 成环（`clause` 已 import `approval_engine`）。验证：`test_submit_fills_clause_key_from_policy_step`（绑定的那级有值、没绑的那级为 `None`） |
| 15.4 | 偏差报告 | 已发生审批 vs 条款：**缺级告警、多级只记录**；一条集成测试覆盖两种判定 | ✅ 2026-10-18。`GET /api/v1/admin/policy/deviations`：按「单据 × 条款锚点」把**整条链**的角色集合与条款要求比（只看绑定那一级会把缺级误判成一致），`MISSING` → `ALERT`、`EXTRA` → `INFO`（多级只记录，制度常比策略严，不该每条都比规则更严就当事故）。没有锚点的历史单、条款无角色要求的，都记「不可核查」而不是"一致"。验证：`test_deviation_report_missing_alerts_and_extra_only_records`（同一响应里 ALERT/MISSING 与 INFO/EXTRA 各一条） |
| 15.5 | 条款确认接口 | `POST /api/v1/admin/clauses/{id}/confirm`（ADMIN）；替代现在只能写脚本的做法；重复确认 409 | ✅ 2026-10-18。`POST /api/v1/admin/clauses/{id}/confirm` 复用 `ClauseRepository.confirm`（结束旧版、钉生效起点、写确认人），重复确认 / 已结束版本 → **409 `CONFLICT`**；配套 `GET /api/v1/admin/clauses?limit=` 列出**含未确认候选**的条款（`list_all`，否则"抽出来等人确认"这一步在界面上无从下手），响应带 `pending` 计数。验证：`test_confirm_clause_twice_conflicts`（候选 `confirmed=false` → 确认 200 → 再确认 409） |

### M16 · 功能补齐

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 16.1 | 建号 HTTP 端点（ADMIN） | `POST /api/v1/admin/users`；用户名唯一冲突 409；密码走与登录同一套哈希；集成测试 + 权限断言（非 ADMIN 403） | ✅ 2026-10-19。`POST /api/v1/admin/users`（201）→ `AuthCoordinator.create_account`：用户名 `strip().lower()`（与登录同规则）、口令走 `hash_password`（同一套）、短口令/未知角色/无角色/不存在的部门各给 422 且**带业务 code**（`WEAK_PASSWORD` / `INVALID_ROLE` / `NO_ROLE` / `INVALID_DEPARTMENT`），重名由 `create_user` 的 `IntegrityError` 翻成 **409 `CONFLICT`**；响应 `UserOut` **不含任何哈希字段**。`require_department` 先查部门，避免外键违约变成 500。验证：`test_api_users.py` 7 passed（含"新号能登录"、"非 ADMIN 403"、"ADMIN 角色可授予并回显"） |
| 16.2 | `payments` 退款冲正 | **新状态** `REFUNDED` + 反向流水（不改 `PAID` 语义）；已付金额不可超退；集成测试覆盖"部分退 / 全退 / 退超" | ✅ 2026-10-19。迁移 `a17c40f8b26e`：`payments.refunded_fen`（+ CHECK `refunded_fen <= amount`）、新表 `payment_refunds`（每次退款一行：金额/原因/谁/何时）、状态枚举加 `REFUNDED`；`budget_transactions` 的 `UNIQUE(request_id, kind)` 改成**部分唯一索引**（`WHERE kind <> 'REFUND'`）—— 其余三类仍唯一，退款可累积多行。用例 `SettlementCoordinator.refund`：**条件更新**（`status='PAID'` + `refunded_fen` 乐观锁 + `<= amount` 守卫）→ 写退款流水 → 预算冲正（`amount_spent -= 本次退款`，写 `REFUND` 流水）→ `REFUND_COMPLETED` 事件（主单状态不变）→ commit。判定在纯函数 `domain/payment_refund.plan_refund`（先判账坏 `STATE_BROKEN`、再判金额非法、再判超退）。**`PAID` 语义不变**：部分退款后仍是 `PAID`，退满才 `REFUNDED`。验证：`test_payment_refund.py` 11 passed（纯函数）+ `test_api_payments.py` 28 passed（部分退：状态仍 PAID / 累计累加 / 预算减 / REFUND 流水；全退：`REFUNDED` / 可退 0 / 再退 409；退超：422 `REFUND_EXCEEDS_PAID` 且账没动；非 FINANCE 403） |

### M17 · 容灾加固

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 17.1 | 优雅停机 | `lifespan` 收尾：停止接新请求 → 等在途请求 → `engine.dispose()`；脚本验证"进程收到终止信号时不留半截事务" | ✅ 2026-10-19。`backend/app/infrastructure/lifecycle.py` 的 `DrainController`（`begin_drain()` / `track()` / `wait_drained(10s)`）+ `backend/app/main.py` 的 `lifespan`：`yield` 之后先排水、再 `engine.dispose()`，并打一行 `shutdown drain inflight_at_drain=… drained=… remaining=… wait_ms=…`；排水期间新请求直接 503 `SERVER_DRAINING`（带 `X-Request-Id`）。脚本 `backend/scripts/shutdown_probe.py`：独立起 8021 → 6 线程提交（100 条明细/单）→ `CTRL_BREAK_EVENT` → 回查"非 DRAFT 必有审批链、有链必有任务"。实测：`inflight_at_drain=0 drained=True remaining=0 wait_ms=76.8`、**信号后仍有 6 次提交成功**、25 张单无半截、无 5xx。⚠️ Windows + uvicorn 0.54.0 收到 `CTRL_BREAK_EVENT` 走完优雅停机后**退出码是 3**（不是 0），判据写成"退出码 0 或 3 + 日志含 `Application shutdown complete`" |
| 17.2 | 连接池显式上限 | `pool_size` / `max_overflow` 进配置（默认值写明），并有一条断言"并发超过池上限时排队而不是报错" | ✅ 2026-10-19。`config.py` 新增 `db_pool_size=5` / `db_max_overflow=5`（上限写出来才可核验），`database.py` 的 `create_async_engine` 显式传 `pool_size` / `max_overflow`。验证 `backend/tests/test_db_pool.py`（integration，2 passed）：引擎池尺寸 == 配置值；独立引擎 `pool_size=1, max_overflow=0, pool_timeout=5` 下 3 个并发各 `pg_sleep(0.15)` **全部成功、峰值并发 == 1**（排队而不是报错）。坑：`async with factory() as session` 是懒的，不 `await session.connection()` 就不会从池里取连接 |
| 17.3 | 模型调用重试 + 熔断 | 有限次重试（只重试可重试错误）、熔断时间窗、熔断打开时**明确报错**而不是静默降级；纯函数单测 + 一条集成验证 | ✅ 2026-10-19。纯函数 `domain/model_resilience.py`：`should_retry` / `classify`（可重试状态码 408/425/429/500/502/503/504 + 连接类错误；`yielded_any` 已吐出内容就不再重试，避免重复生成）、`CircuitBreaker`（阈值 3、恢复 30s、半开只放一个探针、探针失败立刻重开）。基础设施 `infrastructure/resilient_chat.py` 的 `ResilientChatModel` 每次尝试**重新构造**生成器，首个 chunk 到达即记成功；熔断打开时抛 `CircuitOpenError`（带 `retry_after_seconds`），**不静默降级**。接线在 `boundaries/http/knowledge.py` 的 `_chat_model()`：远端模型才包（本地 `LocalExtractiveChat` 不包）。验证 `tests/test_model_resilience.py` 12 passed（判据矩阵 5 + 熔断 6 + 一条真 HTTP 集成：前两次 503、第三次 SSE 成功、`attempts==3`、熔断器仍关闭） |
| 17.4 | WAL 归档 / PITR | `archive_mode` + `archive_command`；`恢复演练.ps1` 扩成"按时间点恢复"并实测一次 | ✅ 2026-10-20。`D:\develop\procurement\docker-compose.yml`（仓库外，备份 `.bak-20261020-wal`）：卷 `./data/archive:/var/lib/postgresql/archive` + `command: postgres -c archive_mode=on -c archive_command=… -c archive_timeout=60s`（写 `command` 不改数据目录，容器重建不丢）。实测 `archive_mode=on`、`archived_count` 递增、16 MB 段落到宿主机。`scripts/恢复演练.ps1 -Pitr`：`pg_basebackup` → 写入 `before`/`after` 两个标记并取 `clock_timestamp()` 作目标 → 切 WAL 等归档 → `postgresql.auto.conf` 写 `restore_command`/`recovery_target_time`/`recovery_target_action=promote` + `recovery.signal` → 临时实例（5433）恢复到目标时刻 → 断言只有 `before`。实跑 `PITR_IN_RECOVERY=f`、`PITR_LABELS=before`、`PITR_AFTER_ROWS=0`、日志 `archive recovery complete`。**演练用 `pitr_probe` 表在源库留下两行标记**（脚本 `.NOTES` 已写明）。 |
| 17.5 | 共享限流/配额 | 登录限流与对话配额不再用进程内 `dict`；多实例下仍生效（存储选型见 DECISIONS） | ✅ 2026-10-20。迁移 `b7f19c3d5e21`：`rate_limit_events`（bucket/subject/amount/occurred_at，追加式）+ `rate_limit_leases`（`(bucket,subject)` 复合主键 `last_at`，原子租约）。`RateLimitStore` 用 `insert … on conflict do update … where last_at <= now-gap … returning`，最小间隔**一次原子操作定胜负**；`LoginThrottle` / `TokenQuota` 全部改 async 走它；清理由 `rate_limit_sweeper.RateLimitSweeper` 每小时扫一次（7 天保留期，`lifespan` 里起、停机时**先停任务再 dispose 池**，失败只记 warning）。验证：`test_login_throttle.py` 8 + `test_token_quota.py` 14（1 unit + 13 integration）+ `test_rate_limit_shared.py` 5 —— 两实例共享 / 20 并发写入一条不少 / 10 并发租约只放行 1 / 过期清理 / **换引擎（模拟重启）后计数仍在**。取舍：配额是成本护栏不是账本，并发下允许多放一轮（模块注释写明）。 |

### M18 · 压测与工程级验收

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 18.1 | 并发压测 | 给出 **QPS / P95 / 错误率**；断言"并发预留不超预算、无残留锁"；脚本进 `scripts\` | ✅ 2026-10-21。脚本 `backend/scripts/concurrent_stress.py`（与 `m6_smoke.py` / `regression_probes.py` 同目录 —— 后端脚本的既有落点；**不进 14 步回归**：它会抢预算、造并发，与"每次提交都要能跑"不是一类）。四段：8 并发抢 360 000 分预算 → 8 并发同键重放（边界余额）→ 并发撤回 → 30 并发 × 4 轮读。断言：`200=4 / 422=4 / 0 个 5xx`、`reserved=成功数×80 000 ≤ total`、每张成功单**恰一条** RESERVE、成功单都有流有任务；同键 ×6 只执行一次（`200=1 / 409=5 / RESERVE=1`）；撤回后 `reserved=0`、每笔恰一条 RELEASE；`pg_locks` 未授予锁 0、`pg_prepared_xacts` 0。数字（本机 dev 单进程，四次运行）：提交 **12–21 QPS**（P95 476–644ms）、同键重放 11–24 QPS、撤回 10–15 QPS、并发读 **60–137 QPS**、**错误率每次 0.0%**（139–140 请求，0 个 5xx/网络异常）。新测出容量边界：20 并发提交排满 5+5 池、超 30s `pool_timeout` 成批 503 `DATABASE_UNAVAILABLE`（已记入 RISKS 第二节）。明细见 [docs/工程级完成-结项报告.md](docs/工程级完成-结项报告.md) 第三节 |
| 18.2 | 全量回归 + 收尾 | 14 步回归退出码 0；`PROGRESS`/`NOW`/`RISKS`/`DECISIONS` 与代码一致；一份"工程级完成"结项报告 | ✅ 2026-10-21。`.\scripts\回归验收.ps1` **14 步退出码 0**（`829 passed in 191.65s`、ruff+mypy 107 files、tsc 0、vitest 28、build 1.04s、m6 19/19、探针 22/22、浏览器 18/18、m11 6/6、窄屏 20/20、评测门禁 27 条通过、清理 ✅干净）；文档链接 216 条 0 断链。结项报告 [docs/工程级完成-结项报告.md](docs/工程级完成-结项报告.md)（PROJECT_INDEX 已加路由），内容：六阶段结论、规模数字、压测口径与容量边界、边界指向、复跑命令。同轮更新 NOW（M13–M18 全绿、数字）、RISKS（容量边界）、DECISIONS（压测取值与"不进回归"）、Development progress（M18 四问）、RUNBOOK（2.4 与脚本清单加压测脚本）、README（数字与验证入口） |

**明确不算在 M13–M18 里的**（已判定不做，理由见 [DECISIONS.md](DECISIONS.md) 第七节与 [RISKS.md](RISKS.md) 第二节）：
M12 桌面壳与移动端、多 Agent 协作、MCP、部分收货、拆单、按品类分档比价线、PDF 制度、看板分页/筛选、视觉回归、真云端 LLM。

### M18 之后 · P0 补强（2026-10-21，不在阶段计划内）

> 起因：拿本项目与外部 agent 项目/框架的做法对照后，发现三条**"看着有、实际没有"**的兜底。
> 三条都只改 AI 调用路径，不动业务语义。权威取舍见 [DECISIONS.md](DECISIONS.md) 第六节末两行。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| P0-1 | 熔断状态共享 | 熔断不再"每请求 new 一个"；多进程/多实例下连续失败真的会在共享状态上累计；半开只放一个探针 | ✅ 2026-10-21。表 `circuit_breaker_state`（`key`=模型名，`failures`/`opened_at`/`probe_until`）+ `CircuitBreakerStore`：`before_call` 用**一条条件 UPDATE 原子抢探针位**（`opened_at + recovery <= now` 且探针位空），抢不到就读行判 DENY 并回剩余秒数；`record_failure` 用 `select … for update` + 纯函数 `after_failure`（半开失败**立刻重开**，不重新累计）。`_chat_model()` 改为 `shared_breaker(f"chat:{model}")`。迁移 `c9d31e5a8f04`（head）。验证 `tests/test_circuit_breaker_store.py` 5 passed：三次失败开窗、窗口内 DENY 且剩余秒数正确、10 并发只放 1 个探针、探针失败立刻重开、成功清零、**换 store 实例仍看得到同一状态**（模拟重启/多实例） |
| P0-2 | 结构化 `CIRCUIT_OPEN` | 熔断打开时返回机器可读的"别重试"（而不是裸 500/503 让调用方更用力重试） | ✅ 2026-10-21。`app/main.py` 注册 `CircuitOpenError` 处理器 → **503** + `{"code":"CIRCUIT_OPEN","retryable":false,"retry_after_seconds":N,"hint":"…请不要立即重试，也不要换一种问法…"}`；流式路径 `model_error_event()` 用**同一套词汇**（`CIRCUIT_OPEN` vs `MODEL_CALL_FAILED`），两处 `yield "error"` 都改了。验证：`test_circuit_open_handler_is_structured_and_says_do_not_retry` + `test_stream_error_event_uses_the_same_vocabulary`（hint 必须含"不要"） |
| P0-3 | 单一总预算 | 模型调用、工具调用、重试**共用**一个 deadline，超时的真实上界不再是乘积 | ✅ 2026-10-21。`agent.py`：`deadline = started + MAX_TOTAL_SECONDS(180s)`，每轮开头取剩余、`<=0` 直接 guard + `stop_reason="timeout"`；`stream_turn(...)` 与每次工具 `_execute(...)` 都用 `asyncio.timeout(remaining)`；超时保留半截文本、发 guard 步并说明"已中断，不是模型答完"。验证 `test_total_budget_interrupts_a_slow_model`（把预算压到 0.05s，迟到的回答不得混入答案） |

**全量回归**：补 P0 后第一次 14 步红（`::` 绑定参数坑）→ 修后 14 步退出码 0（`843 passed`）→ 再加两条结构化错误单测 → **最终 `845 passed`、14 步退出码 0**（2026-10-21 22:28，`pytest 435.73s`）。

### 工程级之后 · 阶段 1 交付底座（2026-10-22，不在阶段计划内）

> 起因：项目"能跑、能测"，但**只在能跑 Python 的机器上能跑**——没有镜像、没有 CI，
> 换台电脑要装 47 个包。这一阶段只补交付链，不改业务代码。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| S1-1 | 容器化全栈 | `docker compose up -d --build` 起 db + migrate + api + web；前端 nginx 同源反代 `/api`、`/health`；SPA 刷新不 404；SSE 不缓冲 | ✅ 2026-10-22。`backend/Dockerfile`（python:3.12-slim、非 root、标准库探活）、`frontend/Dockerfile`（node:24 构建 → nginx:1.27，镜像 74 MB）、`frontend/nginx.conf`、compose 新增 `migrate`/`api`/`web` 三个服务（迁移用一次性容器，多副本不会并发迁移）。实测：`migrate` **Exited(0)**、`api`/`web` healthy、`/health/ready` 返回 `{"status":"ok","database":"up"}`、`GET /requests/<uuid>` 返回 200 text/html（SPA 回退）、**经 5174 反代登录 200**、**经反代问制度 200 且 `used_model=true`**（容器 → 宿主机 Ollama 打通）。端口可覆盖（`API_PORT`/`WEB_PORT`），本机 8000/5173 被占也能起 |
| S1-2 | CI 三道门 | 后端（ruff / mypy / 迁移**升-回滚-再升** / 全部 pytest）、前端（tsc / vitest / build）、镜像可构建 | ✅ 2026-10-22。`.github/workflows/ci.yml` 三个并行 job；PG 用 `pgvector/pgvector:pg16`（与本地一致，`CREATE EXTENSION vector` 才不会挂）；`actionlint` 0 问题；本机等价命令全跑过（迁移 `downgrade -1 → upgrade head` 实测通过）。**评测门禁不进 CI**（依赖 Ollama 真模型，runner 上没有；假装跑会让绿色变假信号） |
| S1-3 | 锁文件修复 | 镜像/CI 能按锁文件装出**能启动**的环境 | ✅ 2026-10-22。`requirements.lock.txt` 原来缺 `pgvector` / `Pillow` / `python-multipart`（镜像启动即 `ModuleNotFoundError: pgvector`），用工作 venv `pip freeze` 重生成 → **47 个包**，三个缺失项已补齐 |
| S1-4 | 容器里的模型可达 | 容器内后端能连宿主机 Ollama | ✅ 2026-10-22。`scripts/ollama.ps1 -Serve -Container` 让 Ollama 监听 `0.0.0.0:11434`（默认 127.0.0.1 时容器连过去是 Connection refused）；compose 默认 `host.docker.internal`，且**不要**加 `extra_hosts: host-gateway`（Docker Desktop 上反而 Network unreachable，本机实测） |

**验证**：`docker compose build` 两个镜像成功；容器栈起停一轮后已清理（只留 db）；`git status` 见提交记录。

### 工程级之后 · 阶段 2 可观测（2026-10-23）

> 起因：系统原来只有一行访问日志。出问题时能回答"这次请求多慢"，
> 回答不了"**这几分钟**到底慢在哪、错在哪、慢在 SQL 还是慢在模型"。
> 这一阶段只补**看得到**，不改业务行为。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| S2-1 | 指标端点 | `/metrics` 能吐出 HTTP 请求数/延迟/在途、数据库语句耗时、慢查询计数；路由标签是**模板**不是原始路径 | ✅ 2026-10-23。`app/infrastructure/metrics.py` 五个指标（`http_requests_total` / `http_request_duration_seconds` / `http_inflight_requests` / `db_query_duration_seconds` / `db_slow_queries_total`）+ `app_info{version}`；中间件在 `finally` 里记账（**抛异常的请求也计数**，否则错误率被系统性低估）；404 与爬虫统一归 `<unmatched>` 一个桶。实测：`/health/live` 后抓取可见 `route="/health/live",status="200"`；`/nope` → `<unmatched>,status="404"`；`/health/ready` 让它出现 `db_query_duration_seconds_count{operation="select"}` |
| S2-2 | 慢查询可见 | 超过阈值（0.5s）的语句进计数器 + 一条带 `request_id` 的日志 | ✅ 2026-10-23。SQLAlchemy 引擎级事件（`before/after_cursor_execute`）计时，语句类型取首词（`select/insert/update/delete/with/other`）；**只记类型+耗时+request_id，不记 SQL 原文**（原文可能有金额、哈希）。验证：`tests/test_metrics.py` 集成用例跑 `select pg_sleep(0.6)` → 计数器增长、日志出现 `db slow query ... request_id=…`。阈值做成常量而不是配置项（固定口径，多一个开关只是多一个可核验面） |
| S2-3 | 本机可观测栈 | `--profile monitoring` 起 Prometheus + Grafana，看板自动装载，抓取目标 UP | ✅ 2026-10-23。compose 加 `prometheus`（v2.55.1，15s 抓 `api:8000/metrics`，保留 7 天）与 `grafana`（11.3.0，数据源+看板由 provisioning 自动装载）；看板「采购系统 · 运行概览」五个面板：5xx 比例、在途请求、请求速率（按路由）、P95 延迟（按路由）、慢查询。实测：Prometheus `targets` → `health=up`；Grafana `/api/health` 200、`/api/search` 能看到 uid `procurement-overview`；面板渲染出 0.00% / 1 / 按路由曲线 |
| S2-4 | 指标不外泄 | 经 nginx（5173）拿不到指标；`/metrics` 不进 OpenAPI | ✅ 2026-10-23。nginx 只反代 `/api/` 与 `/health/`，实测 `GET :5173/metrics` 返回 SPA 首页、正文里 **0 处** `# HELP http_requests_total`；接口 `include_in_schema=False`。**没有给它配密码**：Prometheus 抓取端发不了登录态，配密码只会让人把密码写进抓取配置；真要对公网开放应在反代层限网段 |

**验证**：`pytest tests/test_metrics.py`（8 单测 + 3 集成）全绿；容器镜像重建后 `/metrics` 可用；`docker compose --profile monitoring up -d prometheus grafana` 起得来；`.\scripts\回归验收.ps1` 14 步退出码 0。

### 工程级之后 · 阶段 3 RAG 深度（2026-10-26）

> 起因：回答"我们的 RAG 做了什么改进"时，原来只能说"用了向量检索"。
> 评测集只有 3 篇文档时 `Recall@5`/`MRR` 全是 1.000 —— **指标到顶，测不出任何改进**。
> 这一阶段先把评测集做出"可分辨度"，再谈混合检索。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| S3-1 | 评测集扩到可分辨 | 语料含**同类但阈值不同**的干扰制度；用例扩到 40+；基线 `MRR < 1`（说明排序有可测空间） | ✅ 2026-10-26。新增 5 篇同类制度（工程 50 万 / 服务 30 万 / IT 20 万 / 固定资产 2000 元 / 合同 50 万会签）与 20 条用例 → **8 篇 / 47 条**；新基线 `Recall@5 1.000`、`Precision@5 0.200`、**`MRR 0.943`**、`NDCG@5 0.958`、回答成功率 0.974。Recall 仍饱和，**排序质量成为瓶颈** |
| S3-2 | 词面通道（pg_trgm） | `pg_trgm` 扩展 + GIN 索引；词面检索按 `similarity()` 排序且**带余弦分**（否则召回的片没有分数、会被阈值全拒） | ✅ 2026-10-26。迁移 `d8a4e71c2f36`（`CREATE EXTENSION IF NOT EXISTS pg_trgm` + `ix_knowledge_chunks_content_trgm`，downgrade 只删索引）；`KnowledgeRepository.search_chunks_lexical` 与 `candidates_hybrid`（两路各取 `top_k × 4`）；`tests/test_knowledge_hybrid.py` 用 `E-2026-0007` 验证"稠密排 A、词面排 B" |
| S3-3 | 融合：RRF 只排序、分数仍用余弦 | 融合不得改变阈值口径；RRF 与加权和要有**实测对比**，负结果要写下来 | ✅ 2026-10-26。`domain/retrieval_fusion.py` 的 `reciprocal_rank_fusion(rankings, *, k=60, weights=None)`（纯函数 7 条单测）；三种方案实测：加权和当分数 → 误拒答 21 条（成功率 0.447）；加权和只排序 → 与基线完全一致（量纲被淹）；RRF 等权 → MRR 0.787；**采用词面权重 0.2 → MRR 0.943 / NDCG 0.958（与基线持平）**。完整对比与三条负结果的根因见 [docs/AI-评测baseline.md](docs/AI-评测baseline.md) 阶段 3 |
| S3-4 | 混合检索可关 | 没有词面信号（纯口语问句）时走纯稠密，不白花一次 SQL | ✅ 2026-10-26。`has_lexical_signal()` 判"是否含编号/字母数字片段"；`normalize_query()` 去标点与空白（`similarity()` 把标点算进 trigram 会压低分数） |

**验证**：`pytest tests/test_retrieval_fusion.py tests/test_knowledge_hybrid.py`（7 单测 + 4 集成）全绿；`knowledge_eval.py` 47/47 跑通；`ruff` + `mypy`（111 files）0 问题；`.\scripts\回归验收.ps1` 14 步退出码 0。

### 工程级之后 · 阶段 4 Agent 可讲性（2026-10-30 定 · 2026-10-30 完成）

> 起因：Agent 已经能"查数据 + 调工具 + 中断续跑"，但这些**只能靠读代码知道** ——
> 出问题要翻库、给不出"这次为什么这么答"的界面；同时阶段 3 留了个真缺陷
> （`near_miss` 0/5：近义但无档的问题会被答出去），要在这层修。
> **`agent_runs` 与断点续跑已经存在，本阶段不重做，只补"看得见"和"答得准"。**

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 4.1 | 运行轨迹查询接口 | `GET /api/v1/admin/agent-runs`（可按 `status` / `actor` / 时间筛，分页）与 `GET /api/v1/admin/agent-runs/{id}`：返回 `status` / `stop_reason` / `answer` / 有序 `trace` 步骤；**权限范围写进 `WHERE`**（ADMIN 看全部，其他角色只看自己的）；有集成测试（含"别人的运行 → 404"） | ✅ 2026-10-30。`boundaries/http/agent_runs.py`（**只读**：轨迹的唯一写入者是 Agent 循环，这里没有改/删入口）+ `application/coordinators/agent_runs.py`：可见范围由 **调用者身份**推出（ADMIN → None，其他 → 自己 id），`actor` 查询参数只是筛选、对非管理员被强制忽略；范围进 `WHERE`，`total` 与列表同口径；别人的详情给 **404**。`tests/test_api_agent_runs.py` 6 passed（列表+详情轨迹顺序 `[1,1,2]`、未知 id 404、`status` 过滤与非法 422、非管理员只见自己的、管理员按 `actor` 筛、非管理员传别人 `actor` 也提不了权） |
| 4.2 | 回放页面 | 管理员页面列出运行（时间 / 提问 / 状态 / 停止原因 / 步数），点开看步骤时间线（轮次、工具名、参数摘要、结果摘要）；浏览器自检 +1 条断言 | ✅ 2026-10-30。`frontend/src/pages/admin/AgentRuns.tsx`：列表（时间/提问/状态/停止原因/步数）+「回放」展开步骤时间线（轮次、工具、参数、结果摘要、耗时、token），`null` 显示"未上报"而不是 0；路由 `/admin/agent-runs`，菜单「Agent 轨迹」。浏览器自检新增 **C5**（等 `[data-testid=agent-runs]` + 菜单项），`node scripts\浏览器自检.mjs` → **19/19** |
| 4.3 | 步骤级耗时与用量 | `trace` 的每步补 `duration_ms` 与 `total_tokens`（模型步）/ `duration_ms`（工具步）；回放页显示；集成测试断言一次真实问答的 `tool_result` 步有 `duration_ms > 0` | ✅ 2026-10-30。`AgentStep` 加 `duration_ms` / `total_tokens`：`tool_call` 记**模型这一轮**的耗时与**增量 token**，`tool_result` 记**工具执行**耗时（续跑复用记 `None`）；拿不到就是 `None`，不估算。单测 `tests/test_agent.py::test_steps_carry_their_own_duration_and_tokens`（替身每轮上报累计用量，断言 `tool_call.total_tokens == 55`、`tool_result` 无 token）；`test_agent.py` **19 passed**；回放页与 4.1 的接口都透出这两个字段 |
| 4.4 | 答前核对条文（治 `near_miss`） | 命中片段里**问句的关键数字/比例**一个都没出现时，不得给出"有档回答"，降级为"制度中未找到明确规定"；纯函数 + 单测；评测 `near_miss` 从 **0/5 提到 ≥3/5**，`offtopic` 不退化（3/4），`F/C/L` 回答成功率不下降 | ✅ 2026-10-30。`domain/policy_support.py`（`ATTRIBUTE_TERMS` 量化属性清单 + `missing_attributes`）：判据是"**被问到的那个属性，条文里有没有**"，因为整体覆盖率分不开两类（可答的口语化问题 0.00–0.33，near_miss 0.30–0.36，区间重叠）；接线在 `_prepare` 的 `decide_grounding` 之后，缺属性 → 降级为无依据回答并写明缺哪一项。`tests/test_policy_support.py` 12 passed；评测门禁：**near_miss 0/5 → 5/5**、`offtopic` 3/4 未退化、回答成功率 **0.974**（改前 0.974）、Recall/MRR/NDCG/支撑率不变 |
| 4.5 | MCP 只读工具 | 用官方 `mcp` SDK 起 stdio server（`python -m app.mcp_server`），暴露现有只读工具；`backend/scripts/mcp_probe.py` 验证 `initialize` / `tools/list` / `tools/call` 三步；**权限与审计走同一套**（复用 `application/tools.py` 的执行分支，不另开旁路） | ✅ 2026-10-30。`app/mcp_server.py`（官方 SDK `mcp==1.30.0`）：暴露 `list_my_purchase_requests` / `get_purchase_request` / `list_my_approval_todos` / `search_policy`，**不暴露写工具**（写操作要"模型提议 → 人确认 → 令牌执行"，MCP 客户端没有那个确认界面）；身份来自启动前的 `MCP_ACTOR_USERNAME`（参数里没有任何身份字段），执行直接调 `run_tool()` → 采购/审批用例层（同一套可见范围）；日志只往 stderr 写（stdout 是协议通道）。`scripts/mcp_probe.py` **5/5**：握手 `serverInfo=procurement-app`、工具清单四项且无写工具、`list_my_purchase_requests` 返回 JSON、`create_purchase_draft` 被拒 |

**完成判据**：上面五行全 ✅ + `.\scripts\回归验收.ps1` 退出码 0 + 文档（本节打勾、`NOW.md`、本阶段四问）同步。

### 工程级之后 · 阶段 5 前端工程深度（2026-10-30）

> 起因：对照 [B2B SaaS 界面调研](https://gev.design/resources/fix-saas-ui-costing-enterprise-deals/) 的四类"UI 债"
> （**数据密度不足** / 组件层级不一致 / **管理页被忽视** / 产品与营销割裂），
> 本仓库前端不缺布局，缺的是"像成品"的那几个具体约定：表格没有语义、焦点环被压掉、
> 列表不能带走数据、也没有任何性能基线。这一阶段只补这些，不重做设计。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| S5-1 | 可访问性基线 | 跳转链接（Tab 可聚焦、指到 `#main`）；提示类组件有 `role`（错误 `alert` / 加载 `status`）；表格有 `<caption>`（`sr-only`）与 `th scope="col"`；输入框保留 `focus-visible` 焦点环；浏览器自检有断言 | ✅ 2026-10-30。`index.css` 加 `.sr-only` / `.skip-link`；`App.tsx` 加「跳到主要内容」+ `<main id="main" tabIndex={-1}>`；`ui.tsx` 的 `Button` 默认 `type="button"`、`ErrorNote` 加 `role="alert"`、`Loading` 加 `role="status"`、`Table` 渲染 `caption` 与 `th scope="col"`；`inputClass` 与审批意见框把 `outline-none` 换成 `focus-visible:outline-2`（原来 Tab 过去看不出焦点在哪）。浏览器自检新增 **C6**：数"缺 caption 的表 / 缺 scope 的表头"，并 `focus()` 跳转链接确认 `activeElement` 是它 |
| S5-2 | 高密度列表 | 表头贴顶、行高压缩、数字右对齐且等宽（`tabular-nums`）；窄屏才允许横向滚动 | ✅ 2026-10-30。`Table` 加 `sticky` / `dense`，`Cell` 加 `align="right"`；**贴顶与横向滚动互斥**（`overflow-x:auto` 会成为 `sticky` 的滚动祖先），所以宽屏让表头贴视口、`max-lg:` 才开横向滚动，取舍写在组件注释里；**20 处表格全部补了 `caption`**（原来 18 处没有） |
| S5-3 | 数据可带走 | 列表显示「共 N 条」（用后端 `total`，不是当前页长度）；可导出 CSV（BOM + CRLF + 引号转义），有纯函数单测 | ✅ 2026-10-30。`lib/csv.ts`（`toCsv` / `downloadCsv`）+ `lib/csv.test.ts` 3 条；「我的采购申请」加「导出 CSV」（列：单号/标题/金额（元）/状态/加急/提交时间，文件名带日期）与「共 N 条」 |
| S5-4 | E2E 冒烟 | 一条命令在真浏览器里跑完"登录 → 建品类/供应商/预算 → 提交 → 审批 → 履约 → 付款 → 越权 403"主路径，失败可见 | ✅ 2026-10-30。**复用既有 `scripts/浏览器自检.mjs`（CDP 驱动真 Edge）并扩到 21 项**，不引入 Playwright：它已经在容器镜像上跑真后端、真登录、真提交，覆盖面与"再装一套浏览器"重复，而 Playwright 要多下载 ~100MB 浏览器并让 CI 变重（取舍见 `DECISIONS.md` 六·八）。它是 `回归验收.ps1` 第 10 步 |
| S5-5 | 性能基线 | 首屏 LCP / CLS / 导航计时可采集，有门槛与数字，写进文档 | ✅ 2026-10-30。自检在**第一次导航前**注入 `PerformanceObserver`（`largest-contentful-paint` / `layout-shift`，都要 `buffered: true` —— 装晚了拿到的是"没有数据"而不是"页面很快"），新增 **C7** 断言 `LCP < 2500ms`、`CLS < 0.25`；本机实测 `LCP=50ms CLS=0 DCL=8ms`（容器 + 本地回环，**是回归基线不是 SLA**） |

**验证**：`npx tsc --noEmit` 无输出；`npx vitest run` **31 passed**（4 文件，含 `csv.test.ts`）；`docker compose build web && up -d web` 后 `node scripts\浏览器自检.mjs` → **21 项 / 失败 0**（C6、C7 均 PASS）；`.\scripts\回归验收.ps1` 14 步退出码 0。

### 工程级之后 · 业务亮点 A · 供应商绩效与资质到期提醒（2026-10-31）

> **编号说明**：「阶段 6」已用于前端体验改造（2026-10-31 ~ 2026-11-03，见下一节），
> 所以本节**不占阶段编号**，用的是下文「阶段 6 候选」里的 **A** 选项。B（发票 OCR）仍未开工。
>
> 一条硬事实先写在这里：**`purchase_orders` 没有"约定交期"字段**。严格意义的"准时率"
> 需要"承诺到货日 vs 实际到货日"，库里只有"下单日 vs 收货日"。所以这一阶段给的是
> **平均 / P90 交付天数**与**超 30 天未收货订单数**，并在页面上明确写"不提供准时率" ——
> 把"下单到收货"叫成"准时"，是那种**不报错、只算错**的口径。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| S6A-1 | 绩效接口 | `GET /api/v1/suppliers/{supplier_id}/performance` 返回交付（平均/P90/超期未收）/ 验收（合格率）/ 价格（对同行报价偏离）三组数 + 订单下钻；采购/财务/管理员可读，申请人 **403**；未知供应商 **404**；有集成测试 | ✅ 2026-10-31。纯函数在 `backend/app/domain/supplier_performance.py`（`percentile` 最近秩、`delivery_days` 未收货返回 `None` 而不是 0、`acceptance_rate` 超收封顶 1.0、`price_deviation` 无同行返回 `None`）；仓库 `supplier_performance_repo.py` 一条 JOIN 取订单与收货、一条取数量、一条取同行报价；协调者 `supplier_performance.py` 的偏离度**按订单算再平均**（避免被一张大单绑架）。`tests/test_supplier_performance.py` 20 条单测 + `tests/test_api_supplier_performance.py` 3 条集成（真造部门/品类/供应商/同行/订单/收货/报价） |
| S6A-2 | 管理页 | `/admin/supplier-performance`：选供应商 → 六个数字 + 订单明细（点单号跳申请）；浏览器断言 +1 | ✅ 2026-10-31。`frontend/src/pages/admin/SupplierPerformance.tsx`；`Role` 门槛与接口一致（ADMIN/PROCUREMENT/FINANCE），菜单项对申请人**不显示**；`null` 一律显示"未上报/没有可比"而不是 0。浏览器自检新增 **C8**（页面可打开、有选择器、有绩效数字或空状态、菜单有入口、页面上没有把交付天数说成"准时率"） |
| S6A-3 | 到期提醒 | 列表与首页显示「30 天内到期 / 已过期」；沿用 M2 的"查询时过滤"，**不加定时任务** | ✅ 2026-10-31。`pages/SupplierList.tsx` 资质列加 `expiryBadge`（已过期 danger / ≤30 天 warning）；`pages/Home.tsx` 「概况」卡加一行"其中 N 家供应商资质将在 30 天内到期"；管理端 `admin/Suppliers.tsx` 早在 M2 已有同样的徽标。**刻意不做定时通知**：一次性查询就能得出的结论，加调度只会多一个会静默失败的部件 |
| S6A-4 | 口径与文档 | "没有准时率"的理由与替代指标写进 DECISIONS / RISKS；回归 14 步退出码 0 | ✅ 2026-10-31。`DECISIONS.md` 六·九五条；`RISKS.md` #15 记"交付天数 ≠ 准时率"；`Development progress.md` 记四问；`RUNBOOK.md` 与 `scripts/回归验收.ps1` 的浏览器项数 21→22 |

**验证**：`pytest tests/test_supplier_performance.py -m unit` 20 passed；`pytest tests/test_api_supplier_performance.py -m integration` 3 passed；`ruff check app tests scripts` 全绿、`mypy app` 118 files 0 问题；`npx tsc --noEmit` 无输出、`npx vitest run` 32 passed；`node scripts\浏览器自检.mjs` **22 项 / 失败 0**（C8 PASS）；`pwsh -File ./scripts/回归验收.ps1` 14 步退出码 0。

### 工程级之后 · 阶段 6 前端体验改造（2026-10-31 ~ 2026-11-03）

> 起因：页面"能点、能用"，但按主流网页的构成还差一层 —— 列表没有筛选/分页、
> 详情把 `form_data` 直接当 JSON 显示、全站时间按 UTC `slice`、破坏性操作直接用
> `window.confirm`。这一阶段只动前端；收尾时补了**两个只有后端能解决**的小缺口：
> 预算只能新增不能改、知识库失败文档没有重试入口。
>
> 收尾时还发现并修掉一个**既有缺陷**：上传失败时文档行跟着事务一起回滚，
> 管理页"显示失败原因 + 重试"根本无从下手（详见 6.7）。

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 6.1 | 共享底座 | 时间统一本地化（`lib/datetime.ts`，不再 `slice(0,16)` 截 UTC）；`Feedback.tsx`（Toast + 站内确认框取代 `window.*`）；`Pagination.tsx`；`ErrorBoundary.tsx`；`NotFound` + `path="*"` | ✅ 2026-10-31 |
| 6.2 | 页面重排 | `Home`（待办注意力条 + 最近申请 + 快捷入口 + 概况）、`RequestList`（搜索/筛选进 URL、分页、导出当前页）、`RequestDetail`（右栏概要卡 + 目录，`form_data` 渲染成字段）、`TaskList`/`TaskDetail`（分页 + 通过/驳回确认 + 人话错误）、`Fulfillment`（内联表单 + 确认 + toast）、`Chat`（停止、滚动跟随、Enter 发送、字数、`aria-live`）、管理页（`Categories` 空策略可编辑、`Budgets` 区分"接口失败/没配"、`Suppliers` 到期徽标）、`BudgetBoard`（使用率配色） | ✅ 2026-10-31 |
| 6.3 | 一致性与安全 | `Field` 支持 `aria-invalid/aria-describedby`；`faint` 对比度 2.66:1 → **4.8:1**；`lib/csv.ts` 防 Excel 公式注入；登出 `client.clear()` | ✅ 2026-10-31 |
| 6.4 | 新建申请两栏 | 左：基本信息/品类表单/明细；右：粘性「概要」（品类、行数、紧急程度、合计、保存/取消）；`--text-xs` 统一 13px 并覆盖全站 159 处 | ✅ 2026-10-31 |
| 6.5 | 浏览器与窄屏补跑 | 起服务后补跑此前"未验证"的两条：`浏览器自检` **22/22**、`窄屏自检` **20/20**（2026-11-03 实测；当时容器与服务均为当前代码） | ✅ 2026-11-03 |
| 6.6 | 预算总额可改（后端 + 页面） | `PATCH /api/v1/admin/budgets/{id}`：只改总额；`expected_version` 乐观锁（旧版本 **409**）；新总额低于**已预留 + 已花** → **422 `BUDGET_TOTAL_BELOW_USED`**（等于下限允许）。迁移 `f4b2c9d17e60` 加 `budgets.version`；页面行内编辑 + toast；单元 3 条 + 集成 1 条；浏览器 **C9**（1000 → 1200 → 1000） | ✅ 2026-11-03 |
| 6.7 | 知识库失败重试（后端 + 页面） | 上传改为**两阶段提交**：先落 `PENDING` 再切分/向量化，失败写回 `FAILED + failure_reason`（原先会整体回滚，失败记录根本不存在）；`POST /api/v1/admin/knowledge-docs/{id}/retry` 用已存原文重跑（`FAILED → PENDING` 条件更新认领，非 `FAILED` → 409）；页面在 `FAILED` 行给「重新处理」。集成 2 条；**真实故障复现**：停 Ollama → 上传 502 且列表 `FAILED` → 起 Ollama → 重试 200 `READY`（chunk_count=1）→ 再点 409 | ✅ 2026-11-03 |
| 6.8 | 收尾 | `pytest -m ""` **918 passed**；ruff + mypy 118 files 0 问题；tsc / vitest / build 通过；`浏览器自检` **23/23**（含 C9）；窄屏 20/20；14 步回归**退出码 0**（2026-11-03）；文档按事实同步（API 70/81、head `f4b2c9d17e60`） | ✅ 2026-11-03 |

**验证（2026-11-03 实跑）**：`pytest -m ""` **918 passed in 261.18s**；`ruff check app tests scripts`
全绿；`mypy app` 118 files 0 问题；`npx tsc --noEmit` 无输出；`npx vitest run` 32 passed；
`npm run build` 通过；`node scripts\浏览器自检.mjs` **23 项 / 失败 0**；`node scripts\窄屏自检.mjs` 20/20；
`pwsh -File ./scripts/回归验收.ps1` **14 步退出码 0**。

### 阶段 7 · 检索重排（rerank）（2026-11-03 完成）

> **为什么先不写 rerank 代码**：原 47 条评测里含**条款号 / 制度编号 / 书名号 / 精确 ID**
> 的问句是 **0 条**；`Recall@5 = 1.000`、`MRR = 0.943` 已接近天花板。
> 直接接重排大概率测出"指标不动"——阶段 3 已经踩过一次"语料到顶、测不出差异"。
> 所以 **7.1 先造出能分辨重排的评测集**，7.2 才动代码。
>
> **路线（2026-11-03 已定）**：先规则重排 v1（**零新依赖**）；只有规则证明到顶、
> 且候选池召回足够时，才在 7.3 决定是否接本地 cross-encoder。
> **编号**：阶段 7 = rerank；线上实例顺延为**阶段 8**。

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 7.1 | 评测集可分辨 | 新增 `identifier` 类 **20 条**（书名号 + 条款号 + 部分精确金额）；补 2 篇**正文除数字外逐字相同、只有标题地区不同**的干扰制度（`EVAL-special-east/south`，不涉及旧题主题）；报告新增 `Recall@20`（`--top-k 20` 候选池审计）、`top1_accuracy`、`identifier` 分桶；**基线 identifier `top1_accuracy` = 0.500 ≤ 0.8**；旧 47 条 MRR 保持 **0.943**；现有 GATES 一条不放宽（MRR 门禁只看旧 47 条，见下） | ✅ 2026-11-03 |
| 7.2 | 规则重排 v1（纯函数） | `domain/rerank.py`：特征为**完整标题 1.0 / 核心名 0.2 / 条款号 / 精确数量**，基础分是线性名次分；**只重排、不增删**，无信号回退 RRF 顺序，同输入同输出；接入 `_prepare` 的 `fused[:top_k × 4]` 后取前 `top_k`；**`min_score` / `strong_score` 语义不动**（两者都取 max/any）；单测 9 条覆盖边界。**数字特征只在标题或条款命中时才加分**（见负结果） | ✅ 2026-11-03 |
| 7.3 | 模型重排（决策门，未进入） | 7.2 后 identifier Top-1 = **0.950**（67 条口径；扩到 101 条后为 **1.000**，> 0.8）且候选池 `Recall@20 = 1.000`，不满足"规则到顶"的条件。**不引 cross-encoder / 不新增依赖**；等真实问句里出现批量"标题与条款号都不在问句里"的样本时再评估（写进 [DECISIONS.md](DECISIONS.md) 六·十） | ⏭️ 不进入 |
| 7.4 | 门禁、回归与文档 | `knowledge_eval.py` 加 `--top-k`、`top1_accuracy`、`identifier` 分桶与 `--compare` 新指标；**没有加运行时 `--rerank off` 开关**（A/B 用保存的基线 JSON 对比，避免多一个生产开关）；14 步回归退出码 0；负结果写进 [docs/AI-评测baseline.md](docs/AI-评测baseline.md)；PROGRESS / NOW / DECISIONS / RISKS / AI 差距分析同步 | ✅ 2026-11-03 |

**A/B（当时 67 条、同一 embedding、同一语料；扩展后的 101 条见下面 7.1 扩展）**：

| 指标 | 重排前 | 重排后 | 变化 |
| --- | --- | --- | --- |
| Recall@5 | 1.000 | 1.000 | 持平 |
| 全量 MRR | 0.862 | **0.954** | **+0.092** |
| NDCG@5 | 0.897 | **0.966** | +0.069 |
| Top-1 准确率 | 0.759 | **0.914** | +0.155 |
| **identifier Top-1** | **0.500** | **0.950** | **+0.450** |
| **identifier MRR** | **0.708** | **0.975** | **+0.267** |
| 旧 47 条 MRR（门禁口径） | 0.943 | **0.943** | **持平** |
| 引用支撑率 / 回答成功率 | 1.000 / 0.983 | 1.000 / 0.983 | 持平 |

**负结果（值得留）**：数字特征独立加分时，在 C-08（"服务类采购十万元可以采用什么方式"）
把干扰项顶到第 1 名 —— 正确答案写的是区间"五万至三十万"，而干扰制度里恰好有"十万元"。
改成"标题或条款命中才承认数字"后，旧 47 条 MRR 回到 0.943。数字是证据，但不是独立证据。

**门禁口径**：`mrr >= 0.90` 继续只看**旧 47 条**（`retrieval.legacy`）。新增的 identifier
是刻意加难的分桶，混进同一个分母会把"评测集变难"误判成"检索退化"；它的门槛等重排后单独定。
这不是放松旧门槛（旧 47 条仍 ≥ 0.90）；完整数字见 [AI baseline](docs/AI-评测baseline.md) 阶段 7。

**7.1 扩展（2026-11-05）：复杂查询分桶**。identifier 只能证明“标题/条款号在问句里时规则有效”，
不能证明复杂查询。补 **2 篇 700+ 字长制度 + 34 条复杂用例**，评测集到 **12 篇 / 101 条**：

| 分桶 | 条数 | Top-1 | MRR | Recall@5 |
| --- | --- | --- | --- | --- |
| `multi_hop` | 6 | 1.000 | 1.000 | 1.000 |
| `comparison` | 5 | 1.000 | 1.000 | 1.000 |
| `aggregation` | 5 | 1.000 | 1.000 | 1.000 |
| `no_identifier` | 6 | 1.000 | 1.000 | 1.000 |
| `follow_up`（多轮） | 5 | **0.200** | **0.450** | **0.800** |
| `long_doc` | 7 | **0.714** | **0.857** | **1.000** |
| **复杂合计** | **34** | **0.824** | **0.890** | **0.971** |

**两条真问题**：① **多轮追问 0.200** —— 检索只拿“第三条呢”去嵌入，不知道是哪份制度/哪一条；
② **长文档 0.714** —— 两片同标题，重排的标题特征区分不了“哪一片”，是片段级排序问题。
前者要“会话上下文进入检索/查询改写”，后者要“片段级标识/切分”，**都不是接 cross-encoder 能修的**。
**长文档放独立 `EVALX-` 池**：不隔离时旧 47 条 MRR 从 0.943 掉到 0.904（语料变难被误读成退化）。
答案正确性 `must_contain` 只在 `--use-chat-model` 时统计，默认本地抽取式兜底一律 `n/a`（不算答案）。

**验证（2026-11-06 实跑）**：`pytest -m ""` **940 passed in 368.66s**（新增 query_rewrite 单测 11 条）；
ruff + mypy **120 files 0 问题**；tsc / vitest / build 通过；浏览器 **23/23**；窄屏 20/20；
`knowledge_eval.py --gate` 通过（**106 条**；旧 47 MRR **0.943**、identifier Top-1 **0.950**、
复杂分桶 Top-1 **0.923**、`follow_up` Top-1 **1.000**）；14 步回归**退出码 0**。
集成档通过。

**不做什么**：不做多路召回改造、不做查询改写、不把融合分当阈值、不引云端 rerank；
`Precision@5 = 0.200` 不是这个阶段的靶子（5 条里只有 1 条相关时上限就是 0.2）。

### 阶段 8 · 多轮上下文检索（2026-11-06 完成）

> 起因：阶段 7.1 扩的复杂分桶里，`follow_up` 只有 **Top-1 0.200**：
> 第二轮“第三条呢”只被当成一句新问题去嵌入，既不知道是哪份制度，也不知道指哪一条。
> 会话历史本来就在 `chat_messages` 里（`sources` 是回答当时的不可变快照），只是检索没用它。

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 8.1 | 取最小上下文 | `_rewrite_context(session_id)` 取上一轮问题 + 上一轮 assistant 的 `doc_title`（最多 3 个）；无历史/拒答无 sources → `None`；**不跨会话、不跨用户** | ✅ 2026-11-06 |
| 8.2 | 纯函数改写器 | `domain/query_rewrite.py`：条款追问补制度名、条件追问补制度名、代词追问拼上一轮问题；**明确标题 / 换话题 / 业务数据追问 / 无上下文 → 原样返回**；确定性、长度上限 500；单测 11 条 | ✅ 2026-11-06 |
| 8.3 | 只改检索 query | `_prepare` 在**写当前问题之前**取上下文；`retrieval_question` 只用于嵌入/词面/重排；**落库、Prompt、Agent、前端仍用原 question**；改写不改变 `min_score`/`strong_score` 语义 | ✅ 2026-11-06 |
| 8.4 | 评测与 A/B | `follow_up` 从 5 条扩到 **10 条**（条款/条件/业务数据/换话题/无来源）；改写后 **Top-1 1.000 / MRR 1.000 / Recall@5 1.000**（改写前 0.200 / 0.450 / 0.800）；旧 47 MRR **0.943 不降**；identifier 0.950；其他复杂分桶不降 | ✅ 2026-11-06 |
| 8.5 | 门禁与文档 | `GATES` 加 `follow_up_top1 ≥ 0.70`（实测 1.000，留余量）；106 条门禁通过；14 步回归退出码 0；负结果/边界写进 [AI baseline](docs/AI-评测baseline.md) 阶段 8 | ✅ 2026-11-06 |

**改写规则（重点在“不改”）**：条款/条件追问补上一轮制度标题；代词追问把上一轮问题拼进来；
**问句已点名制度、出现别的主题词、或问的是业务数据（“那第 2 张单子呢”）→ 原样返回**。
“业务数据追问”刻意留给已有的 Agent 短期记忆 —— 硬套制度标题会把问题带偏。

**A/B（106 条、同一 embedding）**：

| 指标 | 改写前 | 改写后 | 变化 |
| --- | --- | --- | --- |
| `follow_up` Top-1 | 0.200（5 条） | **1.000（10 条）** | **+0.800** |
| `follow_up` MRR | 0.450 | **1.000** | +0.550 |
| 旧 47 条 MRR（门禁） | 0.943 | **0.943** | 持平 |
| 复杂分桶合计 Top-1 / MRR | 0.824 / 0.890（34 条） | **0.923 / 0.962（39 条）** | 提升主要来自 follow_up；条数不同 |
| 全量 MRR / Top-1 | 0.936 / 0.891（101 条） | **0.957 / 0.918（106 条）** | 分母不同，仅供参考 |

**边界**：规则改写只处理“上一轮明确、当前句有指代/条款/条件”的追问；
换了话题或问业务数据时不动；答案生成仍用原问题，因此不会把改写句展示给用户。
`long_doc` 的 0.714 仍在，属于阶段 9，不是这个阶段能修的。

### 阶段 9 · 长文档片段级排序（2026-11-06 完成）

> 起因：`long_doc` 7 条 Top-1 **0.714**。但先别急着调 rerank——诊断发现
> **LD-06 是评测口径假失败**：`CHUNK_OVERLAP=100`，同一个 marker 同时落在两片里，
> `resolve_markers` 用 `setdefault` 只记第一片；Top-1 命中的另一片其实也含该条。
> 真正排错的只有 **LD-05**（“安全培训频率”，正确片第 2）。

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 9.1 | 修 marker 多片口径 | `resolve_markers` 返回 `marker → 所有包含它的 chunk id`；评测 `relevant` 取并集；修完 7 条 **0.714 → 0.857**（LD-06 不再误判） | ✅ 2026-11-06 |
| 9.2 | 补长文档样本 | 新增 1 篇 763 字《实验室危险废物管理办法》+ 4 条 `long_doc`（共 **3 篇 / 11 条**），避免“修完口径只剩 1 条真失败”的过拟合 | ✅ 2026-11-06 |
| 9.3 | 诊断真失败 | LD-05：错误片是“进入实验室须安全培训”的泛化条款，正确片才是“每年至少一次”；没有能同时不误伤其他用例的通用特征，**不为 1 条样本调权重** | ✅ 2026-11-06 |
| 9.4 | 门禁与回归 | `long_doc` 11 条 **Top-1 0.909 / MRR 0.955 / Recall@5 1.000**；加 `long_doc_top1 ≥ 0.70`；旧 47 MRR **0.943**、identifier 0.950、follow_up 1.000、其他分桶不降；110 条门禁通过 | ✅ 2026-11-06 |
| 9.5 | 文档 | AI baseline 阶段 9、RISKS #17 关闭、DECISIONS 六·十二、NOW / 面试口径同步 | ✅ 2026-11-06 |

**验证（2026-11-06 实跑）**：`pytest -m ""` **940 passed in 223.52s**；ruff + mypy **120 files**；
tsc / vitest / build 通过；浏览器 **23/23**；窄屏 20/20；110 条门禁通过；14 步回归**退出码 0**。

**另一个评测坑（阶段 9 发现）**：`source_key_prefix` 隔离语料时，HNSW 的 `doc_id` 过滤
在 ANN 取 top-k **之后**才生效；EVALX 的 25 个片段会挤占 EVAL- 的候选，旧 47 MRR 实测
从 **0.943 掉到 0.873**（`VACUUM` 后仍不恢复）。带前缀的检索改为**精确扫描**后恢复 **0.943**；
生产正常检索不带前缀，仍走 HNSW。

**结论**：阶段 9 的主要产出不是“把 0.714 调到 0.8”，而是**发现 0.714 里混了评测假失败**，
以及**过滤 HNSW 的近似召回不足**。修正口径后先到 0.857，补 4 条新用例后 **0.909**。
剩下的 LD-05 是真实的片段级语义差距，但只有 1 条，**不据此改 rerank 权重**；
等真实语料出现同类批量样本再考虑片段级特征（条款区间/相邻片）。

### 阶段 11 · Prompt 版本化 / A-B（2026-11-06 完成）

> 目标：把两个 system prompt 从“常量”变成**有版本、可回滚、可对比**的资产；
> 先在评测集上离线 A/B，**V2 胜出前默认仍走 V1**，不做线上随机分流。

| # | 事项 | 验收项（可复核） | 状态 |
| --- | --- | --- | --- |
| 11.1 | Prompt 注册表 | 新增 `PromptSpec(id, version, text, sha256)`；`grounded_answer` 与 `agent` 各 V1/V2；V1 文本与当前完全一致；V2 重点收紧 `[n]` 引用格式、回答结构、拒答一致性 | ✅ 2026-11-06 |
| 11.2 | 版本落库 | `chat_messages` / `agent_runs` 增加 nullable `prompt_version`（迁移 `c1f2a3b4d5e6`）；旧数据为 NULL，不改变现有行为；集成测试断言 assistant 消息为 `v1` | ✅ 2026-11-06 |
| 11.3 | 选择与回滚 | 评测 `--prompt-version v1/v2`；生产默认 V1，**不做随机分流**；回滚 = 改默认常量，不删数据 | ✅ 2026-11-06 |
| 11.4 | 离线 A/B | 28 条分层用例、`--use-chat-model`、同模型同温度：V1 支撑率 **0.934**、引用完整性问题 **3**、关键事实 **0.800**；V2 支撑率 **0.792**、问题 **4**、关键事实 **0.800** → **V2 不优，拒绝**；m11 引用格式留阶段 12 | ✅ 2026-11-06（负结果） |
| 11.5 | 门禁与文档 | 默认仍 V1；V2 只保留为可选版本；**945 tests** / 110 条门禁 / 14 步回归 | ✅ 2026-11-06 |

**A/B 结论**：V2 的“强制编号/分点”让支撑率从 0.934 掉到 0.792、引用问题从 3 增到 4，
因此**不切默认**；V1 仍是生产默认。28 条是分层子集，不是全量 110 条，足以否决 V2，
但不足以证明“V2 一定更差”；要更细的置信区间，后续可扩样本重跑。

**证据**：`backend/app/domain/prompts.py`；`backend/tests/test_prompts.py`（5 条）；
`baseline-2026-11-06-prompt-v1.json` / `-v2.json`；`chat_messages.prompt_version` 集成断言。

**验证（2026-11-06 实跑）**：`pytest -m ""` **945 passed in 458.05s**；ruff + mypy **121 files**；
tsc / vitest / build 通过；浏览器 **23/23**；m11 **6/6**；窄屏 20/20；110 条门禁通过；
14 步回归**退出码 0**。

### 阶段 12 · 小债清理（2026-11-09 完成；12.4 人工按用户决定暂缓，CDP 辅助已做）

> 只做“有证据、能收口”的小债；需要产品决策的先给选项，不擅自改。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| 12.1 | m11 引用格式偶发 | 后端 `normalize_citation_markers` + 前端 `normalizeCitationText`：能唯一映射到来源的文件编号归一成 `[n]`；m11 连跑 **3 次 6/6** | ✅ 2026-11-06 |
| 12.2 | LD-05 长文档残留 | 补 3 条同类“频率”用例；`long_doc` 14 条 Top-1 **0.929** / MRR **0.964**，LD-05 仍是唯一条排第 2 → **单例，不调权重** | ✅ 2026-11-06 |
| 12.3 | 演示账号残留 | **选 B：不纳入** `requester` 清理口径，保留演示历史；清理脚本不变。代价：会话会累积，演示前手动 `--scope all` 或单独清理 | ✅ 2026-11-09（B） |
| 12.4 | 焦点环覆盖 | 人工逐个 Tab 走查按用户决定**暂缓**；CDP 辅助检查已完成：11 页 / **202 个可达控件**，`:focus-visible` 与 outline/box-shadow 指示 **202/202**，无指示 **0**。报告在 [docs/焦点环CDP辅助检查-2026-11-09.md](docs/焦点环CDP辅助检查-2026-11-09.md) | ⏸️ 人工暂缓 / CDP ✅ |
| 12.5 | 口径复核 | 交付天数“只作相对比较”文案、带前缀精确扫描的多租户边界写进文档 | ✅ 2026-11-06 |

**估算**：1 天。**顺序**：12 →（服务器到位后）10 → B。
**阶段状态**：12.1/12.2/12.3/12.5 完成；12.4 人工按用户决定暂缓，CDP 辅助检查已做。
**边界**：CDP 只能证明“有计算样式指示”，不能证明“人眼一定看得见”；未覆盖折叠面板/弹窗/需具体单据 ID 的页面。

**验证（2026-11-06 实跑）**：`pytest -m ""` **948 passed in 403.68s**；ruff + mypy **121 files**；
tsc / vitest / build 通过；浏览器 **23/23**；m11 **6/6**；窄屏 20/20；113 条门禁通过；
14 步回归**退出码 0**。

### 批次 A · 可演示底座（2026-11-09 完成）

> 不占用阶段 10 编号；A1 解决“页面没数据可演示”，A2 解决“管理动作没留痕”，A3 解决“错误制度不能下架”。

| # | 事项 | 验收项 | 状态 |
| --- | --- | --- | --- |
| A1 | 端到端演示数据 | [`seed_demo.py`](backend/scripts/seed_demo.py) / [`seed-demo.ps1`](scripts/seed-demo.ps1)：`DEMO-` 前缀、独立演示部门/品类/供应商/账号；12 条覆盖 `DRAFT` / 两级 `IN_APPROVAL` / `REJECTED` / `WITHDRAWN` / `SOURCING` / `ORDERED` / `RECEIVED` / `INVOICED` / `PAID` / `CLOSED` / 退款；走真实 HTTP 用例，预算/审批链/三单匹配自洽；重复跑跳过，`--reset` / `--purge` 只动 `DEMO-` | ✅ 2026-11-09 |
| A2 | 管理动作审计 | `audit_logs`（只追加、无 update/delete）+ `AuditTrail` + `/api/v1/admin/audit` + `/admin/audit`；覆盖预算创建/改总额、审批策略、供应商创建/停用、品类/部门创建、建号；before/after 白名单，**建号不记口令**；与业务同事务，审计失败则动作回滚 | ✅ 2026-11-09 |
| A2 验证 | 审计测试 | `tests/test_api_audit.py`：3 条（品类创建+策略修改的 before/after、建号不含口令、非管理员 401）；测试账号清理会连带清审计行 | ✅ 2026-11-09 |
| A1 验证 | 演示数据 | 本地实跑：12 条 `DEMO-` 申请 / 10 个状态 / 21 条报价 / 6 张订单 / 4 张发票 / 3 张付款；`--purge` 后 6 项 DEMO- 主数据全部为 0 | ✅ 2026-11-09 |
| A3 | 知识库停用/恢复 | `knowledge_docs.active / archive_reason / archived_at`（迁移 `b3e8f1a6c9d2`）；`POST /admin/knowledge-docs/{id}/archive`（原因必填）+ `/restore`；停用版本不参与检索、保留原文/片段；停用最高版本时较低版本自动回到检索；`KNOWLEDGE_DOC_ARCHIVE/RESTORE` 审计；`retry_doc` 拒绝已停用文档 | ✅ 2026-11-09 |
| A3 验证 | 知识库生命周期测试 | `test_archived_version_leaves_retrieval_and_restore_brings_it_back`：停用后 `current_doc_ids` 不含它、列表 `active=false`、审计 1 条、重复停用 409、恢复后重新参与检索；知识库集成测试 **30 passed** | ✅ 2026-11-09 |

**验证（2026-11-09 实跑）**：`pytest -m ""` **952 passed in 222.12s**；ruff + mypy **124 files**；
tsc / vitest / build 通过；浏览器 **25/25**（新增 C10 审计页、C11 知识库停用入口）；m11 **6/6**；窄屏 20/20；113 条门禁通过；
14 步回归**退出码 0**。

### 工程级之后 · 阶段 6 候选（未开工）

> **阶段 6 已用于前端体验改造并已完成**（2026-11-03，见上文）；**阶段 7 = rerank**、
> **阶段 8 = 多轮上下文**、**阶段 9 = 长文档片段级**、**阶段 10 = 线上实例（等外部）**、
> **阶段 11 = Prompt A/B**、**阶段 12 = 小债清理**。
> 下面的候选没有占用阶段编号。

> **A** 供应商绩效与资质到期提醒：**已落地**（2026-10-31，见上文；不占阶段编号）。
> **B** 发票 OCR（要新依赖 + 外部服务，与"本机能跑通、不依赖云"的约束有冲突，需先确认）：未开工。


## M0–M9 摘要（明细见归档）

| 阶段 | 验收要点（**当时的实测**） |
| --- | --- |
| **M0** | 容器起来、`psql` 能连（PostgreSQL 16.15 / pgvector 0.8.6）；三个健康检查通；前后端都在跑；三份设计产物齐（ER 图 / 业务规则 / 金额-审批链对照表） |
| **M1** | 供应商走通 表→ORM→仓库→协调者→路由→页面；**重复 `code` → 409** 且错误体统一；**重启后端数据还在**；`alembic upgrade head` 可重复执行 |
| **M2** | 四类主数据 + 三层校验前两层；七种 422（`role: "BOSS"` / 漏 `_fen` / 无零阈值兜底 / 浮点阈值 / `order` 重复 / 死步骤）；**界面元、库里分**（`1000` 元 → `100000` 分） |
| **M3** | 8 角色都能登录、密码错 401；`REQUESTER` 调管理接口 **403**；改 Cookie → 401；**连错 5 次第 6 次 429**；冻结账号旧令牌立即失效；refresh Cookie 的 `Path` 限定；库里无原始口令 |
| **M4** | 设计令牌集中在 `index.css` 的 `@theme`；页面里**写死色号 0 处**；侧边栏账号与 `/auth/me` 一致；已登录打开 `/login` 跳回目标页 |
| **M5** | 草稿/明细/`amount_total` 由后端重算；旧 `version` → **409**；同键重放只产生一条；**并发同键恰好一个 200 一个 409**；空明细 422；撤回后不能再提交。补上 M3 挂账的两条：换 id 取别人申请 → **404**、部门经理看不到别部门 |
| **M6** | 四档金额 → **1/2/4/5 个任务**；越级 403 且任务仍 `PENDING`；**并发通过同级的两个会签任务只推进一级**；两人同任务 `[200, 409]`；驳回 → `REJECTED` + 时间线；待办**一次 JOIN**（SELECT ≤ 4，N+1 会是 7+）；改策略不改代码；历史申请仍能复现当时策略（`policy_snapshot`）；缺人 → 422 并点名哪一级；`ALL` 会签 / `SINGLE` 或签都验过 |
| **M7** | 总额 1000 元并发提交两笔 800 → `[200, 422]` 且失败那笔**整体回滚**；驳回/撤回各释放一次；重放不产生第二条 `RESERVE`；**1000 元预留、900 元实付 → `SPENT +900`、预留归零、三类流水相加为 0**；并发用例**连跑 20/20** |
| **M8** | 回归入口固定 11 步（当时）退出码 0；M0–M7 **历史验收全量复跑**；**三条"静默失败"约束各撞一次**（空审批链 422 / 差额显式释放 / 权限进 `WHERE` 得 404）；跨阶段接缝 4 条；**测试污染物零残留** |
| **M9** | 附件六步校验 9/9（含 11 MB 422、改名 exe 422、假 PNG 422、20000×20000 压缩炸弹 422）；**越权下载 403**；直连 `/uploads/` 404；下载带 `attachment` + `nosniff`；时间线正序且附件事件**不改状态**。另修一个**真实越权面**（见下） |

### M9 期间修掉的真实越权面（**值得单独记住**）

`DEPT_MANAGER` / `DEPT_HEAD` 是**部门级角色**，建链时引擎按部门挑人，
但**"办的时候"只校验角色名** —— 财务部的部门负责人能看到、也能批掉行政部那张单子的「部门负责人」那一级。

**它平时不现形，只因为开发库里恰好没有"另一个部门停在同一级"的单子**
（可见性依赖数据巧合，而不是任何一道防线）。修法：`list_todo` 与 `_assert_can_act`
都补上部门范围，复用 `resolve_request_scope`；**会签那一支刻意不加**（候选人本来就是按部门挑的）。
全量 `pytest` 313 → **316 passed**。

## M10 · 履约链 ✅ 四个子阶段全部完成（2026-10-05 后端 / 10-06 前端）

| 子阶段 | 主单状态迁移 | 关键不变量 | 验收要点 |
| --- | --- | --- | --- |
| **8.1 询价与定标** | `SOURCING → AWARDED` | ≥3 家有效报价（超比价线时）；成交单价 = 选中报价原值 | 只有 2 家且超线 → **422** 且提示"还差 1 家"、**不留半截状态**；补到 3 家成功；比价线**两侧都测**（`THRESHOLD − 1` 分就回到不要求）；过期报价与停用供应商**不算家数** |
| **8.2 订单与收货** | `AWARDED → ORDERED → RECEIVED` | 订单金额 = Σ(成交单价 × 数量)，**由后端重算**；收齐才收货 | 超收 → **422** 且不留半截状态；全收齐 → 主单 `RECEIVED`；**订单金额 ≠ 申请金额是正常的**（询价压价，实测申请 330 元 → 订单 240 元），差额由 M7 的"显式释放"处理 |
| **8.3 发票与匹配** | `RECEIVED → INVOICED` | 有效发票**求和**参与匹配；作废票不参与且号可复用 | 两张各 120 元正好等于订单 240 → `passed`（挡住"拿第一张去比"）；超容差列出 `expected`/`actual` 与人话；预检**只读**（连跑 3 次版本与事件数不变）；作废后同号可重登、全部作废报 `NO_INVOICE` |
| **8.4 付款与归档** | `INVOICED → PAID → CLOSED` | 条件更新抢付款权；**差额显式释放**；`SPEND` + `RELEASE` 两笔流水 | 未收货就创建付款单 → **409**；超容差 → 422 且不留半截状态；**两人同时付款 `[200, 409]`**（`asyncio.gather` + **不同幂等键**）；`amount_spent` 只增加一次；全链路走通到 `CLOSED` |

**状态机至此闭环**：12 个状态、每个都有真实代码会走到，`PARTIALLY_RECEIVED` 始终不在其中。

**8.4 的顺序是并发正确性的全部**：

```
① 主单 = INVOICED        ② 三单匹配（不过 → 422 + 问题列表）
③ 条件更新 PENDING → PAID（rowcount != 1 → 409）  ← **必须在 ④ 之前**
④ settle：SPEND(实付) + RELEASE(预留 − 实付)      ← 两笔流水都必须写
⑤ 主单 → PAID   ⑥ 写事件（含实付与释放差额）   ⑦ commit
```

**③ 必须在 ④ 之前**：先抢到付款权的那一方才去动预算，抢输的一方在动钱之前就退出。

**M10 前端（履约工作台）**：一页串起"询价定标 → 下单收货 → 收票匹配 → 付款归档"，
`m6-页面实测.mjs` 42 → **51 项**（真实浏览器走完整条链，含账目核对）。
顺带修掉一个**后端真 bug**：`fully_received` 原按"当前主单状态是不是 `RECEIVED`"判定，
而收齐之后主单会继续往前走（收票 → `INVOICED`）→ 订单详情页**突然说"没收齐"**。
正确判据是"这张申请有没有收货单"。

## M11 · AI 制度助手 ✅（2026-10-06）

**顺序：先知识库 → 再检索 → 最后才是模型。** 计划里那句话是这一阶段的提纲：
"很多人一上手就『接个大模型』，结果做出一个会编造制度条文的玩具。"

| 验收项 | 实测 |
| --- | --- |
| 上传 → 切分结果可见 | ✅ `knowledge_chunks` 里片段齐全，**每片的 `[start,end)` 能取回原文**；管理页可展开看 |
| 问文档里有的问题 → 带出处 | ✅ 回答含 `[1]`，`citation_problems == []` |
| **问文档里没有的 → 拒答** | ✅ 「制度中没有找到相关规定。」，`used_model=false`，reason 含"未调用模型" |
| 流式逐段出现 | ✅ 事件序 `meta → delta… → done`，**首事件必为 `meta`** |
| **引用不存在编号 → 校验发现** | ✅ 用"故意引用 `[9]`"的假模型构造，校验报出且**问题落库** |
| **第 2 版生效 → 只命中第 2 版** | ✅ 命中版本集合 `{2}`；未来版本不出现 |
| 未调用模型在界面与库里都看得见 | ✅ 页面徽标 + 库里的 `used_model` / `reason` |

**三处关键取舍**：① 向量维度是"必须一起改的两个数字"（列定义与 `VECTOR_DIM` 一致）；
② 检索永远返回 top-k，所以"没有依据"**必须由阈值判定**；③ `chat_sources` 不单独建表
（用 JSONB 存不可变快照，代价是**不能按来源反查**）。

## M11+ · AI 模块增强 ✅（2026-10-14）

**把 AI 模块从"能跑"推到"能衡量、能回归"。** 评测方法与全部数字见
[docs/AI-评测baseline.md](docs/AI-评测baseline.md)。

| # | 内容 | 关键交付 |
| --- | --- | --- |
| 1 | **27 条 Golden QA + 分层指标**（当时口径；阶段 3 已扩到 8 篇 / 47 条） | `scripts/eval/knowledge_eval_cases.json`（**定位标记法**：改切分不用改评测集）、`domain/retrieval_metrics.py`（Recall/Precision/MRR/NDCG） |
| 2 | **质量门禁进回归入口** | `knowledge_eval.py --gate`，门槛写死在 `GATES`，接进 `回归验收.ps1` 第 13 步 |
| 3 | **引用支撑性校验**（第二层 / Faithfulness） | `domain/citation_support.py`：数字不支撑 / 否定翻转（**作用域匹配**）/ 引用错位；`support_rate` 落库 |
| 4 | **延迟与成本可观测** | 迁移加 5 列（两段延迟 + token + 成本微元 `BIGINT`）；`domain/cost.py`、`model_pricing.py` |
| 5 | **token 配额限流** | `infrastructure/token_quota.py`（按 **token** 不按请求数），两个问答接口都过，429 带原因 |
| 6 | **真语义 embedding** | `EmbeddingPort` + `OllamaEmbedding` + 维度注册表；向量列 256 → 512 |

**验收逐条对账**：门禁能红（用注入的假指标验过 6 种情况）；两层引用校验都生效；
`retrieval_ms` / `model_ms` 落库且非 `None`；成本口径分开断言（拿不到用量 `NULL`、本地模型 `0`）；
限流真的会 429 且**被限流的输入会还给用户**。

### 真 embedding 前后的实测对比（27 条 Golden QA）

| | 哈希 @ 0.15 | **真 embedding @ 0.50** |
| --- | --- | --- |
| Recall@5 | 1.000 | 1.000 |
| MRR | 0.879 | **0.93~0.96** |
| NDCG@5 | 0.910 | **0.95~0.97** |
| 实际回答成功率 | 0.864 | **1.000** |
| 能答却被拒答 | 3 条 | **0 条** |
| 无答案被正确拦住 | 3/5 | 3/5 |

**最重要的一条**：`min_score` 是"要不要回答"的唯一判据，而它的**量纲由 embedding 决定** ——
**换模型必须重新标定阈值**。哈希时代的问题是"该答的不答"；
**只换模型不动阈值**会走到反面"不该答的全答了"（5 条无答案问题全部越过 0.15）。
两类分数**仍有重叠**（无答案最高 0.6533 > 能答最低 0.5228），所以"0 误拒 + 5/5 拦住"的阈值不存在。

## M12+ · Function Calling 与最小 ReAct ✅（2026-10-14）

**这是 JD 里权重最高、之前却完全空白的一项**（"AI 实习生"与"RAG 实习生"的分界线）。
做完之后，Agent 能以**调用者的身份**去查真实业务数据，而权限、幂等、审计全部复用既有那套。

| # | 内容 | 关键交付 |
| --- | --- | --- |
| 1 | **工具声明 + 参数校验**（纯函数） | `domain/tooling.py`：JSON Schema 子集校验。**未知参数一律拒绝**（注入载体）、**`bool` 不算整数**（Python 经典静默放行）、上界防"拖整张表" |
| 2 | **工具注册表** | `application/tools.py`：4 个工具（列申请 / 按单号查申请 / 列待办 / **建草稿**）。返回给模型的数据**不含内部 UUID** |
| 3 | **权限继承（不新增概念）** | 工具以 `Principal` 身份走**与 HTTP 接口同一批用例**；参数里**没有**"以谁的身份"这种字段 |
| 4 | **协议改造** | `ChatModelPort` 加 `stream_turn` + `ToolCall` / `ChatMessage` / `TurnResult`；工具回合走 Ollama 原生 `/api/chat` |
| 5 | **最小 ReAct 循环** | `application/agent.py`：想→调工具→看结果→回答。**三条护栏**：轮次上限 4、总耗时 180 秒、连续失败 3 次 |

**写工具两段式**：`create_purchase_draft` 标 `mutating=True`，第一次调用**只校验、不落库**，
返回绑定"谁 + 要做什么"的确认令牌；**人确认之后**才真正执行
（`POST /api/v1/chat/confirm-draft`）。确认时**必须原样回传内容**并逐字比对 ——
因为令牌是 `uuid5(actor+标题+品类+备注)`、**可被推算**。

**验收逐条对账**：

- [x] 工具参数校验：**27 条**纯函数测试
- [x] **身份不能被参数指定**：测试断言工具收到的是调用者的 `actor_id` / `roles` / `department_id`
- [x] 三条护栏**确定性可测**（12 条 Agent 测试，用假模型造出每一种失控）
- [x] **真模型 tool calling 可用**：Qwen2.5-3B 返回结构化 `tool_calls`（实测）
- [x] **端到端**：问"我提过哪些采购申请" → 模型调工具 → 答出 3 张真实单子（含金额、状态、时间）
- [x] 写工具不落库；**确认后建单、重复确认只建一张**（集成测试断言库里真的只有一张）
- [x] **审计不说谎**：`used_model=True`、`support_details` 里落 `kind=agent` 与轨迹
- [x] **前端渲染 Agent 步骤**：`step` 事件已能显示；SSE 纯逻辑抽出并加 **14 条单测**
- [x] **回归**：14 步退出码 0、pytest **680 passed**、探针 **21/21**

## 换对话模型 7B ✅（2026-10-15）

**这是 `NOW.md` 里排第一的瓶颈**：3B 会把真实数据查回来，却只答 11 个字
「我查到了一些采购申请。」—— 工具链全对，价值被模型吃掉。

| # | 内容 | 关键交付 |
| --- | --- | --- |
| 1 | **换源**：`ollama pull` 走不通 → ModelScope 下 GGUF | 实测吞吐：registry **50–210 KB/s**（4 次拉取全失败）／ModelScope 官方分片 **~850 KB/s**／ModelScope 单文件（bartowski）**196 KB/s**（4.36 GB 要 6.5 h） |
| 2 | **合并分片**（Ollama 不支持多文件 GGUF） | `backend/scripts/merge_gguf.py` 重写为**按张量表搬数据**（见下） |
| 3 | **导入** | `scripts/导入GGUF.ps1` → `ollama create`，`num_ctx 8192` |
| 4 | **切换并验证** | `backend/.env` 改 `KNOWLEDGE_LLM_MODEL`、重启后端、实测 |

**实测对比（同一批问题，同一套种子制度）**：

| 问题 | 3B | 7B |
| --- | --- | --- |
| 我提过哪些采购申请？ | ❌ 11 个字「我查到了一些采购申请。」 | ✅ **单号 + 金额 + 状态**（3 条齐全） |
| 供应商评价多久开展一次？ | ✅ 但只答一句话 | ✅ 并附片段出处 |
| 廉洁从业禁止哪些行为？ | 🟡 时对时空 | ✅ 四条齐全 |
| 年假有多少天？（无答案） | ✅ 拒答 | ✅ 拒答（不再贴误导提示） |

**合并算法第一版是错的，根因值得记**：以为"分片 = 一个文件被切两半"，按字节拼接。
实测 Ollama 报 `tensor 'output_norm.weight' not found`。诊断真实布局后确认：

    片1：张量 280 个，**自带一张表**，offset 相对本片数据区
    片2：张量  59 个，**也自带一张表**，offset 也相对本片数据区
    两片张量名**交集为 0**（280 + 59 = 339 = 末片声明的累计数）

**分片不是字节切分，而是"按张量分桶"**。第一版把片2 的**表**当成数据写了进去，
于是那 59 个张量压根没被声明。正确算法：合并两张表、按 `ggml_type` 算每条张量字节数、
从它本片的位置搬到新偏移，最后复核"每条张量的声明范围都在文件内"。

> 顺带修掉的两个**假问题**（都在 7B 上暴露出来）：
> ① 业务数据回答末尾被贴「来源校验未通过，请以制度原文为准」——
>    判据用的是"这次调没调工具"，而 Agent **答对了也可能没调工具**；
>    改成用"有没有 `agent_run_id`"。
> ② 筛除时写的是**字符串字面量**且只抄了两条里的一条 → 提成常量，生成处与筛除处共用。

## 容灾第一步 · 备份与恢复演练 ✅（2026-10-15）

**补掉的是 [RISKS.md](RISKS.md) 第一节第 11、12 条里的"备份"与"演练"两半。**
起因：排查"高并发容灾能力"时逐条核对，发现**备份和恢复演练一项都没有** ——
而这属于"不做不会报错、出事时无法挽回"的那一类。

| # | 内容 | 关键交付 |
| --- | --- | --- |
| 1 | **备份** | [scripts/备份数据库.ps1](scripts/备份数据库.ps1)：`pg_dump` 全量 + `gzip -9`，落 `D:\develop\procurement\backups`（**仓库外**），默认留 14 份 |
| 2 | **三重校验** | gzip 完整性（`gzip -t`）、gzip 魔数（`1f 8b 08`）、解压后含 `pg_dump` 标志行。**只查"文件非空"会漏掉"写进去的是错误信息"** |
| 3 | **恢复演练** | [scripts/恢复演练.ps1](scripts/恢复演练.ps1)：把备份**真恢复进临时库**，核对 public 表数与 12 张关键表行数，跑完自动 DROP（**失败也在 `finally` 里清理**） |
| 4 | **安全闸** | 拒绝临时库名等于源库；源库**只做 SELECT**；容器不在跑就不动手 |

**实测数字（2026-10-15）**：

| 项 | 值 |
| --- | --- |
| 备份产物 | `procurement-20261015T130654Z.sql.gz`，**31.5 KB**，sha256 `b5e5706e…` |
| 恢复表数 | **26 张**（演练库 = 源库） |
| 关键表行数 | **12 张全部一致**（申请 3 / 待办 4 / 事件 9 / 幂等记录 88 / 会话消息 74 / 用户 7 …） |
| **RTO 下界** | **4.1 秒**（仅恢复耗时，不含故障发现与切换） |

**本机两条实现约束**（换环境会改变实现方式，已写进 [RUNBOOK.md](RUNBOOK.md) 2.7）：

1. **宿主机没有 `pg_dump` / `psql`** → 只能用容器里的 `pg_dump 16.15`；
2. **二进制不能走 PowerShell 管道**：`docker exec … cat 二进制 | Set-Content -AsByteStream`
   实测得到 **0 字节**（不是报错，是**静默截断**）→ 改成"容器内落盘 → `docker cp` 取出"。

> ⚠️ **排查中撞到的一个静默陷阱**（值钱的形态）：`CREATE DATABASE x_check_20261015T1303Z`
> 未加引号时 PostgreSQL 会把标识符**折成小写**，而随后用原样大小写去连
> → `FATAL: database "…Z" does not exist`。报错指向"库不存在"，
> 看起来像建库失败，实际是**大小写不匹配**。修法：临时库名一律 `ToLowerInvariant()`。

**仍未覆盖**（不要把它读成"容灾做完了"）：

- 备份与源库**同盘**（本机坏了一起没）；
- **没有 WAL 归档** → 做不到"恢复到任意时刻"（RISKS 一.11 仍挂着）；
- 没有异地/离线副本、没有定时调度（现在是**手工跑**）。

## M12++ · Agent 运行落库与断点续跑 ✅（2026-10-15）

**补掉的是"运行状态只在内存里"这个缺口**：一次提问就是一次 `run_agent` 调用，
中途断了（进程被杀、连接掉线）就全部丢掉，只能从头再问 ——
而"从头再问"在 Agent 场景里不免费：模型要重想（再花 token）、
事实要重查，**写操作还可能重复执行**。

| # | 内容 | 关键交付 |
| --- | --- | --- |
| 1 | **新表 `agent_runs`**（迁移 `d0223fe41315`） | `id / session_id / actor_id / question / status / trace / stop_reason / answer`；状态四档 `RUNNING / FINISHED / INTERRUPTED / FAILED`，带 CHECK 约束 |
| 2 | **工具层不管这件事，纯函数判"跑过了吗"** | `domain/agent_run.py`：**按步序判、且必须工具名也对得上**。只按步序判会把上一个工具的结果喂给这次调用 → **拿 A 的数据回答 B 的问题，且不报错** |
| 3 | **每步落盘** | `on_step` 回调在**每个工具执行之后**调 `save_trace` 并提交 —— 这一句就是"断点"的全部实现 |
| 4 | **续跑不重新执行** | `POST /api/v1/chat {run_id}` → 已记录的步骤复用（返回 `reused_steps`）；轨迹分叉时**不复用**（宁可重查，也不拼半真半假的轨迹） |
| 5 | **短期记忆顺手补上** | `run_agent` 的 `history` 参数一直存在却**从来没人传过** → Agent 连"那第 2 张单子呢"都接不上。现在传最近 3 轮 |
| 6 | **`sweep_stale_running`** | 被杀的进程不会自己写库，只能由**后来者**按时间把卡住的 `RUNNING` 判成 `INTERRUPTED`。阈值 600 秒 = 总耗时上限（180）的 3.3 倍，故意宽松 |

**验收**：新增 **12 条纯函数测试**（`tests/test_agent_run.py`），逐条钉住
"同一步序不同工具绝不复用""只有 `tool_call` 没有 `tool_result` 不算跑过"
"刚开跑的 RUNNING 不是残留"；`pytest -m ""` **680 → 692 passed**。

**实测端到端**：全新运行 `HTTP 200`、`run_id` 回传、库里 `FINISHED`；
人为标成 `INTERRUPTED` 后带同一 `run_id` 续跑 → `HTTP 200`、**同一个 run_id**、
不再新建行（第一版会主键冲突 → 503，见下）。

> ⚠️ **过程中撞到三个错，都记下来**（它们的形态比结论有价值）：
> ① **续跑键被当成"指定新建 id"**：拿 `run_id` 去 INSERT，而那一行本就在库里
>    → 主键冲突 → 被全局处理器翻成 **503「数据库暂不可用」**（完全指错方向）。
>    修法：`run_id` 只用于 `get()` + `mark_running()`，`start()` **不再接受 id 参数**。
> ② **"先建后查"的外键陷阱**：断点最初用**独立会话**提交，而 `agent_runs.session_id`
>    指向 `chat_sessions`，那一行是 `_prepare` 在**请求会话里**刚建、还没提交的
>    → 独立会话看不到它 → 外键违约。修法：断点**用请求那个会话**。
> ③ **收尾把轨迹覆盖坏了**：`_finish_run` 用**给界面看的精简 steps** 写回 `trace`，
>    把 `call_id` / `arguments` 抹掉 → 续跑再也对不上。修法：`finish()` **不接受 trace**，
>    完整轨迹的唯一写入者是 `save_trace`（单一写入者原则）。

> ⚠️ **一处与既有验收记录不符的观察**（2026-10-15，如实记录，未改上表）：
> M12+ 的验收写着"端到端：答出 3 张真实单子（含金额、状态、时间）"，
> 但今天重跑同一个问题（"我提过哪些采购申请？"，12:02 / 12:15 / 12:20 三次），
> `chat_messages` 显示**工具调用成功（3/3 条）、`stop_reason=answered`、`used_model=true`，
> 但最终回答只有 11 个字「我查到了一些采购申请。」** —— 不复述单号与金额。
> 这不影响上表的"链路打通"结论（工具确实被调用、数据确实取到），
> 但**"回答内容质量"这一条不能算稳定通过**，已记入 [RISKS.md](RISKS.md) 第五节。

## M12 · 桌面壳与移动端 ⏸️ 暂不做（2026-10-06 决定）

**为什么可以不做**（计划里本来就把 M11/M12 列为"可永久不做"）：

- 它**不影响主干学习目标**（动态审批引擎、预算并发预留、三单匹配都在 M6/M7/M10 里）；
- 它是**打包工程**，不是领域建模 —— 学到的东西与前面十一个阶段不重叠；
- 它的前置已经就位（前端同源、Vite 代理只换 `target`），**随时可以回头做**。

**做的时候要注意的三件事**（先记下来，免得将来从零想）：

1. **共用同一份 `frontend/src`**：不许分叉出第二套代码。形态差异只能靠
   `vite.config.ts` 的 `base`/代理与外壳配置解决；
2. **打包后前后端不同源**：`client.ts` 里那句"`credentials: 'same-origin'` 是写给前后端分源时用的"
   就是为这一步留的 —— 到时要改成显式带上目标源，并**加回 `CORS_ORIGINS`**（现在刻意没有它）；
3. **httpOnly Cookie 的域**：桌面壳与 APK 都不是 `localhost`，
   refresh token 的 Cookie 域与 `SameSite` 需要重配，而**这不影响 access token 逻辑**。

## 三条"静默失败"约束（每阶段都要回头看）

违反**不会报错，只会算错**，所以必须靠验收项主动去撞。
**约束、撞法与现状的唯一权威在 [RISKS.md](RISKS.md) 第四节**（另有 [AGENTS.md](AGENTS.md) 第四章 4.1 的判据版）—— 这里不再抄表。

## 待修：内控缺口（2026-10-03 记录）

> 起因：`业务规则.md` 缺了"职责分离"整整一类要求，实跑发现**申请人能批掉自己的申请**。
> 依据与逐条对账见 [docs/采购内控对照.md](docs/采购内控对照.md)。

**✅ 已修（2026-10-03）** —— 最严重的是前两条：

| # | 缺口 | 修法 |
| --- | --- | --- |
| 1 | **提交人可自审自批** | **三层拦截**：① 建链 `exclude_requester`（该级只剩他 → 提交时 422）② 待办查询加 `requester_id != actor_id`（**挡或签** —— 或签任务没有预分配人，①挡不住）③ `decide`/`claim` 的 SQL 守卫 + 403 |
| 2 | `/api/v1/suppliers` 未登录可读、`only_active` 客户端可控 | 加 `CurrentUser`；参数**收掉**（过滤写死，看全部走 `/admin/suppliers`） |
| 9 | 无部门账号"填完一整张表才被拒" | 前端顶部红字提示 + 禁用「保存草稿」+ `handleSubmit` 早退；后端文案从"无法**提交**"改为"无法**创建**" |
| 10 | 管理员能看到「管理供应商」入口（与侧边栏判据不一致） | 改为按角色显示；空状态文案分角色 |
| 11 | 无部门账号仍能看到「我的申请」入口 | 判据换成**"有没有部门"**而不是"是不是 ADMIN"；三条路由加 `requireDepartment` |
| 12 | `/api/v1/budgets/mine` 匿名可读、部门可由调用方指定 | 要求登录 + **部门只从登录态取** |
| 13 | 三个主数据接口匿名可读（第三个**带出整份审批策略**） | 全部改为要求登录；`only_active` 一并收掉 |

**其余项的当前状态**：

| # | 缺口 | 性质 | 落地位置 |
| --- | --- | --- | --- |
| 6 | ~~被拒的尝试未留痕~~（越权 / 越级 / 无权） | ✅ **已落地**（2026-10-18，M14.1） | `denied_attempts` + `infrastructure/audit_sink.py`，**没有**混进 `request_events` |
| 7 | 菜单/按钮权限由前端自判 | 🟡 取舍已定：**继续前端自判**，后端始终是最终边界 | 角色复杂度明显上升时再改（另见 M14.2 已把可见性判断收成 `lib/roles.ts` 一处） |
| 3/4/5/8 | 超预算直接 422 / 询价与定标 v1 不分离 / 财务 v1 不拆出纳 / 不做委托转办 | 定稿口径 | 已在 M7/M10 落地，或列为"暂缓"（见 [采购内控对照](docs/采购内控对照.md) 第四节） |

## 阶段结束时的两件事

1. **本文件**：把该阶段的验收项逐条勾掉，并更新上方「进度总览」的状态与完成日期。
2. **[Development progress.md](Development%20progress.md)**：回答四问 ——
   学到了什么 / 卡在哪 / 有没有留坑 / 为什么用这套技术栈。**回答要精炼简洁。**

验收没过就不进下一阶段；四问没写就不算收尾。
