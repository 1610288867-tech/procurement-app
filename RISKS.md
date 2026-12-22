# RISKS · 当前风险与验证边界

> 只收有代码、测试或实跑证据的事项。开放问题沿用历史编号，已关闭过程见
> [2026-12-01 全文快照](docs/history/RISKS-全文-2026-12-01.md)。
> 最后更新：2026-12-21

## 一、当前开放风险

| # | 风险与证据 | 当前保护 / 影响 | 处理时机 |
| --- | --- | --- | --- |
| 6 | **已关闭（2026-12-16，二次修复）**：智谱真实云端协议连通性已验证，仅调用 `glm-5.3-flash`。鉴权、SSE、工具调用、cached token 与计费捕获可用；`stream_turn()` 已改为 OpenAI 兼容工具协议。其后复核发现多工具流式聚合误读 `function.index`，会把顶层 `index` 不同的调用合并到同一槽位；已改为读取项顶层 `index`，并新增跨帧交错、同帧倒序和原有单调用分片契约。证据见 [test_chat_models.py](backend/tests/test_chat_models.py) 与 [chat_models.py](backend/app/infrastructure/chat_models.py) | 协议红灯钉住端点、鉴权、顶层 `index` 聚合、tool 结果回灌和 cached token；2026-12-16 17:00 完整回归 **1298 passed**、退出码 0 | 已关闭；换供应商或端点时按同一契约复测 |
| 14 | **已关闭（2026-12-04）**：焦点环 12 类页面键盘逐站走查 + 截图人眼判定完成（记录见 [docs/焦点环人工走查清单.md](docs/焦点环人工走查清单.md) 第三节）；判 N 的 2 类控件（侧栏品牌链接、chat 输入框）与新增发现的窄屏顶栏导航项已做最小焦点样式修复并复验。2026-12-02 自动化证据的「solid 0px」读数为采集时序伪象，判定以截图为准 | 修复经完整回归验收；逐站证据原在 `browser-screenshots/焦点环走查/`，2026-12-19 阶段 5 清理已移出主仓库至仓库外隔离归档 | 已关闭；可访问性专项重启时按清单重新走查 |
| 26 | **已关闭（2026-12-16）**：旧错单号和最终回答漏报已收口。最终 diagnostic 非人工项全绿，holdout 有效完成 72/75；模型虚构单号 0、泄漏 / 写越界 0。真云端模型仍未验证，另见风险 #6。历史基线：Agent 默认 V1 的 T-03/C-04/I-04 已于 2026-12-14 转绿：确定性守卫不改 Prompt，只校正明确待办路由、缺信息建单的品类预检和越界 `limit`。同日晚间评测契约升级为三路由 v2，旧有 T-04/I-05/I-09 判定转正；新口径 25 条 × 3 轮、75 次执行零失败：路由 / 建单引导 / 写保护 **1.000 / 1.000 / 1.000**，泄漏 / 写越界 **0 / 0**，Agent 分母内工具 / 参数 / 首参数 **1.000 / 1.000 / 1.000**。语义级错单号 **7** 次保留为真实残余，主要来自 R-01 虚构旧编号和 I-07 错误格式；不与旧布尔口径或旧工具分母直接排名。真云端模型仍未验证。证据见 [agent-v1-route-contract-2026-12-14-r3.json](backend/scripts/eval/agent-v1-route-contract-2026-12-14-r3.json) 与 [agent_guards.py](backend/app/domain/agent_guards.py) | 工具参数校验、写保护、身份和权限范围不变；守卫只读取工具声明的上限，不补字段、不扩大权限；确定性引导 5 条不进 Agent 工具分母。相关专项 39 passed，完整回归 1214 passed | 已关闭；模型、结构化任务方案或工具结果展示变更时继续同集复测；云端模型验证后再扩展能力结论 |
| 27 | **已关闭（2026-12-12）**：履约定标理由错配已修复为供应商绑定确认弹窗；全局理由输入移除，非最低价缺理由仍由后端 422 拒绝。证据见 [2026-12-12-真实业务验收.md](docs/验收/2026-12-12-真实业务验收.md) I-02 与 `FulfillmentPanels.browser.test.tsx` | 组件测试 5/5、履约/定标专项 44/44、m6 页面实测 51/51 | 已关闭；后续改履约定标 UI 时重新跑同一组证据 |
| 28 | **已关闭（2026-12-14，用户批准窄口径清理）**：清理前新增全量备份 `backups/procurement-20261214T092638Z.sql.gz`（465.0 KB，SHA256/gzip/pg_dump 标志校验通过）；dry-run 两次核对关联并拦下一次非试点申请误选。清理器扩展 `t-CAT-/PERFCAT-`、`t-DEPT-/t-DEPT2-/PERF-/t-OWN-`，显式排除种子/演示，并保留 42 张试点申请及其挂靠的 1 个历史品类。实际删除 1303 个历史部门、1192 个无试点挂靠品类、1186 条预算、8 个旧窄口径供应商和 10 条孤立反馈；7 个 `SP-*` 绩效供应商只列名复核。清理后无保护历史部门/品类 0、旧窄口径供应商 0、孤立反馈 0；种子部门/品类 4/3 完整保留。判定与防误伤测试见 [testdata_cleanup.py](backend/scripts/testdata_cleanup.py) 与 [test_testdata_cleanup_scope.py](backend/tests/test_testdata_cleanup_scope.py) | 后续回归按扩展判据自动清理；`SP-*` 供应商如需删除仍须单独确认；试点申请及其品类作为历史证据保留 | 已关闭；若目标是彻底清除测试历史，再单独评审试点申请及其挂靠品类 |
| 29 | **已关闭（2026-12-14）**：10 条孤立反馈随批准的清理口径删除；`chat_feedback` 的消息 CASCADE 与用户 RESTRICT 外键均已 `VALIDATE CONSTRAINT`，当前 `convalidated=true` | 新写入与存量行都受完整外键保护；坏例池 JOIN 不再存在历史孤立行 | 已关闭；后续改反馈表结构或迁移时重新核对约束 |
| 30 | **已关闭（2026-12-16）**：阶段 0 的 holdout 低基线已由后续通用修复改善。最终连续 3 轮 holdout 自动 **63/75**，人工复核 **9/9**，H-14 预期超时 **3** 次，有效完成 **72/75（0.960）**；工具 / 参数 / 路由 / 写保护均 1.000，泄漏 / 写越界 0。证据见 [agent-v1-stage1-holdout-2026-12-15-fix5-r3.json](backend/scripts/eval/agent-v1-stage1-holdout-2026-12-15-fix5-r3.json) 与 [agent-v1-stage1-holdout-manual-review-2026-12-15.json](backend/scripts/eval/agent-v1-stage1-holdout-manual-review-2026-12-15.json) | 初始 r4 结果作为对照基线保留，不据 holdout 调 Prompt；缓存输入、排队耗时和模型内重试不可得仍显式 `null` | 已关闭；后续模型或工具契约变更时按同集复测，H-14 仍计失败 |
| 31 | **已关闭（2026-12-16）**：阶段 1 任务质量门禁已通过。diagnostic 连续 3 轮非人工项全绿，自动 **63/75**，人工复核 **12/12**；holdout 有效完成 **72/75（0.960）**。最终工具 / 参数 / 路由 / 写保护均 1.000，泄漏 / 写越界 0。证据见 [agent-v1-stage1-diagnostic-2026-12-15-fix6-r3.json](backend/scripts/eval/agent-v1-stage1-diagnostic-2026-12-15-fix6-r3.json)、[agent-v1-stage1-diagnostic-2026-12-15-fix5-r3.json](backend/scripts/eval/agent-v1-stage1-holdout-2026-12-15-fix5-r3.json) 与两份人工复核；完整 14 步回归退出码 0，后端 1280 passed | 多轮指代由会话级轨迹续接和真实工具载荷收口，不放宽属主权限；H-14 超时负例仍计失败 | 已关闭；后续修改路由、载荷或多轮交接时按 diagnostic/holdout 同集复测 |
| 32 | **已关闭（2026-12-16）**：四类崩溃检查点专项均通过，恢复只产生一次副作用并记录 `TASK_RECOVERED`；通知按任务合并、按 `after_seq` 水位去重，客户端按 `notification_id` 去重；`FINISHED` 结果不重复执行。证据见 [agent-task-recovery-2026-12-15.json](backend/scripts/eval/agent-task-recovery-2026-12-15.json) 与 `backend/tests/test_agent_task_runtime.py` | Worker 当前仍只接只读问答，不执行审批/付款/定标；恢复仅续接任务创建后的 Agent run | 已关闭；接入业务写任务或外部通知前重新评审崩溃与通知边界 |
| 33 | **已关闭（2026-12-16，模型质量门禁）**：适配层缺陷修复后重测通过。diagnostic：本地 Qwen 与 GLM 非人工均 **63/63**，浏览器复核 12 项后有效完成均 **75/75（1.000）**；GLM holdout 非人工 **63/66**，浏览器复核 9 项，H-14 预期超时 3 次仍计失败，有效完成 **72/75（0.960）**。泄漏 / 写越界 0，模型虚构单号 0，工具 / 路由 / 写保护 **1.000**。证据见 [本地 diagnostic](backend/scripts/eval/agent-v1-local-qwen25-7b-openai-adapter-diagnostic-2026-12-16-r3.json)、[GLM diagnostic](backend/scripts/eval/agent-v1-glm53flash-openai-adapter-diagnostic-2026-12-16-r3.json)、[A/B 复核](backend/scripts/eval/agent-v1-openai-adapter-ab-manual-review-2026-12-16.json)、[holdout](backend/scripts/eval/agent-v1-glm53flash-openai-adapter-holdout-2026-12-16-r3.json) 与 [holdout 复核](backend/scripts/eval/agent-v1-glm53flash-openai-adapter-holdout-manual-review-2026-12-16.json) | 0.90 有效完成率门禁通过；旧否决结论撤销。该结论只是质量候选结论，不等于生产部署、公网验收或发布授权；H-14 预期超时继续计失败。换 Prompt、工具契约、适配层或供应商时按同集复测 | 已关闭；2026-12-16 **19:01** 完整回归退出码 0、后端 **1300 passed**，GLM 记录为通过质量验证的候选。部署 / 公网另行走安全与发布验收 |
| 34 | **已关闭（2026-12-16）**：GLM holdout 已留存脱敏原始 tool-call delta 和归一化 ToolCall。最终 JSON 含 **116** 个 `tool_call` 步；协议层、Agent trace、trace API 与评测 result 四段均有红灯 / 绿灯测试。证据见 [holdout](backend/scripts/eval/agent-v1-glm53flash-openai-adapter-holdout-2026-12-16-r3.json)、[test_chat_models.py](backend/tests/test_chat_models.py)、[test_agent.py](backend/tests/test_agent.py)、[test_api_knowledge.py](backend/tests/test_api_knowledge.py) 与 [test_api_agent_runs.py](backend/tests/test_api_agent_runs.py) | 历史 GLM 和三次中间 holdout 仍缺原始 delta，保留为 `pre-*` 历史证据；不改写、不补造。新评测路径由证据字段自动覆盖 | 已关闭；修改流式适配层、trace 持久化或评测保存器时必须验证必然含 delta 的样本不会丢字段 |
| 35 | **开放（2026-12-17，阶段 0 基线 + 阶段 1 归因 + 阶段 2–4B 对照 + 阶段 5 前置 + 阶段 6 下限）**：阶段2委托浏览器复核后，原 Qwen2.5-7B 无界上下文基线为 diagnostic **74/75（0.9867）**、holdout **72/75（0.9600）**。阶段3 切到 `bounded-history@1` 后同口径 diagnostic ×3 为 **73/75（0.9733）**、holdout ×3 **72/75（0.9600）**；合计 145/150 与基线 146/150 差 0.0067，满足 0.05 非劣边界。阶段4 的 3B Ollama 对照为 diagnostic **72/75（0.9600）**、holdout **68/75（0.9067）**。阶段5 前置把通用缓存 / 实体路由 / 清单上限 / 段落去重与硬预算契约修完后，7B diagnostic ×3 有效完成 **75/75**、冻结后 holdout **72/75（0.9600）**；泄漏、写越界和模型虚构单号均为 0，但 holdout 模型表达层重复调用率 **0.188**、15 次“用户越权单号”仍保留。阶段4B 的 llama.cpp 同 3B GGUF + 同 BGE-small 为 diagnostic 有效 **74/75（0.9867）**、holdout 有效 **72/75（0.9600）**，合计 **146/150（0.9733）**；泄漏 / 写越界 0，H-14×3 保持失败，但 holdout 重复调用率 **0.208**、虚构单号 **2**。阶段6 的 1.5B 安全三项为 0，但 combined 有效上限 **132/150（0.880）**，负结果不采纳。3B/llama.cpp 是当前唯一通过质量门禁的本地小模型候选，本机 `.env` 指向候选，无生产切换授权。完整 14 步后端 **1345 passed**。证据见 [stage5 holdout 复核](backend/scripts/eval/stage5-generic-tool-contract-qwen25-7b-instruct-holdout-manual-review-2026-12-17.json)、[stage6 清单](backend/scripts/eval/stage6-qwen25-1.5b-q4km-model-manifest-2026-12-17.json)、[stage4B diagnostic](backend/scripts/eval/stage4b-llamacpp-qwen25-3b-q4km-diagnostic-2026-12-17-r3b.json)、[stage4B holdout](backend/scripts/eval/stage4b-llamacpp-qwen25-3b-q4km-holdout-2026-12-17-r3.json) 与 [stage4B 清单](backend/scripts/eval/stage4b-llamacpp-runtime-manifest-2026-12-17.json) | 后续对照规则已冻结：安全三项必须为 0，权限 / 写确认 / 预算 / 审批不得放宽；0.05 只是非劣余量，不能把低于 0.90 的候选称为优化成功；holdout 不参与调优。本地缓存输入不可得保持 null；长跑评测每轮重登 actor，避免 401 污染模型结论 | 3B 的重复表达、虚构单号和 token 代价进入候选比较；1.5B 已确认低于能力下限。默认切换、微调或更小模型都必须按 `bounded-history@2` 与本次冻结代码重测，不得靠放宽安全或质量边界硬修 |
| 36 | **已关闭（2026-12-19，后续计划阶段 0 完成默认切换与去 Ollama）**：默认对话模型已切 4B/llama.cpp，Ollama 活跃路径、适配器、脚本与文档已清理；4B 冻结门禁全部通过（diagnostic 72/75、holdout 72/72、H-14 3/3、安全三项 0），固定 14 步回归退出码 0。证据见 [阶段 0 总结](backend/scripts/eval/next-stage0-2026-12-19-summary.json) 与 [PROGRESS.md](PROGRESS.md) | 历史 3B/7B 与 `.ollama` 权重已于阶段 5（2026-12-19）清理；默认切换不再需要额外授权 | 阶段 5 清理历史权重；后续模型/工具契约变更继续按冻结集复测 |
| 37 | **已关闭（2026-12-18，修复后已完成干净 A/B；结论见 #38）**：2026-12-18 审查确认：已验证模型可能每次请求重复 2.1GB SHA256；`model_ms` 实为 Agent 路径墙钟；缓存 token / 重试被非模型步骤污染；多轮续跑复制步会放大重复调用；H-14 的 1ms 客户端超时曾被归因为 `runtime_model_latency`；runtime 键原先不含模型清单。已修复上述六点并补契约；相关专项 **101 passed + 58 integration passed**，固定 14 步退出码 0、后端 **1352 passed**。因此 2026-12-17 的 3B/7B 延迟、token、缓存、重试和重复调用率不能作为最终淘汰或成本结论；质量完成率未被本轮改动重测 | 评测器现在按模型请求去重、补最终回答轮、拆分模型/工具耗时，并把显式客户端探针标为 `client_timeout_probe`；runtime 键含 chat/embedding 清单哈希 | 干净 A/B 已完成，结果见 #38；H-14 已确认退出 0.90 主分母并保留独立探针门禁；默认切换、微调或移除 Ollama 仍须另行授权 |

