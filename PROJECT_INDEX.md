# PROJECT_INDEX · 项目定位与任务路由

> 回答“这项事实或改动该去哪里”，不复制专题正文。
> 最后核实：2026-12-30

## 一、项目定位

企业采购审批与履约系统，个人学习项目，不是生产系统。后端 FastAPI 四层模块化单体，前端 React SPA，PostgreSQL 是唯一业务数据源；AI 制度助手是可选扩展。

核心能力：动态多级审批、预算并发预留与释放、订单/收货/发票三单匹配，以及贯穿全流程的权限、幂等、审计和证据。

## 二、按任务找入口

| 我要…… | 去哪里 |
| --- | --- |
| 接手项目并确认规则 | `AGENTS.md`，尤其授权、文档和技术纪律 |
| 知道现在做到哪、下一步是什么 | `NOW.md` |
| 从头理解业务和代码 | [docs/项目导览.md](docs/项目导览.md) |
| 准备面试或按岗位修改简历 | [docs/interview/面试与简历.md](docs/interview/面试与简历.md) |
| 跑起项目或处理启动故障 | `RUNBOOK.md` 第一节与常见故障 |
| 提交前验证 | `RUNBOOK.md` 第二节 |
| 查端口、版本、配置或环境限制 | `MAP.md` |
| 查当前需求、待批准项和遗留设计问题 | `REQUIREMENTS.md` |
| 查技术选择的原因和代价 | `DECISIONS.md` |
| 查当前风险与验证边界 | `RISKS.md` |
| 查阶段验收与复盘 | `PROGRESS.md` |
| 追溯旧过程 | [docs/history/README.md](docs/history/README.md)，先搜索再读 |
| Next 迁移判定依据 | [docs/history/next-pilot/迁移决策报告-2026-12-05.md](docs/history/next-pilot/迁移决策报告-2026-12-05.md)（2026-12-08 已采纳：保留 Vite、不迁移；试点代码已于 2026-12-19 移出主仓库归档，仅保留历史报告） |

## 三、专题文档与事实唯一来源

| 事实 / 主题 | 唯一活跃文档 |
| --- | --- |
| 当前目标、进展、最新实测 | `NOW.md` |
| 当前需求、待批准项、未决设计 | `REQUIREMENTS.md` |
| 当前技术决策 | `DECISIONS.md` |
| 当前风险与边界 | `RISKS.md` |
| 环境、端口、版本、配置 | `MAP.md` |
| 启动、验证、迁移、备份与排障 | `RUNBOOK.md` |
| 阶段验收与复盘 | `PROGRESS.md`；完整过程归 `docs/history/` |
| 项目学习路径、模块地图与固定演示 | [docs/项目导览.md](docs/项目导览.md) |
| 业务规则、金额审批基准与内控口径 | [docs/业务规则.md](docs/业务规则.md) |
| 权限、数据范围与演示账号 | [docs/domain/权限矩阵.md](docs/domain/权限矩阵.md) |
| 当前 40 张业务表、关系与不变量 | [docs/ER-图.md](docs/ER-图.md) |
| 字段、索引和约束的实现事实 | `backend/app/infrastructure/records/` 与 `backend/migrations/versions/` |
| 接口清单与认证摘要 | [docs/api/README.md](docs/api/README.md)；实际契约可由 OpenAPI 复核 |
| 契约生成、漂移门禁与关键接口样例 | [docs/api/契约样例.md](docs/api/契约样例.md)；命令在 RUNBOOK 2.6 |
| AI 评测方法、门禁与指标 | [docs/AI-评测baseline.md](docs/AI-评测baseline.md) |
| 复杂 Agent 场景压测与极限报告 | [docs/AI-Agent极限报告.md](docs/AI-Agent极限报告.md) |
| 阶段 2 Agent 优化卡与 A/B 结果 | [docs/AI-Agent阶段2优化.md](docs/AI-Agent阶段2优化.md) |
| 真实业务场景验收与坏例闭环 | [docs/验收/2026-12-12-真实业务验收.md](docs/验收/2026-12-12-真实业务验收.md) |
| 阶段 3 模块风险审查报告 | [批次 A · P0](docs/审查/2026-12-19-批次A-P0模块审查.md)、[批次 B · P1](docs/审查/2026-12-19-批次B-P1模块审查.md) 与 [批次 C · 契约/性能/可观测性](docs/审查/2026-12-19-批次C-契约性能可观测性.md) |
| 阶段 4 静态盘点与定点修正 | [docs/审查/2026-12-19-阶段4-静态盘点与定点修正.md](docs/审查/2026-12-19-阶段4-静态盘点与定点修正.md) |
| 阶段 5 清理与瘦身盘点 | [docs/审查/2026-12-19-阶段5-清理瘦身盘点.md](docs/审查/2026-12-19-阶段5-清理瘦身盘点.md) |
| 第二轮审查核实与分阶段执行计划 | [docs/审查/2026-12-22-第二轮审查核实与分阶段执行计划.md](docs/审查/2026-12-22-第二轮审查核实与分阶段执行计划.md)（Phase 0–2 已实施，后续排期由 2026-12-30 计划承接） |
| 全模块务实改进计划（当前执行路线） | [docs/审查/2026-12-30-全模块务实改进计划.md](docs/审查/2026-12-30-全模块务实改进计划.md) |
| AI 与既有工作的关系 | [docs/ai/先例与定位.md](docs/ai/先例与定位.md) |
| 按岗位准备面试与简历 | [docs/interview/面试与简历.md](docs/interview/面试与简历.md)；完整题库和旧 JD 分析在 history |
| 焦点环人工走查 | [docs/焦点环人工走查清单.md](docs/焦点环人工走查清单.md)；CDP 日期报告在 history |
| 外部参考项目 | [技术清单](docs/reference/AI--main/项目技术清单.md) 与 [裁剪方案](docs/reference/AI--main/改造与轻量化方案.md)，只读参考 |

