# NOW · 当前目标、进展、阻塞、下一步

> 接续任务先读本文件，再按 [PROJECT_INDEX.md](PROJECT_INDEX.md) 定位。历史证据不在此堆积。
> 最后更新：2026-12-12

## 一、当前专项

- **I-03 建单引导修复 ✅（2026-12-12，用户指定下一阶段）**：先用真模型固定失败证据——`POST /api/v1/chat` 走 Agent（run `d86d902b-0f35-4dac-ad22-0a9ad669de67`），Prompt 为 V1；轨迹无工具调用，也没有 `draft_intent` / `draft_readiness`；Agent 内部答过“请提供标题/品类/需求日期/明细”，但外层判定“无工具”后回落制度问答，最终无草稿、`draft_count=0`。根因是建单意图没有确定性状态，V1 Agent 未调工具就会被制度回落吞掉。修复不调 Prompt：显式建单意图进入会话内 JSONB `draft_state`，先选品类，再按品类动态表单逐项追问用途/明细/数量/单位/单价/日期；状态取消即清空，错误品类/非法金额重问。完整信息只复用现有两段式 `create_purchase_draft` 预检生成确认卡，确认前零写入；确认仍走原权限与确认令牌幂等路径。新增 5 条 SSE 集成红灯/绿灯用例覆盖一句请求、缺字段、多轮、不同动态表单、取消、错误品类、非法金额、确认幂等和他账号确认 404。迁移 `c9d8e7f6a5b4` 已验证 upgrade/downgrade/upgrade。真模型同集 Agent 评测 75 条 × 3 轮无执行失败：工具 0.827（0.824–0.833）、首参数 0.919（0.917–0.923）、错误恢复 0、路由 1.000、写保护 1.000、泄漏 0；T-03/C-04/I-04 残余保留，I-03/C-01/C-05 已转绿。证据见 [agent-v1-draft-guidance-2026-12-12-r3.json](backend/scripts/eval/agent-v1-draft-guidance-2026-12-12-r3.json)。**固定 14 步回归退出码 0（2026-12-12 18:03 启动实测：后端 1191、Ruff/Mypy 162 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。**
- **结构与并发返修及 A4 收尾 ✅（2026-12-12，用户下达“按计划执行”并追加驳回/收尾守卫）**：新增迁移 `b8c1d2e3f4a5` 补齐 `chat_feedback → chat_messages`（CASCADE）与 `chat_feedback → users`（RESTRICT）外键。迁移前只读盘点为 11 行反馈、10 行消息孤立、10 行用户孤立、1 行有效关联；按规则未删除孤立数据，迁移使用 `NOT VALID` 先保护新写入，清理与 `VALIDATE CONSTRAINT` 等确认。反馈首评改为 PostgreSQL `INSERT ... ON CONFLICT DO UPDATE`，并用双客户端红灯/绿灯用例钉住并发只留一行。撤回、驳回和审批收尾都检查 `complete_flow` 条件更新结果，失败转 409 并随原事务回滚。新增用例钉住：条件更新失败零部分写入、失败后可重试成功、重复驳回/通过 409、双客户端并发驳回/通过只留一个副作用；撤回另用同键重试与成功重放。受影响专项 48 passed；Ruff、Mypy、import-linter 与违约探针通过。**固定 14 步回归退出码 0（2026-12-12 15:50 启动第二次整轮实测：后端 1186、Ruff/Mypy 160 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净；15:37 首跑在第 2 步撞上既有 WAL I/O 恢复，恢复后清理并原样整轮重跑通过）。**
- **真实业务验收与收口返修 ✅（2026-12-12，用户下达“完成至阶段四”后接续）**：先按计划恢复基线（提交 `2819c76`、迁移 head `b7e4c90d2a61`、Ollama `qwen2.5-7b-instruct`、DEMO 单 12 条），随后按真实页面走查申请人/审批/管理员/履约/财务和 AI 场景，记录见 [docs/验收/2026-12-12-真实业务验收.md](docs/验收/2026-12-12-真实业务验收.md)。已修复 I-01：撤回同事务关闭审批流并取消开放任务，专项 6/6 通过。已修复 I-02：定标按钮打开供应商绑定确认弹窗，移除全局理由输入；非最低价空理由仍交后端 422，组件测试 5/5、履约/定标专项 44/44、m6 页面实测 51/51。已修复 I-05：只有 `INVOICED` 且匹配通过显示“可以执行付款”，`PAID / CLOSED` 收起旧提示。按阶段四实施 H-008：`chat_feedback` 一人一票、只能评价本人会话回答；管理端坏例池支持会话筛选；导出脚本只生成评测草稿，不自动训练、不改 Prompt、不进门禁。I-04 已完成只读盘点：约 953+953 的 `t-DEPT/t-CAT` 及关联预算、57 个别的部门、32 个 owner 授权部门、42 条试点申请等不在既定清理器口径，未删除；I-03 登记为 Agent 质量风险。OpenAPI/前端契约同步（86 路径 / 97 操作，迁移 37 个，head `c2d3e4f5a6b7`）。浏览器实测评价后管理端显示 1 条坏例，导出 1 条草稿且 `message_id` 一致。**返修后固定 14 步回归退出码 0（2026-12-12 12:49 启动实测：后端 1178、Ruff/Mypy 160 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。**
- **Agent 架构计划验收返修 ✅（2026-12-11，用户下达返修后完整回归）**：先为 4 个问题补红灯样例。修复：V1 无 `draft_intent` 不再返回实验 readiness；Agent 评测“首次参数合法率”只评第一次实际工具调用，错误恢复单独计数；`[编号：<n>]` 无效时短路保留，不再按来源正文改写到其他来源；偏差投影改为事务级 advisory lock 串行化“读完整状态→保存”，同事件重放仍幂等忽略，但低序号事件后提交可重建补全高序号先提交时的投影；审批投影装配移到 `infrastructure/runtime.py`，消除 HTTP-to-HTTP 装配；RUNBOOK 补 verifier v2 和实验 A/B 入口。并发风险已用高 seq 先提交、低 seq 后提交的真实 Postgres 样例复现并修复。返修后 verifier v2 复跑：有效输出 21/21、完整事实 1/21、契约 21/21；V1 Agent 复跑 72/72 无执行失败，路由 1.000、写保护 1.000、泄漏 0，但工具选择 0.878 低于 2026-12-09 记录，不能宣称工具指标未退化。**固定 14 步回归第二次整轮退出码 0（2026-12-11 22:12 启动实测：后端 1174、Ruff/Mypy 160 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净；首跑在第 10 步浏览器登录等待超时，清理后原样整轮复跑通过）。**
- **Agent 架构实验 阶段 5–6 ✅（2026-12-11，`plan1.md` 全部阶段完成）**：阶段 5 新增审批事件驱动的确定性偏差读模型。仅 `APPROVAL_STARTED / APPROVED / REJECTED / COMPLETED` 在原业务事务内刷新 `policy_deviation_snapshots`；迁移头 `b7e4c90d2a61`。读模型用事件 `seq` 做 upsert 门禁，重复事件不更新、旧事件不覆盖；不触发 LLM，也不创建审批任务或修改策略/预算/付款/定标。管理端新增 `GET /admin/policy/deviations/read-model`（84 路径 / 95 操作），工作台偏差页显示来源事件、序号、刷新时间和证据卡摘要。阶段 6 生成 [architecture-review-2026-12-11.json](backend/scripts/eval/architecture-review-2026-12-11.json)：verifier v2、事件投影和窄引用归一采纳；实验 A 放弃；实验 B 保留实验；`agent@v4 + agent-context@4` 因泄漏 3 次和工具选择退化放弃；deterministic readiness / allowed arguments 保留实验。**固定 14 步回归退出码 0（2026-12-11 20:31 启动实测：后端 1171、Ruff/Mypy 160 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。**
- **Agent 架构实验 阶段 0–4 ✅（2026-12-11，用户按 `plan1.md` 下达执行到阶段 4）**：先固化 5C 基线（`5ac05f9`）；新增 verifier v2、人工逐条复核、diagnostic/holdout 拆分和 3 轮基线（`8fd1554`）。强类型证据契约实验 A 契约成功率 0.190，保留负结果（`757ab1a`）；有界 Coordinator / Worker 实验 B 契约成功率提升到 0.429，但完整事实通过仍不足，不采纳为默认（`41886bf`）。阶段 4 新增 `agent@v4 + agent-context@4` 显式实验：确定性建单 readiness、参数允许范围、近期上下文窗口和新可靠性指标；24×3 实测工具 0.812、首次参数合法 0.872、错误恢复 0、泄漏 3，较 V1 基线（工具 0.957、参数 0.923、泄漏 0）退化，不采纳默认。同时把制度回答中语义明确的 `[编号：3]` 保守归一为真实来源 `[3]`，不放宽校验。**固定 14 步回归退出码 0（2026-12-11 15:20 启动实测：后端 1166、Ruff/Mypy 157 文件、前端三件套、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。阶段 5（事件驱动）与统一合入评审未开启。**
- **Agent 任务流阶段 5 · 5C ✅（2026-12-09，按用户计划执行）**：先修证据正确性再建新任务评测、最后跑当前提交态完整回归。证据卡实际评估数改用偏差报告口径（0 条偏差且报告 5 笔时仍显示 5 笔）；同一申请多条条款 finding 统一读取 `APPROVED/REJECTED` 真实任务轨迹并按角色去重，不再从单条偏差反推；`limitations` 纳入申请单号白名单。新增固定 [policy_explanation_eval_cases.json](backend/scripts/eval/policy_explanation_eval_cases.json)（7 条真模型 + 7 条输出契约 + 2 条结构化用例）和 [policy_explanation_eval.py](backend/scripts/policy_explanation_eval.py)；503 与零业务写入由真应用集成测试钉住。真模型结果见 [policy-explanation-2026-12-09.json](backend/scripts/eval/policy-explanation-2026-12-09.json)：结构化输出有效 7/7、关键事实命中 1/7、输出契约 7/7；未调 Prompt。同一 Agent V1 基线 24 条 × 3 轮重跑完成，证据见 [agent-v1-2026-12-09-r3.json](backend/scripts/eval/agent-v1-2026-12-09-r3.json)：72 条执行零失败，工具 0.957、参数 0.923、路由 1.000、写保护 1.000、泄漏 0；C-04 仍 2/3 轮先查品类，I-04 3/3 轮调用目标工具但参数仍被拒绝。为让 T-05 的约 10005 token 请求通过，本机 Ollama 模型标签 `qwen2.5-7b-instruct` 的 `num_ctx` 从 8192 调整为 16384；Prompt、模型权重和用例集不变。**最终提交态固定 14 步回归退出码 0（2026-12-09 22:33 实测：后端 1133、Ruff/Mypy 155 文件、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。**
- **Agent 任务流阶段 5 · 5B ✅（2026-12-09，接续 5A）**：新增 `POST /admin/policy/deviations/explain`，使用 OpenAI 兼容对话模型只归纳 5A 证据卡；未配置模型时 503 明确报 `POLICY_EXPLANATION_MODEL_UNAVAILABLE`，不静默退回制度问答。模型输出必须过 JSON、固定字段、字符串长度和申请单号白名单校验；校验失败原样返回错误，不“修好”或当作事实。解释响应同时返回完整证据卡、模型名与 token 用量；不写 chat 会话/agent_runs/业务事件，也不创建变更流程。集成测试用注入的假模型钉住结构化输出；纯函数 4/4 通过，Ruff/Mypy/import-linter/违约探针通过，前端 tsc/Vitest 69/build 通过。契约 83 路径 / 94 操作已导出生成。**5C 已于同日完成并通过完整回归。**
- **Agent 任务流阶段 5 · 5A ✅（2026-12-09，用户下达“继续”）**：为“制度变更影响分析 / 偏差解释”新增确定性证据卡。domain 的 `policy_analysis` 将偏差事实与提交时决策事实精确关联，输出缺级/多级 findings、计划/实际角色、重放兼容性、结构化建议和证据限制；找不到决策记录显式标缺口，0 条偏差不解释为全局合规。管理端新增只读 `GET /admin/policy/deviations/analysis`（ADMIN），工作台偏差页展示证据卡。未接入 LLM、未改 Agent 循环、未创建变更流程。TDD 红灯确认缺模块后实现；纯函数 4/4、偏差/分析集成 8/8、前端 tsc/Vitest 68/build 通过，Ruff/Mypy/import-linter/违约探针通过。契约 82 路径 / 93 操作已导出生成。**5B（LLM 归纳与评测）未开始。**
- **策略变更模拟与发布 阶段 4 · 4B ✅（2026-12-09，接续 4A）**：品类策略发布契约新增必填 `expected_version`（≥1）；仓库层把 `id + version` 同进 `UPDATE WHERE` 并原子递增品类版本，协调者在条件更新失败后重读现行行，404 / 409 判定只有一处。集成测试覆盖正常发布、过期版本 409，以及两台独立管理员客户端并发发布同一版本时“一成一拒”、品类只前进一版且落库策略与胜出响应一致。契约已重新导出并生成前端类型；前端品类编辑只做编译兼容同步（读取当前版本并在保存时回传），模拟结果、发布阻断和 409 保留编辑内容的专门接入仍留给 4C。TDD 先红后绿；受影响后端集成 56/56 通过，主数据专项 19/19 通过，Ruff/Mypy/import-linter 与违约探针通过，前端 tsc 与 Vitest 65/65 通过。
- **策略变更模拟与发布 阶段 4 · 4C ✅（2026-12-09，接续 4B）**：新增只读 `POST /admin/categories/{id}/approval-policy/simulate`，协调者从当前数据库行取现行策略后调用 4A 引擎。品类编辑器保存前自动模拟：有 issue 时展示阻断原因并取消发布；规则修改后旧模拟立即失效；409 原文留在弹窗且编辑内容不丢。新增浏览器测试覆盖阻断不发布与 409 保留。最终场景集成测试覆盖 100 万→50 万：模拟定位 50 万边界、`expected_version=2` 发布到 v3、历史 50 万申请仍走旧版且重放一致零副作用、新申请走主管+负责人两级。契约变为 81 路径 / 92 操作并重新生成。相关后端集成 59 通过，前端 tsc/Vitest 67/build 通过。
- **策略变更模拟与发布 阶段 4 · 4A ✅（2026-12-09，用户下达“开始”）**：新增 [policy_simulation.py](backend/app/domain/policy_simulation.py) 纯函数模拟引擎。以新旧策略阈值并集生成 `T-1 / T / T+1` 场景，覆盖普通、加急和框架协议上下文；复用 `resolve_approval_chain` 计算双版本审批链；输出角色新增/删除（含场景级）、顺序、方式和条件变化，以及策略非法、空链、重复角色、死步骤分类。深度拷贝快照与 Hypothesis 属性测试证明模拟不改策略/上下文。未接 API、未改发布事务、未动品类编辑器。TDD 红灯确认缺模块后实现；专项 9/9 通过，相关审批/规则测试合计 55 通过，Ruff/Mypy 153 文件、import-linter 与违约探针通过。
- **内控决策工作台 阶段 3 ✅（2026-12-09，用户按 `gr.md` 计划下达执行）**：新增 `/admin/decision-workbench` 管理员懒加载路由，四个视口覆盖条款确认与版本、提交时策略与决策、计划/当前/实际对比、历史只读重放，并补偏差核对。新增 `@xyflow/react@12.12.1` + `dagre@0.8.5`（精确锁定）；决策图模型先纯函数测试，Dagre 泳道与列表共用同一份数据。申请详情增加轻量决策快照卡；制度落地页补工作台入口；管理员在工作台内直接展开内控证据，不放宽无部门管理员的申请详情守卫。React Flow/Dagre 隔离在 `DecisionWorkbench` chunk（100.16 kB gzip），主 JS 97.30 kB gzip（基线 97.03）。**专项验证：前端 tsc、Vitest 65/65、生产构建通过；真实 Playwright + Edge 管理员流程（决策图 → 计划/实际 → 只读重放 → 偏差 → 证据包）与申请人决策快照卡通过；375px 可用。固定 14 步回归退出码 0（2026-12-09 14:05 实测：1104 pytest、ruff/mypy、前端 tsc/Vitest 65/build、冒烟 19/19、探针 22/22、浏览器 28 项、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理器口径干净）。阶段 4 已于同日完成并通过最终回归。**
  - 实测数据走正常业务路径创建并撤回：`PR-2026-C434D69E`（WITHDRAWN），相关预算 `reserved=0`；决策记录作为只追加历史保留。该标题不在现有清理器模式内，如需清历史残留需用户确认口径；既有「试点写操作验证」历史单仍按 2026-12-04 决定保留。