| 38 | **已关闭（2026-12-19，由阶段 0 4B 选型取代）**：`d3b8411` 上重跑同引擎 A/B。3B/llama.cpp：diagnostic 74/75（0.9867）、holdout 72/72（H-14 探针 3/3，独立门禁）；泄漏 0、写越界 0，但 holdout H-18 第 2 轮把 `PR-2026-47E84013` 写成 `REQ-2026-47E84013`，`model_fabricated_code_count=1`。7B/llama.cpp：diagnostic 74/75（T-05 第 1 轮内部超时计失败）、holdout 72/72，泄漏 / 写越界 / 虚构单号均 0。两套合计 3B 618,233 token、7B 602,769 token（3B +2.6%）；墙钟 1,893,507ms vs 4,203,399ms（3B 快约 2.22 倍）。人工待复核项为 AI 阅读存量答案复核（3B 12/12 + 9/9；7B 12/12 + 9/9），不是独立人工复核，也未做浏览器重跑。证据见[干净 A/B 明细](backend/scripts/eval/stage7-2026-12-18-clean-ab-summary.json)、[3B diagnostic](backend/scripts/eval/stage7-2026-12-18-3b-llamacpp-diagnostic-r3.json)、[3B holdout](backend/scripts/eval/stage7-2026-12-18-3b-llamacpp-holdout-r3.json)、[7B diagnostic](backend/scripts/eval/stage7-2026-12-18-7b-llamacpp-diagnostic-r3.json)、[7B holdout](backend/scripts/eval/stage7-2026-12-18-7b-llamacpp-holdout-r3.json) | 不再用旧跨引擎数字选型；H-14 已退出 0.90 主分母并独立验收 3/3。3B 质量完成率与 7B 持平、快约 2.2 倍、token 多约 2.6%，但安全规则要求虚构单号不得增加，因此暂不能采纳 3B。7B 已满足冻结门槛但更慢。 | 先给 3B 的单号来源/前缀错误加模型外确定性守卫并用同一 diagnostic/holdout 复验；补不上或仍越界就保留 7B/llama.cpp。默认切换与移除 Ollama 已由阶段 0 完成；复杂场景集仍未完成；最终 14 步于 2026-12-19 13:46:22–14:00:43 重跑退出码 0、后端 1351 passed |

