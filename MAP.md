# MAP · 当前环境与代码映射

> 记录本机事实，不写启动教程；操作命令的唯一权威是 [RUNBOOK.md](RUNBOOK.md)。
> 最后核实：2026-12-17（llama.cpp 本地运行时与模型清单）

## 一、位置关系

| 位置 | 用途 | 修改边界 |
| --- | --- | --- |
| `D:\procurement-app\` | 本项目代码与运行数据 | 按 AGENTS 授权修改 |
| `D:\procurement-app\data\` | PostgreSQL 数据与 WAL 归档（bind mount，gitignore 排除） | 2026-12-02 收回仓库 |
| `D:\procurement-app\backups\` | pg_dump 备份（gitignore 排除） | 备份脚本默认落点 |
| `D:\develop\procurement\` | 旧基础设施目录：仅剩历史备份与旧 compose | 仓库外，只读保留，处置由用户决定 |
| `D:\项目代码\-AI--main\` | 参考项目 | 只读，不修改 |

根目录 `docker-compose.yml` 自 2026-12-02 起自包含：数据库、迁移、api、web（与可选监控）都在仓库内，数据在 `data/postgres`，WAL 归档在 `data/archive`，启动不再依赖仓库外目录。旧数据整体迁入，干净目录全栈启动已验证。2026-12-19 阶段 5 在新建基础备份并通过恢复/PITR 演练后回收了旧 WAL 归档（`data/archive` 仅保留新备份之后的段，归档器继续写入新段）。

## 二、端口

| 端口 | 用途 |
| --- | --- |
| 5432 | PostgreSQL 容器 `procurement-db` |
| 8000 | 后端 API / Uvicorn |
| 5173 | 前端 Vite 或 web 容器 |
| 8081 / 8082 | 受控 llama.cpp chat / embedding（仅本机回环，懒启动；容器路径作为外部 llama-model 兼容服务地址） |
| 9222 | 浏览器自检、窄屏自检和 m6 页面实测共用，禁止并发冲突 |
| 9333 | m11 知识库实测 |
| 9090 / 3000 | 可选 Prometheus / Grafana |

前端探测使用 `localhost`，因为 Vite 可能只监听 IPv6；后端健康检查使用 `/health/live`、`/health/ready`，没有单独的 `/health` 路由。

## 三、运行环境版本

| 组件 | 当前实测 / 约定 |
| --- | --- |
| PowerShell | **7.6.6**，`C:\Program Files\PowerShell\7\pwsh.exe`；2026-12-01 实测，可使用 `pwsh.exe -NoProfile` |
| Docker Engine / Compose | 29.8.1 / 5.5.1；2026-12-01 实测 |
| Python | 3.12，虚拟环境 `backend/.venv` |
| PostgreSQL / pgvector | 16.15 / 0.8.6 |
| llama.cpp | llama-server 0.5.0-dev（commit `631109b34`），预置在 gitignore 的 `backend/.llamacpp/`；运行时自动加载同目录 `cuda_v12/ggml-cuda.dll`（可用 `GGML_BACKEND_PATH` 覆盖）；模型清单在 `backend/config/models/` |
| 前端 | Node 运行环境；React/Vite/TS 版本以 `frontend/package.json` 与 lockfile 为准 |
| 浏览器 | 验收脚本使用独立无窗口 Edge，不操作用户现有浏览器 |

默认对话模型为 `qwen3-4b-instruct-2507-q4km`（`Qwen3-4B-Instruct-2507-Q4_K_M.gguf`，清单 `backend/config/models/qwen3-4b-instruct-2507-q4km.json`），embedding 为 BGE-small GGUF；大小 / SHA256 / 上下文 / 许可证 / runtime version 见 `backend/config/models/*.json`。权重可从清单 HTTPS 地址下载或离线包安装；历史 3B/7B 清单保留作同引擎 A/B 证据，不再是默认路径；历史 3B/7B 权重与 `.ollama` 已于 2026-12-19 阶段 5 清理，`backend/.llamacpp/` 仅保留 4B + BGE-small 权重与 `cuda_v12` 运行时（`cuda_v13`/`rocm_v7_1`/`vulkan` 已移出）。

## 四、配置

`backend/app/config.py` 是配置定义来源，模板为 `backend/.env.example`；本机配置放在 **`backend/.env`**，不是仓库根。阶段 4B 后配置新增本地运行时项：

| 配置 | 默认 / 说明 |
| --- | --- |
| `DATABASE_URL` | 本机 PostgreSQL 异步 DSN；容器内由 compose 覆盖为 `db` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | 5 / 5 |
| `JWT_SECRET` | 仅限开发的默认值，真实环境必须替换 |
| `UPLOAD_DIR` | `uploads`；容器中为 `/data/uploads` |
| `SOURCING_THRESHOLD_FEN` | 1,000,000 分，即 1 万元 |
| `LOG_LEVEL` | INFO |
| `KNOWLEDGE_TOP_K` | 5 |
| `KNOWLEDGE_MIN_SCORE` / `KNOWLEDGE_STRONG_SCORE` | 0.50 / 0.70；与 embedding 配套标定 |
| `KNOWLEDGE_SOURCE_PREFIX` | 默认空；评测时限定 `EVAL-` 池 |
| `KNOWLEDGE_LLM_BASE_URL` / `_API_KEY` / `_MODEL` | `provider=openai` 时三项齐全才启用 OpenAI 兼容远端对话服务 |
| `KNOWLEDGE_LLM_PROVIDER` | 默认 `llamacpp`（受控本地运行时）；`openai` 仅用于显式配置的远端/外部 llama-model 服务 |
| `LLAMACPP_RUNTIME_EXE` / `_MODELS_DIR` / `_CHAT_MANIFEST` / `_EMBEDDING_MANIFEST` | 空运行时默认 `backend/.llamacpp/llama-server.exe`；默认清单 `config/models/qwen3-4b-instruct-2507-q4km.json` 与 `config/models/bge-small-zh-v1.5.json` |
| `LLAMACPP_CHAT_PORT` / `_EMBEDDING_PORT` | 默认 8081 / 8082 |
| `KNOWLEDGE_LLM_PRICES` | 空表示成本未知，不伪造 0；默认本地 4B 配 `0,0` |
| `KNOWLEDGE_EMBEDDING_PROVIDER` | 默认 `llamacpp`；`openai` 为外部 llama-model 服务的 `/embeddings`；`local` 是受控离线退路 |
| `KNOWLEDGE_EMBEDDING_BASE_URL` | 仅 `provider=openai` 时使用；默认空 |
| `KNOWLEDGE_EMBEDDING_MODEL` | `quentinz/bge-small-zh-v1.5` |

`Settings` 的 `.env` 相对后端工作目录解析。测试需要隔离本机模型配置时必须显式置空，不能假设没有配置。

## 五、代码目录

```text
backend/app/
├── main.py                 应用、健康检查、异常与中间件
├── config.py               配置定义
├── boundaries/http/        HTTP 解析、校验、鉴权
├── application/            用例、事务、端口与 Agent 编排
├── domain/                 纯业务规则，不依赖框架
└── infrastructure/         ORM、仓库、适配器与组合根

frontend/src/
├── api/                    统一客户端、业务 API 与 Query hooks
├── components/             共享组件
├── lib/                    金额、权限、SSE 等纯逻辑
├── pages/                  业务页面
├── App.tsx / router.tsx    外壳、菜单与路由
└── index.css               Tailwind v4 设计令牌
```

依赖方向为 `boundaries → application → domain`；基础设施实现端口。详细任务路由见 `PROJECT_INDEX.md`。

## 六、启动入口

| 入口 | 当前用途 |
| --- | --- |
| `启动项目.bat` | 转发到 dev-up + start 并打开浏览器 |
| `scripts/dev-up.ps1` | Docker 与 compose；当前实现会构建 api/migrate 并启动全栈，差异见 RISKS #28 |
| `scripts/start.ps1` | 启动或复用前后端；就绪失败处理缺口见 RISKS #27 |
| `scripts/run-api.ps1` / `run-web.ps1` | 单独运行后端 / 前端 |
| `scripts/seed.ps1` / `seed-demo.ps1` | 基础数据 / 演示数据 |
| `backend/scripts/llamacpp_smoke.py` | llama.cpp chat / embedding 真实协议冒烟 |
| `scripts/回归验收.ps1` | 固定 14 步回归 |
| `docker compose up -d --build` | 容器方式启动全栈 |

实际命令、参数和等待条件见 RUNBOOK，不在此复制。

## 七、本机环境注意事项

| 类别 | 正确做法 |
| --- | --- |
| Windows uvicorn | 只装纯 `uvicorn`，热重载使用 `watchfiles`，不装 `uvicorn[standard]` |
| pip | 使用 `--only-binary=:all:`；中文 requirements 需 UTF-8；安装中断留下临时目录时不要反复重装 |
| PowerShell 通配 | `Select-String -Path app\**\*.py` 不递归；用 `Get-ChildItem -Recurse` |
| PowerShell 文本 | 不用 `-replace` 或拼接写回中文文件，使用编辑工具 |
| PowerShell 格式化 | 不把 `Format-*` 输出直接接入不兼容的后续管道 |
| Python 输出 | 终端脚本显式设置 stdout/stderr UTF-8，模板见 AGENTS |
| Docker 数据 | 禁止 `docker compose down -v`；停库使用 `stop` |
| Docker 镜像 | 本机依赖镜像加速；迁移变更后同时重建 api 与 migrate |
| 模型下载 | llama.cpp 运行时按 `backend/config/models/*.json` 的 HTTPS 地址校验下载或使用既有离线权重；容器路径使用外部 OpenAI 兼容 llama-model 服务 |
| 5173 占用 | 先区分本地 Vite 与旧 web 容器；不要把“端口有服务”直接当作当前源码 |
| 浏览器脚本 | 同端口脚本不得并行；清理不得与测试并行 |
| PIL 图片 | `verify()` 后仍需 `load()` 才能发现截断像素数据 |
| multipart | 不发送空 `Content-Type`，应删除该头并交给浏览器生成 |

## 八、数据模型入口

当前 42 张表（2026-12-21 实测 `information_schema`，含 `alembic_version`）的清单、关系和不变量统一见 [docs/ER-图.md](docs/ER-图.md)；字段、索引与约束的实现事实以 ORM records 和 migrations 为准。MAP 不再复制表清单。

## 九、维护规则

- 路径、端口、版本或配置实质变化时更新；不虚构其他机器的环境。
- 当前状态归 NOW，启动步骤归 RUNBOOK，数据模型归 ER，配置定义归 `config.py`。
- 环境坑只保留当前可操作的判断与处理，历史事故全文放 `docs/history/`。