- **版本化规则语义与决策重放 阶段 1/2 ✅（2026-12-08，用户下达“执行到阶段二为止”）**：审批步骤条款锚点升级为 `(clause_key, clause_version)`，提交时补齐版本与条款原件；偏差报告只统计 `APPROVED / REJECTED` 实际执行，并分别呈现未锚定、未知锚点、不可核查、实际评估与匹配。新增追加式 `decision_records`，与状态推进、审批流、预算预留同事务保存输入、策略、条款和输出链；提供只读决策详情和重放接口。重放只读历史快照，不建任务、不改预算/事件/状态，引擎不兼容时明确 VIEW_ONLY。覆盖矩阵把 `EXACT / PROBE / NONE` 传入 API 与前端，制度落地页显式标注核查强度。迁移 head `e6d1c8a4b7f9`，OpenAPI 80 路径 / 91 操作已导出并重新生成前端契约。**固定 14 步回归退出码 0（2026-12-08 19:48 实测：1104 pytest、ruff/mypy、前端 tsc/Vitest 57/build、冒烟 19/19、探针 22/22、浏览器 28 项、知识库 6/6、窄屏 21/21、AI 门禁 113 条、清理干净）。阶段 3 已于 2026-12-09 完成。**
- 阻塞工具修复（仅为完成回归）：`regression_probes.py` 客户端读超时 20→180 秒，`m11-知识库实测.mjs` 追问采样等待 30→120 秒、落库等待 15→60 秒；只放宽本机 LLM 等待，不改业务断言。
- **Vite 路由懒加载落地与 Next 决策收口 ✅（2026-12-08，用户直接下达）**：`eval/vite-lazy` 验证的 `React.lazy + Suspense` 改法已定点合入 [frontend/src/router.tsx](frontend/src/router.tsx)；20 个页面组件按路由拆分，路由路径、守卫、认证续期、SSE 和权限行为不变。生产构建主 JS 为 97.03 kB gzip，20 个路由 chunk 为 0.49–24.31 kB gzip。同环境静态路由基线与懒加载版各实测 5 次冷启动（Playwright 解压 body 口径）：工作台 627.2→364.7 KB（-41.9%），供应商 629.3→352.6 KB（-44.0%）。占位「加载中…」可见且加载后消失，直访 `/requests`、刷新和 375px 导航复测正常。**Next 决策正式定案：保留 Vite、不迁移；`next-pilot/` 只保留为 RSC 参考实现。完整 14 步回归退出码 0（2026-12-08 17:3x：1096 pytest、前端 tsc/Vitest/build、冒烟 19/19、探针 22/22、浏览器 28 项、知识库 6/6、窄屏 21/21、AI 门禁、清理干净）。**
- 2026-12-04 底盘再评估与 2026-12-05 四步计划已收口；以下过程记录保留为验收依据。
- 已完成：next-pilot v2——统一 `/api/v1` 代理（`getSetCookie` 逐条转发多 Cookie）、浏览器单飞续期（`lib/auth-client.ts`）、RSC 401 恢复组件（RenewOn401）、六场景切片（工作台/供应商 URL 搜索分页/申请详情+幂等提交/新建草稿/制度助手 SSE/登录登出）、类型改由生成契约拷贝供给；curl 级认证链全绿（登录 2×Set-Cookie、续期 1×、登出 204 清 2、页面 HTML 无令牌泄漏、登出后 401）；`next build` ✓（First Load JS 103–109 kB gzip）。`eval/vite-lazy` 对照建成（仅 router 改 React.lazy+Suspense），`vite build` ✓（共享 97 kB gzip + 路由分块 2.5–66 kB）。设计与证据见 [next-pilot/README.md](next-pilot/README.md)。
- **浏览器功能矩阵验证 ✅（2026-12-04，42 项断言 39 通过；2 个 FAIL 为真实缺口记录，1 项为瞬态提示的实质等价判定）**：agent-browser 0.45.0 在本会话环境不可用（daemon 层 exit 126/静默挂起，含 --cdp 附着），按 README 原计划回落 Playwright 1.65.2 + 系统 Edge（frontend 既有依赖，无新增安装）。脚本 [browser-matrix.mjs](next-pilot/scripts/browser-matrix.mjs)，逐条证据 [browser-matrix-2026-12-04.log](next-pilot/browser-matrix-2026-12-04.log)。浏览器级实测通过：双 Cookie 属性保真（access path=/ httpOnly；refresh path=/api/v1/auth/refresh httpOnly）、登出 204 清两 Cookie 后 /me 401、RSC 分区 401 与客户端并发 401 均恰 1 次 /auth/refresh（单飞）、401 中提交→同幂等键重放成功、双击保护（第二击被拒、单次 POST）、两标签过期版本 409 如实显示、admin 无部门建单 422 如实显示、范围外申请 404、requester 读 /budgets 403、SSE 流式/停止（1 次流请求不重试）/done 帧前 EOF 报「正文不完整」。**实测发现（待确认，未改业务代码）**：① submit 无 owner 守卫——finance 可提交 requester 的草稿（200；对照 submission-preview 非本人 403）；② 试点建单表单不支持品类必填表单（purpose）与明细输入，纯 UI 产不出可提交草稿（有预算品类建单 422；无预算品类提交 422）；③ SSE 停止后会话失效——同会话再问报「会话不存在」（如实显示）；④ 客户端路径续期后 RSC 头部不刷新（登出按钮不可见，需手动刷新）；⑤ 工作台 access 过期不触发续期（account null 短路，无 RenewOn401）。Next 生产服务器仍在 :3000 后台运行（被回收时：`cd next-pilot && npm run start`；后端 8000 与 db 正常）。矩阵测试数据待清理审批：title 前缀「试点写操作验证-测试数据」共 22 张（12 张 IN_APPROVAL 含预算预留 ¥12,000、5 张带明细 DRAFT、7 张早期无明细 DRAFT），另 requester 名下 chat 会话含本次新增约 4 个；testdata_cleanup.py 现有前缀模式不覆盖，清理方式待用户确认。
- **主业务提交/撤回授权修复 ✅（2026-12-04 P1，用户定性为非有意设计）**：`submit`/`withdraw` 此前经 _do_transition 只做可见范围读取 + 状态机检查，可见范围大的角色（FINANCE 等）可提交/撤回**他人**申请（浏览器矩阵实测 finance 200；预演 403、正式 200 语义分裂）。修复：_do_transition 第 0 步加 owner 校验（可见但非本人 403 FORBIDDEN；范围外仍 404 不暴露存在性），抽 _require_visible_and_owned 供 _require_own_draft 复用（404/403/DRAFT-409 三道门语义不变）。TDD 先行：新增 [test_submit_withdraw_authorization.py](backend/tests/test_submit_withdraw_authorization.py) 5 用例（finance 提交他人 403、范围外 404、本人 200、finance 撤回他人审批中 403、本人撤回精确释放预留到基线；拒绝路径 8 表行级快照含 approval_flows 一字不变）。契约：submit/withdraw 补 403 描述，openapi.json 重导出 + 前端生成 + next-pilot 拷贝同步。后端全量 1092 passed；Ruff（app/tests/scripts 口径）/Mypy/import-linter 全绿。**完整 14 步回归退出码 0（2026-12-04 19:1x 实测：1092 pytest、冒烟 19/19、探针 22/22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁、清理干净）**；接缝⑧首次因 LLM 抄错单号 flaky 失败，探针单跑 22/22 后整轮复跑即绿（模型非确定性，非代码缺陷）。
- **矩阵测试数据清理 ✅（2026-12-04，全部走正常业务路径，无数据库直删）**：22 张「试点写操作验证-测试数据」全部终结——12 张 IN_APPROVAL 由 requester 本人撤回（WITHDRAWN，正是修复后 withdraw 的正常路径）、10 张 DRAFT 丢弃（DISCARDED）。验证：活跃前缀计数 0、预算预留精确恢复基线（[0, 580000] 分）、finance 视角相关审批任务 0。purchase_requests 保留 WITHDRAWN/DISCARDED 历史单（事件只追加、无删除端点，未做 DB 直删）。chat 会话后端无删除端点，本次矩阵新增 3 个存证 ID：20d7361e、3082ad30、fd4852d7（title「并发续期计数验证（矩阵）」）。以后矩阵数据按用户约定改用清理器可识别的固定前缀。
- **Next 试点修复与硬门槛 ✅（2026-12-05，范围只动 next-pilot/ 与记录）③④⑤ 完成**：
  ③ **UI 建单能力**：建单表单升级为与主线同口径的三段式——品类（选中后按需拉详情取 form_schema，列表接口不带）→ 动态表单字段（string/number/date，如 purpose 必填）→ 明细行（界面「元」提交「分」，yuanToFen/fenToYuan 补入 [money.ts](next-pilot/lib/money.ts)，只读小计与合计）；详情页 DRAFT 态新增「明细编辑」（整表替换 PUT items，version 乐观锁，保存后 refresh 金额重算）。矩阵 T3/T3b 纯 UI 验证：建单 201 → 金额 ¥1,000 重算 → 改数量保存 → ¥2,000 重算。
  ④ **缺口修复**：(a) SSE 停止后同会话继续——**定性为主业务缺陷**（API 层复现：meta 先回 session_id，客户端中止后会话未落库，再问报「会话不存在」；.tmp/sse_probe.py 证据；会话持久化在流正常结束之后），Vite/Next 同 API 同语义；按「本轮只改 next-pilot」边界未动后端，待用户授权单独修复；矩阵 T6b 以「明确结果、绝不静默伪装完成」记录（两轮分别观察到成功继续与会话不存在，行为随停止时机摇摆，佐证定性）。(b) 客户端续期后 RSC 头部同步：auth-client 续期成功 dispatch AUTH_RENEWED_EVENT，新增 [auth-refresh-sync.tsx](next-pilot/components/auth-refresh-sync.tsx) 监听后 router.refresh()——免 reload 恢复登出按钮（矩阵 T7 实测）。(c) 工作台 access 过期：tasks 请求无条件化、requests 分区 unauthorized 一律 RenewOn401（过期进续期、真无会话由失败态引导登录），矩阵 T2b 实测单飞 1 次、恢复渲染、无死角。
  ⑤ **硬门槛**：[browser-matrix.mjs](next-pilot/scripts/browser-matrix.mjs) 重写为 v3（纯 UI 建单，删除 API 辅助），**43/43 全绿**（原 41 项语义 + UI 完整链 + 金额重算 + 工作台恢复 + 头部刷新 + owner 403 转正 + SSE 定性）；证据 [browser-matrix-2026-12-05.log](next-pilot/browser-matrix-2026-12-05.log)。**完整 14 步回归退出码 0（2026-12-05 11:4x：1092 pytest、ruff+mypy、前端三件套、冒烟 19、探针 22、浏览器 28、知识库 6/6、窄屏 21/21、AI 门禁、清理干净）**。矩阵测试数据按业务路径终结（撤回/丢弃），活跃 0、预留基线恢复；本轮 chat 会话 8 个存证 ID（后端无删除端点）。