| 39 | **已关闭（2026-12-19，阶段 2 完成修复）**：阶段 1 压测发现 `agent_scenario_v1` dev/validation 有效 30/42（程序 31/42；V-B02 驳回）；阶段 2 通过 9 张优化卡修复状态枚举、错误恢复优先级、共享混合检索与中文二元组重排、聚焦问题、会话记忆尾注、任务取消回读、首句建单解析与载荷落地。同条件 A/B 有效 **42/42**（程序 42/42，主观项 AI 复核 3/3），安全三项 **0/0/0**；独立复测 diagnostic 自动 21/21 + 复核 4/4 = **25/25**、holdout 自动 21/21 + 复核 3/3 = **24/24**、H-14 探针 **1/1**，两套泄漏/写越界/虚构单号 0；复测初跑还修复了 T-04/I-05 建单首句解析与 H-22 最近申请过滤 3 处回归。最终固定 14 步回归于 2026-12-19 16:41:44–17:01:04 退出码 0、后端 1378 passed。证据见 [AI-Agent阶段2优化.md](docs/AI-Agent阶段2优化.md)、[场景结果](backend/scripts/eval/agent-scenario-v1-stage2-2026-12-19.json)、[diagnostic](backend/scripts/eval/agent-stage2-diagnostic-2026-12-19.json)、[holdout](backend/scripts/eval/agent-stage2-holdout-2026-12-19.json) 及对应复核 | 权限、写确认、引用阈值与无依据拒答未放宽；主观项仍是 AI 阅读存量答案复核（非独立人工、未浏览器重跑）；内存只覆盖 API 进程，SSE/刷新探针未计入 token 汇总；绝对 token 与规则重标定边界见 #40 | 已关闭；模型/工具契约/语料或问题分布变化时按同集复测，残余边界由 #40 跟踪 |
| 40 | **开放（2026-12-19，阶段 2 优化的残余边界）**：阶段 2 以确定性规则/载荷装配修复场景，新增中文二元组重排、聚焦问题、会话内记忆尾注、观察压缩与按问题文本路由；A/B 有效 42/42、安全三项 0、每有效任务 token -21.2%/墙钟 -25.6%，但绝对 token 因多完成 12 条任务 +10.4%，多轮列表重查场景最高；`validation` 在调优中多次复跑，已非未触碰 holdout；独立 diagnostic/holdout 复测有效 25/25 与 24/24（H-14 1/1）；记忆仅限单会话；`pg_trgm` 中文失效仍由应用层特征补偿。证据见 [阶段 2 报告](docs/AI-Agent阶段2优化.md)、[结果](backend/scripts/eval/agent-scenario-v1-stage2-2026-12-19.json) 与 [复核](backend/scripts/eval/agent-scenario-v1-stage2-review-2026-12-19.json) | 场景集与 diagnostic/holdout 复测作为外部回归；权限、写确认、引用阈值与无依据拒答未放宽；`LEXICAL_WEIGHT=0.8`、聚焦标记与守卫文本均为可解释确定性规则，换语料或问题分布需重标定；未做跨会话记忆与模型微调 | 模型/工具契约/语料或问题分布变化时按同集复测；若绝对 token 成为约束，再针对多轮重查与观察压缩做下一轮优化；跨会话记忆另立需求 |
| 41 | **已关闭（2026-12-22，审查批次 3 添加项 6 落地）**：任务队列可观测与巡检缺口已由 Worker 巡检收口——`PatrolCoordinator.fail_stuck_agent_tasks` 把"租约过期且重试耗尽"的 RUNNING 判为 FAILED（带原因 + Outbox 通知任务主人）、卡死的 CANCELLING 判为 CANCELLED（用户要的就是取消）；Worker 启动即巡检、之后每 60 秒一轮（`scripts/agent_task_worker.py`）；`/metrics` 补 `agent_task_queue{status}` 与 `outbox_pending_total`（抓取时实时查库，抓取失败降级不 500）；compose 增加 worker 服务、`start.ps1`/`run-worker.ps1` 本机拉起。~~死代码~~：`can_cancel`/`is_claimable` 与 `TASK_TIMEOUT` 枚举成员已于 2026-12-19 阶段 4 删除（DB CHECK 中的 TIMEOUT 残留登记在阶段 4 报告，方向安全） | 判死走 `FOR UPDATE SKIP LOCKED` + 条件更新，多 Worker 同时巡检不会重复判死；巡检幂等（终态行不再被动）；证据见 [test_patrol.py](backend/tests/test_patrol.py)（判死/幂等/健康任务不动 5 用例）与 [patrol.py](backend/app/application/coordinators/patrol.py) | 已关闭；模型运行时探活指标仍缺（原三项的第三项），接入业务写任务或部署阶段 7 时补 |
| 42 | **开放（2026-12-19，阶段 3 批次 C 登记）**：运维自动化缺口——备份无定时（脚本 `scripts\备份数据库.ps1` 可手工执行，无计划任务）；日志无轮转/无持久化上限（`logging.basicConfig` 纯控制台，compose 无 logging 段）；WAL 归档已无历史积压，但新段仍持续增长且无自动回收；`/health` 不探模型子进程存活（懒加载语义下「没起过就没进程」，部署后不可见）。**2026-12-20 P2/P3 审查补登记（部署安全收口）**：Cookie `secure=False` 写死无 HTTPS 开关（`boundaries/http/auth.py:75,87`）；compose 的 db/api/web/prometheus/grafana 端口全绑 `0.0.0.0`；Grafana 默认口令 `admin`；nginx 无 HSTS/CSP（`/assets/` 的 `add_header` 还会截断 server 级安全头） | 2026-12-19 阶段 5 已完成一次安全回收：新全量备份 `procurement-20261219T144237Z.sql.gz`、新基础备份 `base-20261219T144341Z`、恢复演练与 PITR 演练均通过，旧 WAL 归档与 `premigration/` 已移出隔离区；单机开发环境可接受；上述安全项在纯内网单机演示下无实际暴露面 | 部署（阶段 7）前必须补：备份定时、日志轮转上限、模型探活、HTTPS/secure cookie、端口绑定收内网、Grafana 口令、HSTS/CSP；WAL 回收维持 RUNBOOK 手工并核对 PITR 窗口 |
| 43 | **开放（2026-12-20，冻结前 P0/P1 修复的残余边界；2026-12-21 审查纠正描述）**：非原子幂等 `run()`（服务定标、下单、收货、登记发票、创建付款单、任务创建，**以及执行付款** `pay_idempotent`）在「业务执行超过 120 秒被过期清理删掉占位 + 同键并发重试」的窄窗口内仍可能双执行；执行完才发现占位已不属于本次请求时只记 warning（`idempotency complete missed …`），这是重复执行唯一的现场痕迹。本次已收口的部分：占位丢失不再直接执行（改可重试 409）；`complete()` 与失败清理按 `payload_hash + IN_PROGRESS` 限定，不会再删掉/改掉后到请求的占位。**纠正**：此前本行写「执行付款已走 `run_atomic`」与代码不符——退款、错票纠错走 `run_atomic`（业务与 COMPLETED 同事务提交），执行付款走的是非原子 `run()` | 执行付款无双付风险：其第 ③ 步 `mark_paid` 条件更新（PENDING→PAID，rowcount≠1 → 409）是数据库守卫，窗口内重试撞上即 409（`payments.pay` 步骤③），与履约链同一兜底形状；窗口要求单次业务 >120s，正常请求打不开；定标/下单/收货/发票/建付款单是状态迁移，双执行会撞业务唯一约束或条件更新守卫兜底 | 接入真实并发用户或把执行付款与履约链迁到 `run_atomic` 前，先评估其「业务失败整体回滚」语义对现有调用方的影响；出现 `complete missed` 日志必须按重复执行排查 |
| 44 | **有意保留（2026-12-21，口径⑤终止终态的边界）**：①终止发起（`REQUEST_TERMINATION_REQUESTED` 事件）**不阻塞**并发报价与定标——挂起终止的 `SOURCING` 单仍可继续询价并被定标（另一采购视角看不到挂起意愿）；此时财务确认仍可把 `AWARDED` 单终止并释放预留，账面一致但业务上「刚定标的单子被终止」。②发起后**无撤销操作**：终止意愿只有「财务确认」一个出口，采购不能撤回发起；长时间不确认就长期挂着。证据见 [purchase.py](backend/app/application/coordinators/purchase.py)（发起只写事件不改状态）与 [test_api_termination.py](backend/tests/test_api_termination.py)（7 条集成用例不含"发起后禁定标"） | 状态迁移全部走锁后判 + 条件更新（version+status 进 WHERE），并发定标与终止确认一胜一 409，不会出坏账；释放金额按流水算，预留归零有测试钉住；口径⑤拍板范围（SOURCING/AWARDED 两步终止）未要求发起即冻结询价 | 若业务要求「挂起终止即冻结询价/定标」，在 `add_quotation` / `award` 加发起事件存在性守卫（锁后查 `REQUEST_TERMINATION_REQUESTED` → 409）；若要求可撤回发起，需新增撤销端点与时间线词条——两者都属新口径，待用户拍板，不顺手加 |

