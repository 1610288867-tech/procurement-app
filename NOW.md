# NOW · 当前目标、进展、阻塞、下一步

> 接续任务先读本文件，再按 [PROJECT_INDEX.md](PROJECT_INDEX.md) 定位。
> 历史流水与完整证据见 [NOW 全文快照](docs/history/NOW-全文-2026-12-19.md) 与 [docs/history/](docs/history/README.md)。
> 最后更新：2026-12-30

## 一、当前专项

- **第二轮审查 Phase 0–2（P1 止血 + 2A/2B/2C 全部）✅ 验证通过（2026-12-29，分支 `fix/review-round2`，工作区待提交）**：完整 14 步回归退出码 0（后端 **1506 passed**、Ruff/Mypy **189 文件**、前端 tsc/Vitest/生产构建、冒烟 **19/19**、探针 **23/23**、浏览器自检、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净）。
  - **2026-12-29 本次收尾补齐**：①**2C.9 (#38)**：`agent_answer.py` 在工具步骤开始前推送 `event: run`（含 `agent_run_id`）；`Chat.tsx` 停止后保留 `agentRunId` 并提供「接续跑」按钮（携带 `run_id` + `session_id` 调用流式接口）；`test_agent_run.py` 补 `GeneratorExit` 当场标中断/异常吞掉/`event: run` 顺序 3 用例。②**2C.10 (#39)**：`Chat.tsx` 抽 `describeUnmodelledReason` 纯函数按后端 `reason` 与来源数展示说明（不再一律写死「制度中没有找到相关规定」）；`qa.py`/`usage.py` 补 `reason_override` 修复闲聊/建单引导 `done.reason` 覆盖问题；新增 `Chat.browser.test.tsx`（3/3 通过）。③**回归中顺带修复 6 处阻塞**：`model_resilience.py:70` 注释触发分层自查 regex 改为“不依赖 HTTP 客户端库”；`test_idempotency_patrol.py` 与 `test_chat_answer_type.py` 取消对共享库直接 `downgrade -1`（改在线 `upgrade head` + 离线 `--sql` 校验可逆）；`test_api_requests.py:713` 改断言 `IDEMPOTENCY_KEY_MISMATCH`；`test_api_settlement.py` 发票重放用例固定传入首次 `version`；`test_versioned_decisions.py` 适配 2A.9（进行中不报偏差、批准完第二级后记 `EXTRA`）。
  - **真实插曲记录**：首次运行 `test_idempotency_patrol.py` 时，旧的 `downgrade -1` 误回退了后一个迁移 `b5d6e7f8a9c0`（删掉 `chat_messages.answer_type` 列及其原有 **4** 条非空记录）；已 `alembic upgrade head` 恢复列结构并修复两个测试，但这 4 条历史记录值未恢复。
  - **未做 / 边界**：`fix/review-round2` 改动尚未分批提交；前端停止→接续跑未做真机 LLM/Worker 联调实测（目前仅单测与浏览器组件 mock 验证）；Phase 3–6 未开始。

- **全项目审查批次 3+4 · 冻结后新功能 + 工程门禁 ✅（2026-12-22）**：完整 14 步回归退出码 0（后端 **1460 passed**）；已提交（批次 3 `a58340f`、批次 4 `8e62c5b`），**推送失败**（本机代理连不上 GitHub，待代理可用后 `git push origin master`，现领先远端 47 个提交）。
  - **批次 3（8 项新功能）**：①金额上屏（时间线 + 证据包 Releases 显示事件金额）；②复制为新草稿（`POST /requests/{id}/copy`，从已撤回/已驳回/已丢弃/已终止带入品类/加急/题面/明细）；③草稿合并接口（`PUT /requests/{id}/draft`，题面+明细同一事务，半截草稿从根上消失，前端已切换）；④更正报价（`SUPERSEDED` 状态 + 迁移 `c3d8f4e5a6b7`，旧行留档挂新行；顺带修 `award_plan`/`deal_unit_price_fen` 会选中历史行、`mark_not_selected` 毁更正历史三个真 bug）；⑤被拒留痕查看面（`GET /admin/audit/denied` + 审计页卡片）；⑥账号生命周期（列表/停用/解冻/改角色部门/重置口令 + 审计，旧令牌当场失效，不能操作本人；新「账号管理」页）；⑦审批体验（待办带申请人/部门姓名、审批链显示审批人姓名；滞留 3 天 Outbox 提醒申请人，7 天窗口幂等）；⑧Agent 断开即标中断（SSE 断开当场 INTERRUPTED，sweep 仍兜底）；⑨Worker 巡检（compose worker 服务 + start.ps1 拉起，启动/每轮判死卡死任务，`/metrics` 补队列深度与 Outbox 积压 —— 落地 RISKS **#41**，已关闭）。
  - **批次 4（工程门禁）**：四个 PS 脚本补 BOM（5.1 回退真正可解析）；备份脚本容器内加 `set -o pipefail`（pg_dump 半途失败不再被报成好备份）；分层自查扫描器与 CI grep 补 `from …` 形态（探针自证两种形态都抓到）；`migrations/env.py` 补 decision/outbox/policy_deviation 元数据（autogenerate 不再想删 4 张表）；清理脚本补 3 张指向 users 的 RESTRICT 表（agent_tasks/事件投递/Outbox）；跨年预算（conftest `budget_year` 改用领域 `resolve_budget_year` 同源口径；seed 同时配当年与次年，演示环境跨年不再 422）；CI 补 `KNOWLEDGE_LLM_PROVIDER=local`（llamacpp 默认在 CI 必红）。
  - **未做**：推送（环境问题，见上）；模型运行时探活指标（RISKS #41 关闭行注明，阶段 7 补）；其余"还能添加"清单（添加项 7 的覆盖率工具/pip-audit、添加项 10 拆单规避检测等）未在本批范围。
- **全项目审查批次 2 · 五口径落地 ✅（2026-12-21）**：完整 14 步回归退出码 0（后端 **1440 passed**）。
  - **①申请人收口**：`events.requester_visible_event` + `permissions.sees_commercial_details` 两个纯函数；时间线、`/quotations`、tracking、证据包 releases、Agent 工具五出口同源——落选报价/定标理由/预算流水隐藏，成交供应商与成交价、收货、付款状态保留；`test_api_tracking` 断言按拍板翻转。
  - **②附件闸**：仅上传者可删（403）；定标后禁删（409）；归档（CLOSED）禁增删；管理员列表含已删（`deleted_at` 带出）。
  - **③文案**：撤回=只能重建、丢弃=只能查看，5 处说实话；「复制为新草稿」新接口留冻结后（批次 3 一并停）。
  - **④登录锁定限频**：锁定期间密码校验 60s 租约（`take_verify_lease`），拿不到租约不跑 Argon2；密码正确放行且不记失败，爆破上限不变。
  - **⑤TERMINATED 终态**：采购发起（`POST /requests/{id}/termination`，只写事件不改状态，理由必填）+ 财务确认（`/termination/confirm`，`SOURCING/AWARDED → TERMINATED`，同事务释放预留）；同步五处：enums/状态机/CHECK 迁移 `b7e5f2a8c9d4`（升降级验证过）/预算证据终态集合/前端徽章筛选与详情页按钮；`ORDERED` 不可终止（已发供应商）；测试：状态机 + 7 条集成。待终止发起不阻塞并发定标 → RISKS **#44**。
  - **验证插曲**：完整回归第 2/3 步先后拦下词表契约 15 失败（StrEnum 自动进响应模型、写死值域的测试同步扩）、口径①遗留断言 4 处（sourcing/payments 申请人时间线）、ruff 2、mypy 3（端口协议补 `lock_request` / `list_for_request_including_deleted`）；全修后 14 步退出码 0。
- **B 组口径拍板项 · 本批 8 项 ✅（2026-12-21）**：按用户转交的评审意见（对 9 项 B 组的逐项修正）实施；完整 14 步回归退出码 0（后端 **1386 passed**）。
  - **已做**：①退款拒绝已归档单（`lock_request` 后判 CLOSED，与付款/作废/纠错同一把锁；前端按钮补 `status === "PAID"`）；②跟踪金额口径（求和挪进 `domain/tracking.amount_summary` 纯函数：发票只算有效、已付按净额=毛额−已退；发票阶段阻塞判据改为「作废后没有有效票顶上」；测试断言翻转 + 补「作废+有效并存」用例）；③成交金额三处提前阻断（定标/下单/登记发票共用 `check_within_approved_amount`；超申请验收从「付款 422」改写为「定标 422」；六台电脑案例错票改 5,990,000 以适配新登记闸）；④品类策略保存即跑与提交同一份条款解析（抽 `approval.resolve_clause_history` 共用；声明版本须存在、未声明须有现行版）；⑤MCP 预检（未设 `MCP_ACTOR_USERNAME` / 账号停用 → 启动即退出码 2）；⑦登录锁定期间密码正确放行（堵恶意锁定，爆破上限不变）；⑧草稿先存明细再存题面 + 空标题前置拦截；⑨XHR 上传 401 → 续期 → 同一 FormData 重发（补假件单测）；另修 3 处过期文案/注释。
  - **未做（按评审分批）**：草稿合并接口（冻结后，动 OpenAPI）；限流 IP 维度（阶段 7，依赖可信代理配置）；Agent 断开即标中断（前端接续跑时）；追加预算/重审批流程（另立项）。残余：评审列的 Dockerfile 可信代理并入 RISKS #42。
- **P2/P3 清单 A 组机械修复 · 约 30 项 ✅（2026-12-20）**：43 项 P2/P3 经三路只读核实（属实约 38 项）后，机械修复项全部落地；需口径决策的 9 项与部署收口项未动、待用户拍板。
  - **后端**：closed_at 只在终态写（审批通过进 SOURCING 不再写、归档写真实时间）；定标/登记报价拿主单行锁（并发定标死锁→409）、`mark_awarded` 补「无 SELECTED」守卫；策略模拟加急级缩进修复（空 steps 不再 500）；可达性探针覆盖全部白名单字段（department_id 等字面量+哨兵值）；条款预演与提交同口径、clause_snapshots 漏存修正；建付款单撞号回滚后重取主单（MissingGreenlet）；第二张发票起补版本栅栏；单号撞号改 savepoint 重试。**`reserved_fen` 维持老公式只修注释**——审查建议的改法会破坏 `settle()` 重复结转守卫（回归实测抓到后回退）。
  - **平台/安全**：模型/embedding 异常原文不再外发客户端（细节进日志）；上传大小前置判断 + nginx `client_max_body_size 12m`；X-Request-Id 清洗（≤64、去控制字符）；llama.cpp 探测失败 terminate 进程、探测/下载补超时；SSE 断开也记账（堵配额免费通道）；空回答不再双 `_finish`；上传孤儿文件兜底清理；CI 补三条分层自查与文档链接检查（actions 锁 SHA 因本机无法连 GitHub 记 TODO）；OSError 503 收窄为连接类三支；下载文件名剥 `\r\n`；README 表数/迁移数按实测修正（42/43）。
  - **前端**：附件下载走续期；续期仍 401 全局跳 /login（清缓存随整页卸载）；登录成功先清整库缓存；坏例池 queryKey 补 offset；时间线补 12 个履约/付款事件词条；查看路由去部门要求（仅 /requests/new 保留）；供应商绩效换 admin 全量端点；Agent 任务入口移到「我的工作」+ 幂等键走共享 hook；筛选补 6 个履约状态；履约「收起」清 URL 参数；杂项（孤立 0、warning 配色、面包屑、/docs 相对链接+代理、发票 issued_on、死条件/死提示、刷新单飞复用、重试只对 429/5xx）。
  - **未动（B 组待拍板）**：归档后退款口径、跟踪净额、超预留提前阻断 vs 追加路径、条款生效时机、MCP 默认 admin、断开写库时机、IP 维度限流、草稿两接口合并、上传续期取舍；C 组（HTTPS/端口绑定/Grafana 口令/HSTS）已并入 [RISKS.md](RISKS.md) **#42**。
- **冻结前 P0/P1 修复 · 8 项 ✅（2026-12-20）**：按当次审查清单逐项修复，完整 14 步回归退出码 0。
  - **P0**：`metrics.py` 的 `ctypes.wintypes` 延迟到 Windows 分支导入（原先 Linux 上导入即失败，main/database 无条件连带）；CI contract job 新增「Linux 真实启动 uvicorn + `/health/live` 探活」步骤。
  - **预算证据**：预留余额只减「从预留结转」的 SPEND（`settlement_spend_fen`，按账本 seq 以第一笔 REFUND 分界）；错票纠错链不再误报 `RESERVED_OUTSTANDING_NON_NEGATIVE` / `TERMINAL_RESERVATION_SETTLED`；补纠错链证据包用例。
  - **品类策略编辑器**：`rowsFromPolicy` 拒绝会签（mode ALL）、加急级、框架合同跳级、条款号等非简单形状，防止保存时静默改写成单人单级；补浏览器用例。
  - **错票纠错入口**：`fulfillmentApi.correctPaidInvoice` + `useCorrectPaidInvoice` + PaymentPanel 内联纠错表单（全额退款→作废旧票→登记新票→再付款，带确认弹窗）；`paidOne` 改为先 PAID 再 REFUNDED，修复纠错后退款按钮消失。
  - **制度助手假历史**：本页新建的会话不再挂 `HistoryStream`（`localSessions`），首次提问不会出现「这一轮没有回答」。
  - **恢复演练退出码**：表数/行数核对不一致时置失败标志，清理后 `exit 1`。
  - **幂等 `run()`**：占位丢失改 409 不再直接执行；`complete()`/失败清理按 `payload_hash + IN_PROGRESS` 限定；`_record()` 更新不到占位记 warning。残余窗口登记 [RISKS.md](RISKS.md) **#43**。
  - **Agent 任务 Worker**：接入共享配额闸门（新增 `application/knowledge_quota.py`，HTTP 边界与 Worker 同一份 check/record）；`_roles_for` 拒绝停用账号。
  - **验证**：预算证据专项 8/8、探针 22/22、[2026-12-20 完整回归](#二验证结果2026-12-20冻结前修复后) 退出码 0。
- **后续计划阶段 5 · 清理与项目瘦身 ✅（2026-12-19）**：先盘点再分类清理；本会话盘点时约 46.5G（更早整仓约 61G），执行后仓库 **4.4G**（隔离区另保留个人 `resume` 与走查截图约 100M，位于仓库外）。
  - **数据库安全网**：新增全量备份 `backups/procurement-20261219T144237Z.sql.gz`（SHA256 校验）；恢复演练通过（6.9s，42 张表、12 张关键表行数一致）；PITR 演练两次通过（回收前后各一次）；新增基础备份 `backups/base-20261219T144341Z`。
  - **回收**：旧 WAL 归档 30.58G + `premigration/` 8.44G 移出隔离区（`data/archive` 仅保留新基础备份之后的约 18M）；未使用的 `cuda_v13`/`rocm_v7_1`/`vulkan` 后端约 1.65G 隔离后经真实 chat/embedding 冒烟验证删除；缓存、构建产物、日志、`pip-unpack-*` 已清理。
  - **移出主仓库**：`next-pilot/` 代码与构建产物、`eval/vite-lazy/`、`.tmp/`、`browser-screenshots/`、`resume/` 已移入仓库外隔离区；`next-pilot` 决策报告与日志归档到 [docs/history/next-pilot/](docs/history/next-pilot/迁移决策报告-2026-12-05.md)；个人 `resume/` 与走查截图暂留隔离区待确认，不参与仓库。
  - **保留**：4B + BGE-small 权重与 `cuda_v12` 运行时、`data/postgres`、`backups/`、`.venv`、`frontend/node_modules`（可重建，项目可直接启动/回归）。
  - **启动脚本**：`scripts/start.ps1` 增加 `.venv`、`frontend/node_modules` 与本地 AI 资产前置检查；`scripts/run-api.ps1` 增加 AI 资产提示；`README.md` 修正 5173 端口占用说明。
  - **验证**：恢复演练、PITR 演练、llama.cpp 冒烟均已通过；清理后完整 14 步回归见下方“验证结果”。
  - 报告：[阶段 5 清理瘦身盘点](docs/审查/2026-12-19-阶段5-清理瘦身盘点.md)。
- **后续计划阶段 4 · 代码规范与可维护性 ✅（2026-12-19）**：静态盘点 + 9 项低风险规范修正（`b2b6363`、`f8b4d4a`）；TIMEOUT 枚举全库审计后删除；大重构登记不修。报告见 [阶段 4 静态盘点](docs/审查/2026-12-19-阶段4-静态盘点与定点修正.md)。
- **后续计划阶段 3 · 其他模块风险审查 ✅（2026-12-19）**：三批次审查；修复 P0×1 + P1×3（错票纠错预算双记、超预留付款 500、运行中取消覆盖、状态机缺纠错回退边）。报告见 [批次 A](docs/审查/2026-12-19-批次A-P0模块审查.md)、[批次 B](docs/审查/2026-12-19-批次B-P1模块审查.md)、[批次 C](docs/审查/2026-12-19-批次C-契约性能可观测性.md)。
- **后续计划阶段 2 · Agent 优化 ✅（2026-12-19）**：9 张确定性优化卡；场景 A/B 有效 42/42、安全三项 0；独立 diagnostic 25/25、holdout 24/24。见 [AI-Agent阶段2优化](docs/AI-Agent阶段2优化.md)。
- **后续计划阶段 1 · 复杂 Agent 场景压测 ✅（2026-12-19）**：独立 `agent_scenario_v1` dev/validation 各 21 条，报告见 [AI-Agent极限报告](docs/AI-Agent极限报告.md)。
- **后续计划阶段 0 · 4B 选型与去 Ollama ✅（2026-12-19）**：默认切 `qwen3-4b-instruct-2507-q4km` + llama.cpp（BGE-small 512 维不变）；Ollama 活跃路径已移除；门禁见 [阶段 0 总结](backend/scripts/eval/next-stage0-2026-12-19-summary.json)。
- **更早里程碑**：3B/7B 同引擎 A/B、全局优化、plan3 任务/Outbox/事件等已完成；阶段表与复盘见 [PROGRESS.md](PROGRESS.md) 与历史快照。

## 二、验证结果（2026-12-29，第二轮审查 Phase 0–2 收尾后）

- **完整 14 步回归（2026-12-29，Phase 0–2 收尾后）退出码 0**：后端 **1506 passed（573.56s）**、Ruff/Mypy **189 文件**、前端 tsc + Vitest + 生产构建、服务与 Worker 就绪、冒烟 **19/19**、探针 **23/23**、浏览器自检、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。迁移 head 为 `b5d6e7f8a9c0`。
- **专项补充（2026-12-29）**：`test_agent_run.py` **19 passed**、`Chat.browser.test.tsx` **3 passed**、`test_chat_answer_type.py` + `test_idempotency_patrol.py` + `test_api_knowledge.py` **41 passed**。
- **完整 14 步回归（2026-12-22，批次 3+4 后）退出码 0**：后端 **1460 passed（785.85s）**、Ruff/Mypy **189 文件**、前端 tsc + Vitest **78** + 生产构建、冒烟 **19/19**、探针 **23/23**、浏览器自检 **28**、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。
- **完整 14 步回归（2026-12-21，批次 2 五口径后）退出码 0**：后端 **1440 passed（503.10s）**、Ruff/Mypy **188 文件**、前端 tsc + Vitest + 生产构建、冒烟 **19/19**、探针 **23/23**、浏览器自检 **28**、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。

- **完整 14 步回归（2026-12-21，批次 2 五口径后）退出码 0**：后端 **1440 passed（503.10s）**、Ruff/Mypy **188 文件**、前端 tsc + Vitest + 生产构建、冒烟 **19/19**、探针 **23/23**、浏览器自检 **28**、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。
- **完整 14 步回归（2026-12-21，B 组后）退出码 0**：后端 **1386 passed（330.83s）**、前端 tsc + Vitest **78 passed** + 生产构建、冒烟 **19/19**、探针 **22/22**、浏览器自检 **28**、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。
- **2026-12-20（A 组后）**：完整 14 步回归退出码 0，后端 1385 passed（524.07s）、Ruff/Mypy 188 文件、前端 77 passed。
  - 回归期间抓到并当场修复 3 处：`_sse` 一刀切通用话术吞掉业务错误（改回 BusinessError 透传、仅未预期异常用固定话术）；全局 401 整页跳转把 RequireAuth 的 `state.from` 冲掉（登录后回不到原页面；`/api/v1/auth/*` 的 401 除外）；浏览器/窄屏自检对 requester 菜单的预期清单补「Agent 任务」。
- **2026-12-20 冻结前 P0/P1 修复后**：完整 14 步回归退出码 0，后端 1385 passed（549.46s）、Ruff/Mypy 188 文件。
- **2026-12-19（阶段 5 清理后）**：完整 14 步回归退出码 0，后端 1384 passed（383.44s）；全量备份 `procurement-20261219T144237Z.sql.gz`（SHA256 `8f623938…`）、普通恢复演练 6.9s（42 表/12 关键表一致）、PITR 两次通过、基础备份 `base-20261219T144341Z`、llama.cpp 冒烟通过；仓库 4.4G。
- **体积**：仓库 **4.4G**（`backend/.llamacpp` 3.5G、`backend/.venv` 228M、`frontend/node_modules` 218M、`data` 398M、`backups` 15M，其余为源码/证据）；隔离区技术内容（旧 WAL 约 39G、冗余 GPU 后端约 1.65G、旧实验/临时目录）已于验证后删除，仓库外仅保留 `screenshots`（约 99M）与 `personal/resume`（824K）待确认。

## 三、已知风险与开放边界

- [RISKS.md](RISKS.md) **#44**：D1（2026-12-22）已改为拦截待确认终止单的定标/下单；“发起后无撤销”仍有意保留（已同步 `RISKS.md`）。
- 环境事实（2026-12-29 实测）：工具子进程退出时会回收 `dev-up.ps1` 启动的 Docker Desktop，执行依赖数据库的命令或回归须与 `dev-up.ps1` 在同一会话内链式运行。
- 环境事实（2026-12-22 实测）：本机代理连不上 GitHub，`git push` 失败——提交都在本地（领先 47 个提交），代理可用后推送即可；CI 修复已进提交，推送后自动生效。
- [RISKS.md](RISKS.md) **#40**：阶段 2 绝对 token / 多轮重查残余边界（已知限制）。
- [RISKS.md](RISKS.md) **#41**：任务队列卡死 RUNNING 巡检与可观测缺口；任务量增长或接业务写任务前必修。
- [RISKS.md](RISKS.md) **#42**：备份定时、日志轮转、模型探活等运维自动化缺口；阶段 7 部署前必修（WAL 积压已在本阶段回收，新段仍持续归档）。
- [RISKS.md](RISKS.md) **#43**：非原子幂等 `run()` 的 120 秒窄窗口残余；`complete missed` 日志出现即按重复执行排查。
- 环境事实（2026-12-20 实测）：`backend\.venv\Scripts\mypy.exe` shim 静默退出 1（无输出），`python -m mypy` 正常 —— 回归脚本用的是后者，不受影响。

## 四、下一步

> **执行路线已于 2026-12-30 统一收口至 [全模块务实改进计划](docs/审查/2026-12-30-全模块务实改进计划.md)**（吸收原 Phase 3–4 高价值工程门禁，新增业务/事务硬伤修复与 Agent 重新定位；P-D1–P-D4 已拍板入 [DECISIONS.md](DECISIONS.md) 第十节，尚未开始代码实施）。

1. **Stage 0 · 基线固化**：分批提交 `fix/review-round2` 的 Phase 0–2 改动（已通过 2026-12-29 14 步回归）、合回 `master`，代理恢复后 `git push origin master` 验证远端 CI。
2. **Stage 1 · 业务与事务硬伤止血**：修复 `payments.py` 原子幂等内整事务回滚、`POST /requests` 单事务原子带明细、落地 `quotation_lines` 逐行报价（P-D1）与全额退款 `REFUNDED` 终态（P-D2）。
3. **Stage 2 · Agent 回归本位**：新增实时采购/金额规则只读工具（P-D3）、上线多行结构化草稿解析与双出口填表体验（P-D4）、安全红线与 4B 垫片物理拆分、消除 `qa.py` 直连 `SessionFactory` 并冻结 `agent_tasks`。
4. **Stage 3–5 · 工程收口与封版**：拆分前端 `Fulfillment.tsx`/`Chat.tsx` 并补 4 页浏览器组件测试 → 落地 `alembic check`/OpenAPI 漂移/备份与种子护栏 → 文档去动态数字并冻结发布。