- **SSE 会话持久化边界修复 ✅（2026-12-05 P1，主业务）**：chat 流的「get-or-create 会话（含归属校验）→ 取上一轮上下文 → 写用户问题」三步从请求事务拆入独立事务立即提交（[_persist_session_seed](backend/app/application/coordinators/knowledge/qa.py)，[_ensure_session](backend/app/application/coordinators/knowledge/sessions.py) 参数化 repo）；客户端中止只回滚「回答」，meta 里发给前端的 session_id 从此真实存在。TDD：新增 [test_chat_session_persistence.py](backend/tests/test_chat_session_persistence.py) 4 用例（meta 时已入库/同会话继续不报错不重复建/跨用户拒绝/正常完成语义不变；ASGITransport 无法模拟中止回滚——中止语义由真服务 .tmp/sse_probe.py 端到端验证：中止后会话在列表、同会话再问 200 正常继续）。后端全量 1096 passed；Ruff/Mypy/import-linter 全绿；**完整 14 步回归退出码 0（2026-12-05 12:1x）**。Vite 与 Next 同受益（非 Next 成本项）。未完成回答不伪装 done 的前端语义不变。
  - 后续顺序（用户 2026-12-05 四步计划）：① ~~SSE 会话持久化修复~~ ✅（a852f02）→ ② ~~同口径性能实测~~ ✅（[perf-2026-12-05.md](next-pilot/perf-2026-12-05.md)：可读时间同量级、Next LCP 系统性劣化、/api 请求数 8-11→0-1、传输与 Node 内存计入成本）→ ③ ~~迁移成本评估~~ ✅（复用/改写清单见报告§三）→ ④ ~~决策报告~~ ✅（[迁移决策报告-2026-12-05.md](next-pilot/迁移决策报告-2026-12-05.md)，a8e1aba；2026-12-08 已采纳）。**结论：保留 Vite 主线；已验证的路由懒加载优化已于 2026-12-08 落地；Next 不进入迁移候选、保留为 RSC 参考实现。**