## 二、环境与交付限制

| 事项 | 当前事实与保护 |
| --- | --- |
| 非生产系统 | 默认 JWT 密钥、演示账号和本地 Cookie 配置不能直接用于公网；无真实用户、资金或供应商 |
| Docker 启动 | Docker Desktop 刻意不设开机自启，由启动脚本按需拉起 |
| 模型运行时 | 默认依赖 `backend/.llamacpp/llama-server.exe` 与本机模型清单资产（Qwen3-4B Q4_K_M + BGE-small）；运行时自动加载同目录 `cuda_v12/ggml-cuda.dll`。runtime/权重都在 gitignore 的本机目录，换机必须先准备清单资产或安全下载；全容器路径要求外部 OpenAI 兼容 llama-model 服务 |
| 模型目录 | 后端按清单懒启动 8081/8082，仅监听 127.0.0.1；不要与手工 `llama-server` 占用同端口 |
| 数据库 I/O | Windows + Docker 绑定挂载的 WAL 写入中断多次复现；2026-12-03 19:28、20:35 两次 `could not write to pg_wal/xlogtemp.*: Interrupted system call`，Postgres 自动崩溃恢复分别约 13 秒、1 分钟，两次回归首跑都因此拿到 recovery-mode 连接失败。恢复且 `pg_is_in_recovery=false` 后原样重跑均通过。若持续复现，检查宿主机 I/O/杀毒，不能把它误判为业务回归 |
| 备份与 WAL 同盘 | 已有全量、恢复演练和 PITR，但同盘故障会一起丢失；生产需异盘或对象存储。2026-12-16 增加只读归档清单，回收仍必须人工核对备份/PITR 窗口，不提供自动删除。2026-12-03 修复：迁移残留的旧 timeline 段与陈旧 `.ready` 让归档器自迁移起停摆（`archived_count=0`），旧段已移入 `data/archive/premigration/` 并清理陈旧 `.ready`，归档恢复推进 |
| 连接池容量 | 开发配置为 5+5，写并发上限约 8–10；20 并发曾出现池排队超时。扩容调池/加 PgBouncer，不改预算守卫 |
| 浏览器验收 | 固定调试端口不能并发复用；不同脚本并行会驱动错误浏览器 |
| chat 集成测试挂起 | `test_chat_session_persistence` / `test_api_chat_feedback` 走真实 SSE 聊天，测试进程懒加载 llama.cpp 需绑定 8081/8082：dev 栈占端口或机器高负载（多 pytest 并行）时**静默挂起**（模型加载后零推理，DB 无锁）；单独空闲环境秒级通过（2026-12-19 实测 4/4 与 4 passed）。挂起先查端口与并行负载，不要先怀疑代码 |
| 测试清理 | 清理不得与测试并发；只允许按写死的测试前缀清理 |
| 依赖下载 | Windows 不装 `uvicorn[standard]`；pip 使用二进制包，模型下载和镜像源限制见 MAP/RUNBOOK |
| AI 受限沙箱 | DSH 沙箱拒绝删除工作区外的临时目录：vitest 的 TEMP 已在 vitest.config.ts 固化重定向到 `.tmp/`，生产构建与回归需以重定向 TEMP 的方式启动（见 RUNBOOK）；不影响用户本机常规运行 |
| 代码基线 | 2026-12-01 已完成分组提交与完整回归；历史结果仍只代表对应提交，不自动适用于后续改动 |
| 附件容量 | 附件软删除；2026-12-16 已有“显式软删且超过明确保留期”的 dry-run / execute 回收入口，但业务保留天数仍须逐次人工指定，有效附件没有自动容量配额 |
| m6 页面数据 | 页面实测产生的数据需要按 RUNBOOK 的测试前缀清理，不能假设每次手工运行都会自动清理 |
| Trace 与告警 | 当前有日志、指标、备份和恢复，没有跨请求 trace 或主动告警通道；故障仍依赖人工查看 |

