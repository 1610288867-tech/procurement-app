# NOW · 当前目标、进展、阻塞、下一步

> 接续任务先读本文件，再按 [PROJECT_INDEX.md](PROJECT_INDEX.md) 定位。
> 历史流水与完整证据见 [NOW 全文快照](docs/history/NOW-全文-2026-12-19.md) 与 [docs/history/](docs/history/README.md)。
> 最后更新：2026-12-20

## 一、当前专项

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

## 二、验证结果（2026-12-20，A 组机械修复后）

- **完整 14 步回归（2026-12-20，A 组后）退出码 0**：后端 **1385 passed（524.07s）**、Ruff/Mypy **188 文件**、前端 tsc + Vitest **77 passed** + 生产构建、冒烟 **19/19**、探针 **22/22**、浏览器自检 **28**、m11 **6/6**、窄屏 **21/21**、知识库门禁 **113 条**、清理干净。
  - 回归期间抓到并当场修复 3 处：`_sse` 一刀切通用话术吞掉业务错误（改回 BusinessError 透传、仅未预期异常用固定话术）；全局 401 整页跳转把 RequireAuth 的 `state.from` 冲掉（登录后回不到原页面；`/api/v1/auth/*` 的 401 除外）；浏览器/窄屏自检对 requester 菜单的预期清单补「Agent 任务」。
- **2026-12-20 冻结前 P0/P1 修复后**：完整 14 步回归退出码 0，后端 1385 passed（549.46s）、Ruff/Mypy 188 文件。
- **2026-12-19（阶段 5 清理后）**：完整 14 步回归退出码 0，后端 1384 passed（383.44s）；全量备份 `procurement-20261219T144237Z.sql.gz`（SHA256 `8f623938…`）、普通恢复演练 6.9s（42 表/12 关键表一致）、PITR 两次通过、基础备份 `base-20261219T144341Z`、llama.cpp 冒烟通过；仓库 4.4G。
- **体积**：仓库 **4.4G**（`backend/.llamacpp` 3.5G、`backend/.venv` 228M、`frontend/node_modules` 218M、`data` 398M、`backups` 15M，其余为源码/证据）；隔离区技术内容（旧 WAL 约 39G、冗余 GPU 后端约 1.65G、旧实验/临时目录）已于验证后删除，仓库外仅保留 `screenshots`（约 99M）与 `personal/resume`（824K）待确认。

## 三、已知风险与开放边界

- [RISKS.md](RISKS.md) **#40**：阶段 2 绝对 token / 多轮重查残余边界（已知限制）。
- [RISKS.md](RISKS.md) **#41**：任务队列卡死 RUNNING 巡检与可观测缺口；任务量增长或接业务写任务前必修。
- [RISKS.md](RISKS.md) **#42**：备份定时、日志轮转、模型探活等运维自动化缺口；阶段 7 部署前必修（WAL 积压已在本阶段回收，新段仍持续归档）。
- [RISKS.md](RISKS.md) **#43**：非原子幂等 `run()` 的 120 秒窄窗口残余；`complete missed` 日志出现即按重复执行排查。
- 环境事实（2026-12-20 实测）：`backend\.venv\Scripts\mypy.exe` shim 静默退出 1（无输出），`python -m mypy` 正常 —— 回归脚本用的是后者，不受影响。

## 四、下一步

1. **冻结前 P0/P1 修复已收口**（2026-12-20）：8 项全部修复，回归退出码 0；改动尚未提交，待用户确认提交/推送。
2. **阶段 6 · 大收尾与冻结**：统一更新文档、固定提交/依赖锁/迁移 head/OpenAPI/Prompt/模型 SHA，干净环境最终验收与迁移升降级。
3. **阶段 7 · 部署**（后置，单独立项）：补齐备份定时、日志轮转、模型探活、HTTPS 与离线模型包等。