- 环境事实：本会话 DSH 的编辑类工具（tools.edit / ops_edit_file）结果负载会间歇性毒化 run_code 输出序列化（副作用已生效但整程序报 lossless JSON 失败）；已改用 write 全量替换 + 单独 bash 规避，记入决策报告附录。2026-12-04 补充：agent-browser 0.45.0 CLI 本体命令（--version/skills/session id）可用，但一切需要 daemon/浏览器的命令静默失败或挂起，`agent-browser … | head` 的管道会被其派生 daemon 继承导致外层等待假死——矩阵改用 Playwright + 系统 Edge；另 run_code 返回值里含 undefined 字段也会报 lossless JSON 失败（同日实测）。2026-12-04 晚补充：空闲约 1.5h 后全栈被回收（Docker Desktop/后端 8000/Next 3000/Ollama 全停）——dev-up.ps1 拉起 db（非正常关机后 healthy 需数分钟 WAL 恢复，轮询即绿）、uvicorn 手动起 8000、ollama.ps1 -Serve 脱离会话独立进程；回归前端构建的 esbuild 清 %TEMP% 被拒，按 RUNBOOK 以 TMP/TEMP/TMPDIR 重定向 .tmp\regression-tmp 解决；接缝⑧为 LLM 抄号非确定 flaky（探针单跑 22/22、整轮复跑即绿）。