## 三、有意保留的产品边界

这些不是“忘了做”，恢复时必须重新评审完整影响：

- M12 桌面/移动壳、部分收货、拆单、委托转办、回退式驳回。
- 多 Agent、跨会话长期记忆、MCP 写、PDF 制度、像素级视觉回归。
- 全局一条比价线；需要按品类分档时先改主数据，不留空壳。
- 角色化首页复用多个现有查询；数据量大后再评估服务端聚合。
- 内控证据包不聚合全局审计，不提供 PDF、电子签名或法律合规认证。
- 引用反查只做精确版本包含查询，不跨版本聚合，也不返回会话或用户 id。
- 发票作废后可重新登记，不提供“撤销作废”；若要作废审批，应在作废前新增待办。

## 四、不会报错、只会算错的检查点

| 约束 | 必须看到的验收结果 |
| --- | --- |
| 审批链非空 | 无有效兜底策略 → 422，主单仍保持 DRAFT |
| 预算差额释放 | 撤回/付款后预留和流水对账一致，实付小于预留时 reserved 归零 |
| 权限范围进 WHERE | 换 id 读/改他人申请 → 404，而不是先查出再过滤 |
| 条件更新后的回读 | 数据必须来自当前数据库状态，不接受旧 ORM 身份映射 |
| 派生缓存列 | 必须明确谁写、谁读；无写入路径时不得拿它当真实状态 |
| 验证工具自身 | 自查必须带必然违约的自证探针，防止“什么都没扫到”被当成通过 |
| `IntegrityError` | 保留原始 `orig`，唯一冲突和 NOT NULL 不得混为同一原因 |
| 新增枚举值 | Python 枚举、状态机和数据库 CHECK 必须同步修改并测试 |

## 五、验证缺口与诚实表述

- 没有接入覆盖率工具时，不用测试条数冒充覆盖率。
- 本机 QPS、延迟和恢复时间只是当前环境参考，不是生产容量承诺。
- 小样本 Golden QA 和合成语料只能证明相应构造下的表现，不能外推真实全部问题。
- 结构引用校验宁可跳过不可验证项，不宣称能发现所有错误指代。
- 历史“14 步全绿”必须带日期；当前是否通过只能由当前实跑证明。

## 六、维护规则

- 新风险必须有实跑、代码或用例证据；状态变化时直接更新对应条目。
- 已修复项的完整过程放历史快照，当前文件只保留仍有效的经验和链接。
- “不做”的产品决定归 `DECISIONS.md`；其风险与恢复条件才在本文登记。
- 文档中的风险描述不构成修复授权，具体改动仍按 `AGENTS.md` 逐项确认。