其他文档只放摘要与链接，不另写一组当前数字、命令或状态。历史快照保留当时口径，不参与当前事实维护。

## 四、代码分工

依赖方向单向：`boundaries → application → domain`；`infrastructure` 实现端口。

| 任务 | 去哪里 | 不要做什么 |
| --- | --- | --- |
| 加/改 HTTP 接口 | `backend/app/boundaries/http/<域>.py` | 不在边界写业务规则 |
| 改用例流程或事务 | `backend/app/application/coordinators/<域>.py` | 不在仓库 `commit()` |
| 改业务规则或算法 | `backend/app/domain/<模块>.py` | 不 import 框架 |
| 改数据访问 | `backend/app/infrastructure/repositories/<域>_repo.py` | 只 `flush()` |
| 改表结构 | `backend/migrations/versions/` + `infrastructure/records/` | 两者必须同次修改 |
| 加/改前端页面 | `frontend/src/pages/<页>.tsx` | 金额换算走 `lib/money.ts` |
| 改视觉风格 | `frontend/src/index.css` 与共享原语 | 不在页面写散落的语义色 |
| 改浏览器验收 | `scripts/*.mjs` | 参考现有自检，避免同端口并行 |
| 改后端验收 | `backend/scripts/` 与 `backend/tests/` | 会静默算错的逻辑先写纯函数测试 |

## 五、关键代码入口

| 文件 | 用途 |
| --- | --- |
| `backend/app/main.py` | 应用、健康检查、异常与中间件 |
| `backend/app/config.py` | 配置定义 |
| `backend/app/errors.py` | 统一错误类型与响应体 |
| `backend/app/application/ports.py` | 端口协议 |
| `backend/app/infrastructure/runtime.py` | 组合根与依赖装配 |
| `backend/app/domain/permissions.py` | 数据级权限范围 |
| `backend/app/domain/approval_engine.py` | 动态审批链 |
| `backend/app/application/idempotency.py` | 幂等占位、重放与原子模式 |
| `frontend/src/api/client.ts` | HTTP、401 续期与统一错误 |
| `frontend/src/lib/money.ts` | 元 ⇄ 分换算 |
| `scripts/回归验收.ps1` | 固定 14 步回归 |

## 六、维护规则

- 入口或职责变化时更新本文件；新增专题必须加入路由。
- 每类事实只保留一个活跃权威位置，历史内容归 `docs/history/`。
- 移动或改名后运行 `node scripts/检查文档链接.mjs`；历史冻结文件不为修链接而改写。