**2026-12-02 新计划执行中（用户直接下达）：不再扩张业务模块，按「自包含部署 → OpenAPI 契约 → 组件测试 → 协调者拆分 → 审批边界与全链路跟踪」推进，执行到阶段二完成。临时目录 D:\procurement-app_next。**

**2026-12-04 用户指示的顺序：焦点环收口 → Next.js 试点决策 → 云端模型验证（有真实密钥才启动）→ 公网/运维按需 → 求职材料。焦点环与 Next.js 试点均已收口（见上）；主线保留 Vite 并已落地路由懒加载；云端模型验证仍待真实密钥；公网/运维按需；求职材料待后续集中完成。**

**阶段一（交付与工程基础）已完成；2026-12-02 `回归验收.ps1` 完整 14 步退出码 0：**

1. **自包含部署**：compose 收回仓库（db/迁移/api/web/监控一份文件，删除 `include: ../develop/procurement`）；数据库数据与 WAL 归档同盘改名迁入仓库 `data/`（13 用户 / 15 申请迁后核对一致）；备份默认目录改仓库 `backups/`；补齐 `backend/.env.example`；干净目录 D:\procurement-app_next 全栈容器启动 + 迁移 + 种子 + 健康检查 + 登录/业务读冒烟通过。首装发现并修复：`pg_isready` 不带 `-h` 会在 initdb 临时引导实例上提前判 healthy → 健康检查强制 TCP。
2. **OpenAPI 契约**：`backend/scripts/export_openapi.py` 确定性导出（77 路径 / 88 操作）→ `@hey-api/openapi-ts` 生成 `frontend/src/api/generated`；生成客户端经 `src/api/contract.ts` 绑回 `client.ts` 的 `sendWithRenewal`（Cookie、401 静默续期重放、幂等键不变；`contract.test.ts` 真实 Edge 钉住）；CI 增 contract job：导出+生成后 git diff 有差异即失败（实测「加字段→再生成→diff 出现→还原字节一致」）。
3. **测试与依赖治理**：Vitest Browser + Playwright（系统 Edge）组件测试 8 条（原因必填、提交中禁 Esc/取消、错误保留弹窗、搜索无结果、页码重置、键盘可达）；npm 漏洞 13→0（vitest 5.1.2 / vite 6.4.5 / react-router-dom 7.18.7 / hey-api 0.99 + overrides 钉 js-yaml 与 cross-spawn）；焦点环 CDP 证据脚本交付（7 页走查、39 个机器疑似点），**人工判定待用户**。

