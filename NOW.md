# NOW · 当前目标、进展、阻塞、下一步

> 接续任务先读这一份。历史验收去 [PROGRESS.md](PROGRESS.md)，复盘去 [Development progress.md](Development%20progress.md)，
> 决策去 [DECISIONS.md](DECISIONS.md)，操作去 [RUNBOOK.md](RUNBOOK.md)。
>
> 最后更新：2026-11-13

## 一、当前目标

**H-001–H-004 已全部完成，完整回归退出码 0；当前没有在办项。**
下一步：H-005 面试配套包（可选，不算代码改善）；阶段 10 需服务器，批次 B–E 不排期。

| | 内容 |
| --- | --- |
| 已完成 | M0–M11 + M13–M18 + 阶段 1–9、11–12 + 批次 A + H-001–H-004；M12 与阶段 10 未做。逐条见 [PROGRESS](PROGRESS.md) |
| 当前在做 | 无；新项须先出提案并获批准 |
| 之后 | 阶段 10（等服务器）；B–E 只在有真实需求时选一个最小项 |
| 明确不做 | M12 桌面/移动、多 Agent、MCP 写、部分收货、拆单、PDF 制度、视觉回归 |

**完成判据只有一条**：`.\scripts\回归验收.ps1` 退出码 0 + 验收项逐条打勾。

## 二、快照（2026-11-13 实测）

| 维度 | 值 |
| --- | --- |
| 后端 / 前端源码 | **126** 个 `.py` / **55** 个 `.ts,.tsx` |
| 数据表 / 迁移 | **33** 张 / **31** 个（head `b3e8f1a6c9d2`） |
| HTTP 接口 | **74** 条路径 / **85** 个操作 |
| 测试 / 回归 | `pytest -m ""` **981 passed**；14 步退出码 0 |
| 最近全绿 | 2026-11-13：981 passed / 前端 44 / 浏览器 25/25 / 窄屏 20/20 / 门禁 113 |

14 步清单与各步数字的唯一权威在 [RUNBOOK 2.1](RUNBOOK.md)。

## 三、阻塞与环境前提

**当前没有阻塞项。** 四个环境前提会让相关步骤红：

| 前提 | 影响 | 处理 |
| --- | --- | --- |
| 本机 Ollama 没起 | 评测门禁明确报 embedding 失败 | `.\scripts\ollama.ps1 -Serve` |
| 8000 是容器，而 Ollama 只听 `127.0.0.1` | Agent 断链，接缝⑧拿到空回答 | `.\scripts\ollama.ps1 -Serve -Container`；容器内探 `host.docker.internal:11434` 要 200 |
| `backend/.env` 缺失 | Agent 关闭，业务问题只回“制度中没有找到相关规定” | 按 [RUNBOOK 1.5](RUNBOOK.md) 配三项 `KNOWLEDGE_LLM_*`；模板见 [.env.example](.env.example)，配置以 `config.py` 为准（18 项） |
| 数据库容器没起 | 集成测试与冒烟全红 | `.\scripts\dev-up.ps1` |

> 配了 `.env` 后 Agent 路径就打开，验收前提会变；测试要**读后端真实状态**，不要假设本机配置（[RISKS 第五节](RISKS.md)）。

## 四、已核实的环境事实（2026-10-17）

- **对话模型 7B 可用**：`qwen2.5-7b-instruct`（4466 MB）；业务问题 7.3 秒、制度问题 2.1 秒带引用。
- **知识库 10 份种子制度 / 10 片**；`EVAL-` 残留 0；[seed_knowledge.py](backend/scripts/seed_knowledge.py) 幂等重灌。
- **3B 已删除**（腾出 2.0 GB）；要回退用 [导入GGUF.ps1](scripts/导入GGUF.ps1) 重灌。
- **评测门禁隔离在 `EVAL-` 池**：语料增长不会再把门禁变红。

## 五、备份与恢复

- 备份：[备份数据库.ps1](scripts/备份数据库.ps1) `pg_dump` + gzip，落仓库外，默认留 14 份，校验 gzip 与 `pg_dump` 标志行。
- 演练：[恢复演练.ps1](scripts/恢复演练.ps1) 真恢复进临时库、逐表核对行数，RTO 下界 4.1 秒。
- 边界：备份与 WAL 归档**同盘**；PITR 已就位（[RUNBOOK 2.7/2.8](RUNBOOK.md)）。

## 六、下一步（按优先级）

1. **阶段 10 线上实例**：需服务器与域名，不阻塞其他项。
2. **H-005 面试配套包**（可选）：校准数字、演示脚本、证据索引；属配套，不算实际改善。
3. **批次 B–E**：不排期；有真实需求时只选 C1 主数据生命周期或 B-lite 三指标页。
4. **业务亮点 B（发票 OCR）**：候选；需外部服务，与“本机能跑通、不依赖云”冲突。
5. **Prompt V2**：观察项；28 条上支撑率更差（0.792 vs 0.934），默认 V1，大样本前不改。
6. **跨会话长期记忆 / 任务规划**：未做；短期 3 轮已通。
7. **演示账号聊天**：12.3 选 B，保留演示历史；演示前手动清理。

## 七、证据入口（复核用）

```powershell
cd D:\procurement-app
.\scripts\回归验收.ps1                              # 14 步，退出码 0 = 全过
.\scripts\备份数据库.ps1                            # 备份 + 三重校验
.\scripts\恢复演练.ps1                              # 真恢复 + 逐表核对 + 自动清理
cd backend
.\.venv\Scripts\python.exe scripts\knowledge_eval.py --gate    # AI 质量门禁
.\.venv\Scripts\python.exe scripts\regression_probes.py        # 静默失败探针（22 项）
```

## 八、维护规则

- **状态实质变化时更新**；它是当前快照，不是日志。
- 旧快照直接改写；有价值的过程去 `docs/history/`。
- 数字必须实测；**换窗口 / 换会话 / 收工前把这里更新**。