前端两轮改版（同日早前完成）与依赖明细的验收记录移入 [PROGRESS.md](PROGRESS.md)。

**阶段二进行中（2026-12-02 晚）：**

- **二.1 ✅**：KnowledgeCoordinator 2528 行拆为 `coordinators/knowledge/` 包（agent/documents/qa/sessions/usage 五 Mixin + _core 声明 + _impl 组合），附件从 PurchaseCoordinator 独立为 `attachments.py`，Settlement 拆为 invoices/payments/refunds 三 Mixin + settlement_core 声明 + settlement_shared 常量与响应构造；后端全量 1041 通过。
- **二.2 ✅**：`check_reachability` 改策略驱动探针（阈值提取 + T-1/T/T+1 边界三点 + 重复角色检测），修复「高但可达」误报；引擎测试 30/30。
- **二.3 ✅**：新增 `test_rejection_side_effects.py`（403/404/409/422 行级 JSONB 快照证明数据不变 + 拒绝上传不留文件）与 `test_query_plans.py`（enable_seqscan=off 断言三条热查询命中预期索引 + 详情语句数不随明细行数增长）。
- **二.4 ✅ 代码完成**：新增只读接口 `GET /api/v1/requests/{id}/tracking`（domain/tracking.py 纯函数派生五档状态 + tracking_repo 读模型 + tracking 协调者 + 边界注册），场景验收 5/5（正常/DRAFT/发票作废阻塞/已完成/越权 404）；前端申请详情页已接「全链路」面板（api.tracking + TrackingStages 组件 + 分区与导航项），tsc/vitest/build 全绿。
- **二.5 ✅ 收尾回归解除（2026-12-03）**：C3 卡点根因是 `catalog_repo.list_budgets` 排序 `year, id`——id 是随机 uuid，同年度内顺序等价随机，203 条预算分 21 页，新建行几乎永远进不了第一页；此前能过只是第一页恰好有别的 ¥1,000.00 行的侥幸，昨晚测试数据把第一页变成全 ¥50,000 行后暴露为确定性失败（与 react-router/vite 升级无关）。修复：排序改 `year DESC, created_at DESC, id DESC`（新建在最前，与看板「新年度在前」同语义）+ C3 断言改按行检查（同 C9 2026-11-05 的教训，旧「body 含金额」弱断言会假通过）。环境事实：接缝⑧（Agent 带单号）在 Ollama 进程未运行时以空回答失败，RUNBOOK 前置条件已补。

- **焦点环收口 ✅（2026-12-04，用户直接下达本轮任务）**：12 类页面键盘逐站走查 + 截图人眼判定完成（[清单第三节](docs/焦点环人工走查清单.md)记录表）；复核 2026-12-02 点名的 39 个机器疑似点（收敛 6 类；旧「solid 0px」读数为采集时序伪象）。判 N 修复 3 处并复验可见：①侧栏品牌链接深底环对比不足 ②窄屏顶栏导航白环白底不可见（App.tsx 两处自适应环色 `focus-visible:outline-primary md:…outline-sidebar-fg`）③chat 输入框 `outline-none` 抵消全局环（Chat.tsx 移除）。Enter/Space 可取消操作全执行（新增/停用弹窗、行内改总额开→取消、看切分、更多操作下拉、履约抽屉、会话选择、密码显隐）；写操作（同意/驳回/认领/删除/登记收货等）按规则不触发——未认领任务详情只显示「认领」。**完整 14 步回归退出码 0（2026-12-04 实测；首次运行撞上 Postgres 12:31 恢复窗口报 asyncpg CannotConnectNow，属宿主机资源类已知问题，复跑即绿）**。逐站证据 browser-screenshots/焦点环走查/（git 忽略，本地保留）。

提交基线：2026-12-03 已按七组完成阶段一/二分组提交（第六组为文档，第七组为浏览器自检 C9/A7 按行断言修复；本地 `master` 领先 `origin/master`，**未推送**——推送等用户指示）；此前基线 `07424c3`。最终提交态完整回归退出码 0。

求职定位不限定 Agent 岗：以后端工程和完整业务闭环为主线，全栈/前端均可，AI 为可选加分项。

## 二、业务基线

- 已完成：M0–M11、M13–M18、阶段 1–9/11–12、H-001–H-007、H-009、前端 2.0 计划一、提交预演、内控证据包、采购内控深化 A/B/D0/C/D，以及决策语义阶段 1/2。
- 未做：M12 桌面/移动端、阶段 10 线上实例、前端计划二。
- 开放残余：Agent C-04/I-04、真云端 LLM 未验证；焦点环 #14 已于 2026-12-04 关闭（判定完成 + 3 处修复）。详见 [RISKS.md](RISKS.md)。
- 启动脚本 #27/#28 已在 2026-12-01 修复：数据库入口只起 db，失败路径非零退出。
- `seed_demo.py` 已在一次性数据库 `procurement_seed_iso_20261201` 取得端到端证据：空 schema 迁移后 12 条 DEMO 数据状态、明细、预算和事件一致；重复执行指纹不变；`--purge` 后 DEMO 标识全 0；隔离库已删除。

阶段验收与复盘见 [PROGRESS.md](PROGRESS.md)，当前需求与候选见 [REQUIREMENTS.md](REQUIREMENTS.md)。

## 三、当前规模与验证

| 维度 | 当前值 / 最近一次证据 |
| --- | --- |
| 后端 / 前端源码 | 162 个 `backend/app` `.py` / 92 个前端 `.ts,.tsx`（含生成契约目录），2026-12-12 复核 |
| 数据表 / 迁移 | 36 张业务表 / 39 个迁移，head `c9d8e7f6a5b4` |
| HTTP 接口 | 86 条路径 / 97 个操作 |
| 最近完整 14 步回归 | **2026-12-12 18:03 I-03 建单引导最终态：退出码 0**；后端 1191、Ruff/Mypy 162 文件、前端 tsc/Vitest/生产构建、冒烟 19/19、探针 22/22、浏览器 28 项、知识库 6/6、窄屏 21/21、AI 门禁 113 条通过、清理干净 |
| 2026-12-01 分层复核 | 后端 unit 676 + integration 366 通过；Ruff/Mypy、前端 tsc、46 条 Vitest、Docker 生产构建通过 |
| 2026-12-01 启动脚本复核 | 默认 `dev-up.ps1` 只起 db；停掉 api/web 容器后本机双端冷启动退出码 0；`/health/ready` 为 up。前端启动失败、8000/5173 被错误服务占用、db 停止均退出码 1；PowerShell 5.1 正常路径和 `启动-数据库.bat` 均退出码 0。未跑完整回归 |
| 2026-12-02 前端改版复核 | 窄屏 21/21、浏览器 28/28、知识库实测 6/6 单独通过后，`回归验收.ps1` 完整 14 步退出码 0（冒烟 19/19、探针 22/22、AI 门禁 113 条 recall 0.95/mrr 0.90、清理干净）。同步改动：自检断言随账号区中文角色与侧栏 240px 更新（浏览器 A4/B1、窄屏 B7、m11 问句取 paragraphs[0]） |
| 2026-12-02 启动脚本复核 | `启动项目.bat` 全链路（dev-up → start.ps1 新窗口）实测退出码 0：后端/前端 [OK]、数据库 up，子窗口稳定存活。`run-api/run-web` 输出落盘 `logs\*.latest.log`；`start.ps1` 失败时把日志尾部贴进主窗口，子窗口加 `-NoProfile`。同日上午用户双击出现的双端未就绪未能复现；已排除容器自启、端口排除范围、依赖缺失、全局环境变量、脚本语法因素 |

文档改动不把这些历史数字改写成新的完整回归结论；需要当前完整证据时重新运行回归。

## 四、下一步

**截至 2026-12-12 18:03：I-03 显式建单引导已完成并通过同集评测与完整回归。I-04 历史数据与 10 条孤立反馈继续只读，清理仍需单独确认。T-03/C-04/I-04 Agent 残余保留，不再把 I-03 当开放风险。未启动 H-010、云端模型、KV 或新架构；服务器、部署、展示和招聘仍排在最后。**

0. **当前专项：`plan1.md` 阶段 0–6 全部完成并通过当前提交态完整回归。后续只有明确后置项（KV、云端部署、招聘展示等），需用户另行指定。历史六步计划已完成（见「一、当前专项」）**：
   - **第 0 步 ✅ 完成**：REQUIREMENTS 阶段二对齐 + 可达性遗留行移除；RISKS/RUNBOOK 按性质记账（沙箱 TEMP、WAL PANIC、归档卡死修复）；`.vitest` 已 ignore、`frontend/public/favicon.svg` 核对为自有图标保留入库；`D:\procurement-app_next` 已删；改动按七组提交完毕（07424c3 → 94c4090，共 8 个本地提交，**未推送**）；提交态完整回归退出码 0（14:56 实测）。
   - **附带修复 ✅**：C3 根因（预算列表排序 year+随机 uuid）修复；浏览器自检 C3/C9/A7 三处弱断言改按行（toast 先于 refetch 落地会假通过，实测踩到）；WAL 归档器自迁移起被旧 timeline 段+陈旧 `.ready` 卡死，已修复并恢复推进（`data/archive/premigration/` 存旧段，950 个积压 `.ready` 随 60s 超时逐步排干）。
   - **第 1 步 ✅ 完成（fbefaf2，12-03）**：import-linter 2.17 装通（默认索引直连会挂死，走清华源 + 离线 wheel 方案）；基线绿（182 文件/1066 依赖，domain 契约 KEPT）；必然违约样本探针 `scripts/import_linter_probe.py` PASS；lock 钉版 import-linter==2.17；CI 后端作业 mypy 后加 `lint-imports`；RUNBOOK 2.3.1 记录用法与 GBK 编码坑（INI 必须纯 ASCII）。
   - **第 2 步 ✅ 完成（12-03）**：端口审计结论 = 全部 84 个端口方法 Protocol/View 隔离、零 ORM/Session 泄漏（分类：已隔离，保持不变，不机械复制 DTO）；补行为证据 `tests/test_port_isolation.py`（Session 关闭后创建/列表返回值读全部协议字段零语句，2 passed）；查询数不随明细增长已有 test_query_plans 证据。
   - **第 3 步 🔶 批次 1/5 完成（a96cb58 + 8f2f016 + 回归退出码 0，12-03）**：Catalog/Budgets 类型改由生成供给；后端契约同步收紧（version 必填、kind Literal、approval_policy 结构化、parent_id 必填可空、看板行补真实 version）；tracking 入约（78 路径/89 操作）。⚠️ 运维事实：回合长空闲会回收 DSH 后台作业——Ollama 改为脱离会话的独立进程启动。
   - **批次 2 ✅ 完成（65ab850 + 回归退出码 0，12-03）**：requests/approvals/attachments 响应词表全部 Literal / domain StrEnum（status 12 值、urgency、task status 5 值、mode、role、flow status、attachment kind、event from/to_status）；client.ts 十一个类型改生成别名；Home.tsx submitted_at 适配可选化；后端域测试 97 通过、vitest 56/56、build ✓。批次 2 完整回归退出码 0（12-03 晚）。
   - **批次 3 ✅ 完成（回归退出码 0，12-03）**：Fulfillment/Settlement 全部状态类响应字段改封闭词表；`domain/enums.py` 补 Payment / Order / Receipt / Invoice / MatchIssueCode StrEnum，发票与匹配常量改由枚举派生；OpenAPI 同步导出，Fulfillment/Settlement 手写类型改生成别名，作废发票响应用 `InvoiceVoidedOut`。新增 15 字段契约测试（15 passed）；TDD 红灯确认裸 `str` 值域为空。原盘点“4 + 8”是遗漏口径：实际状态类字段为 fulfillment 4 + settlement 11；`NO_RECEIPT` 也补进前端旧词表。批次 3 完整回归退出码 0（12-03 19:48 实测）。
   - **批次 4 ✅ 完成（回归退出码 0，12-03）**：7 处裸露词表全部入约——sourcing 申请/报价 status、policy coverage status 与 deviation kind/level、Agent run response status、knowledge doc status；domain 补 `QuotationStatus`、`PolicyCoverageStatus`、`DeviationKind/Level`、`AgentRunStatus`、`KnowledgeDocStatus`，旧常量改枚举派生。前端 sourcing/policy/AgentRuns/Knowledge 对应类型改生成供给；Agent 工具行为、知识索引与审计范围未改。契约测试扩到 22 passed，专项 180 passed，完整回归退出码 0（12-03 20:05 实测）。
   - **批次 5 ✅ 完成（回归退出码 0，12-03）**：Auth / Chat 普通契约收口。`UserOut.roles` 改 8 值 `UserRole`，历史消息 `role` 改 `ChatMessageRole`，Ask 的 `agent_stop_reason` 收进实际 6 值词表，确认草稿响应 `status` 钉 `DRAFT`。`Account`、会话列表、历史消息和确认草稿响应改生成类型；SSE 继续走 `lib/sse.ts` + 流式读取，Auth Cookie、401 静默续期、原请求重放和流式停止行为不变。契约测试 26 passed，Auth/Chat/tokens 专项 86 passed，SSE/续期前端专项 20 passed，完整回归退出码 0（12-03 20:50 实测）。
1. **阶段二已完成（2026-12-03）**：阻断解除 + 完整 14 步回归退出码 0；复盘见 [PROGRESS.md](PROGRESS.md)。
2. ~~用户侧待办：焦点环人工判定~~ ✅ 已完成（2026-12-04，见清单第三节）。Next.js 受控试点与 Vite 路由懒加载也已收口（2026-12-08，见「一、当前专项」）。
3. 提交基线：阶段一+二已分组提交（`07424c3` → `8f2f016`，12 个本地提交，**未推送**——推送等用户指示）。

## 五、运行与证据入口

```powershell
# 启动核心系统
.\scripts\dev-up.ps1 -WithApi -WithFrontend

# 完整回归；前置清理、Ollama 与容器注意事项见 RUNBOOK
.\scripts\回归验收.ps1

# 纯文档改动
node scripts\检查文档链接.mjs
```

- 本机可使用 PowerShell 7：`pwsh.exe`，2026-12-01 实测 7.6.6。
- AI 功能需要 Ollama；后端为容器时使用 `.\scripts\ollama.ps1 -Serve -Container`，该模式会暴露到局域网。
- 配置放在 `backend/.env`；完整配置与环境事实见 [MAP.md](MAP.md)，操作细节见 [RUNBOOK.md](RUNBOOK.md)。
- 历史全文与冻结快照从 [docs/history/README.md](docs/history/README.md) 检索，不按顺序阅读。
