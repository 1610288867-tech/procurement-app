# API · 全部 HTTP 接口与认证要求

> **用途**：查"这个功能有哪些接口、要不要登录、什么角色"时读这一份。
> 它是**接口清单的唯一权威**；[README.md](../../README.md) 只留摘要与链接。
>
> 交互式文档：后端跑起来后 <http://127.0.0.1:8000/docs>（OpenAPI 自动生成）
>
> **实测规模**：**97 条路径 / 109 个操作**（`app.openapi()["paths"]`，2026-12-21 实测）
>
> 最后核实：2026-12-02（OpenAPI 契约生成接入：导出 / 生成 / CI 漂移门禁，见 [契约样例.md](契约样例.md) 第七节）

## 一、通用约定

| 项 | 约定 |
| --- | --- |
| 前缀 | 业务接口全在 `/api/v1/`；健康检查在 `/health/` |
| 认证 | **JWT 双令牌放 httpOnly Cookie**（access 15 分钟 / refresh 7 天，`Path` 限定到 `/api/v1/auth/refresh`） |
| 幂等 | 关键可重试写操作使用 `Idempotency-Key`；**同键同载荷重放**，**同键不同载荷 → 409** |
| 乐观锁 | 并发编辑以响应里的 `version` 为准，冲突返回 **409** |
| 错误体 | 固定形状（见下） |
| 权限 | 两层：接口级 `require_roles`（401/403）+ 数据级范围写进 `WHERE`（404）。详见 [../domain/权限矩阵.md](../domain/权限矩阵.md) |

```json
{ "error": { "code": "...", "message": "...", "request_id": "..." } }
```

`request_id` **同时进响应头和错误体** —— 出错时搜这 12 个字符就能还原整条请求链路。

**契约生成**（2026-12-02 起）：后端接口以 `backend/openapi.json` 为准（`python -m scripts.export_openapi` 导出），前端类型与客户端由 `@hey-api/openapi-ts` 生成到 `frontend/src/api/generated`；两者都进版本库，CI 的 contract job 检查漂移。关键接口的请求 / 响应 / 错误样例见 [契约样例.md](契约样例.md)。

## 二、健康检查与认证

| 分组 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `GET /health/live`、`/health/ready`、`/health/db`、`/health/ai` | 存活 / 就绪 / 数据库版本 / **AI 依赖就绪**（公开；只回布尔/模型名/枚举原因，不含 URL/密钥；30s 缓存） | 否 | ✅ M0 / H-003 |
| `POST /api/v1/auth/login` | 登录（下发 httpOnly Cookie） | 否 | ✅ M3 |
| `POST /api/v1/auth/refresh`、`/logout`、`GET /me` | 刷新、登出、当前账号 | 登录 | ✅ M3 |

## 三、主数据（只读）

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `GET /api/v1/suppliers` | 合格供应商（只读；过滤**写死**，不含停用与资质过期） | **登录** | ✅ M1（2026-10-03 收口） |
| `GET /api/v1/suppliers/{id}/performance` | 供应商绩效（平均/P90 交付、承诺交期准时率、验收合格率、报价单价偏离 + 订单下钻） | **`PROCUREMENT` / `FINANCE` / `ADMIN`** | ✅ 内控深化 A |
| `GET /api/v1/departments`、`/categories`、`/categories/{id}`、`/budgets/mine` | 主数据（只读；第三个**含整份审批策略**，第四个的部门**只从登录态推导**） | **登录** | ✅ M2（2026-10-03 收口） |
| `GET /api/v1/budgets`、`/budgets/transactions` | 预算看板与流水（**只读**） | **`FINANCE` / `ADMIN`** | ✅ M3 |
| `/api/v1/admin/departments`、`/categories`、`/suppliers`、`/budgets` | 主数据写入与配置（含 `PUT /admin/categories/{id}/approval-policy`、`POST /admin/suppliers/{id}/disable`） | **`ADMIN`** | ✅ M3 |
| `PATCH /api/v1/admin/budgets/{id}` | **改预算总额**（只改总额；`expected_version` 乐观锁 → 409；不得低于已预留 + 已花 → 422） | **`ADMIN`** | ✅ 阶段 6.6 |
| `POST /api/v1/admin/users` | **建号端点**（脚本不再直连库建账号） | **`ADMIN`** | ✅ M16.1 |

## 四、采购申请与审批

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `/api/v1/requests/*` | 建草稿 / 列表 / 详情 / 改草稿 / 存明细 / 提交 / 撤回 / 丢弃 / 时间线 | 登录 + **有部门** | ✅ M5 |
| `POST /api/v1/requests/{id}/termination` | **发起终止**（口径⑤，2026-12-21）：只写 `REQUEST_TERMINATION_REQUESTED` 事件、不改状态；理由必填；重复发起 409 | **`PROCUREMENT` / `ADMIN`** | ✅ 口径⑤ |
| `POST /api/v1/requests/{id}/termination/confirm` | **确认终止**：`SOURCING / AWARDED → TERMINATED`（终态），同一事务释放预算预留；必须先有发起事件（409） | **`FINANCE` / `ADMIN`** | ✅ 口径⑤ |
| `GET /api/v1/requests/{id}/submission-preview` | **提交前预演**：审批链计划、候选人数量、预算快照与问题清单；只读，预演不是授权依据。仅当前用户自己的草稿；可见非本人 403、非草稿 409 | 登录 + **本人草稿** | ✅ 控制 1 |
| `GET /api/v1/requests/{id}/decision` | **提交时决策详情**：输入、策略与条款快照、输出链，以及计划/当前/实际轨迹分叉 | 登录 + 数据可见 | ✅ 决策重放 |
| `POST /api/v1/requests/{id}/decision/replay` | **只读重放**：只用历史快照；不兼容引擎返回“只能查看历史结果”，不建任务、不改预算/事件/状态 | 登录 + 数据可见 | ✅ 决策重放 |
| `GET /api/v1/requests/{id}/control-evidence` | **内控证据包 v1.1**：新增结构化 `sourcing` / `fulfillment`，分区按角色显示 `OK / NOT_PRESENT / NOT_PERMITTED / DETACHED` | 登录 + 数据可见；定标 `PROCUREMENT/FINANCE`，履约 `PROCUREMENT/FINANCE/RECEIVER`，预算 `FINANCE/ADMIN` | ✅ 内控深化 B |
| `GET /api/v1/approvals/tasks`、`/tasks/{id}` | 我的待办、任务详情（**只含当前级**，且**不含自己提的单**） | 登录 | ✅ M6 |
| `POST /api/v1/approvals/tasks/{id}/claim`、`/approve`、`/reject` | 认领（或签）、通过、驳回 | 登录 + 是当前级候选人 | ✅ M6 |
| `GET /api/v1/approvals/requests/{id}/flow` | 审批链进度（谁已批、现在轮到谁） | 登录 + 数据可见 | ✅ M6 |
| `POST /api/v1/approvals/tasks/{id}/delegate` | 委托他人 | — | ❌ **不做**（2026-10-03 定稿，见业务规则第 9 条） |

## 五、附件

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `POST` / `GET /api/v1/requests/{id}/attachments` | 上传附件（PDF / JPEG / PNG，≤ 10 MB，**六步校验**；带上传进度）、某张申请的附件列表 | 登录 + 数据可见 | ✅ M9 |
| `GET /api/v1/attachments/{id}/download` | 鉴权下载（强制 `attachment` + `nosniff`；**越权 403**、不存在 404） | 登录 + 数据可见 | ✅ M9 |
| `DELETE /api/v1/attachments/{id}` | 删除附件（**软删除**：只标记，磁盘文件留着；时间线留一条 `ATTACHMENT_REMOVED`） | 登录 + 数据可见 | ✅ M9 |

## 六、履约链（M10，8.1–8.4）

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `GET /api/v1/sourcing/queue` | 待询价队列（状态 = `SOURCING`） | **`PROCUREMENT`** | ✅ 8.1 |
| `POST` / `GET /api/v1/requests/{id}/quotations` | 登记**报价单价**（同一家只能报一次）、比价表（含"还差几家"） | 写：**`PROCUREMENT`**；读：登录 + 数据可见 | ✅ 内控深化 A |
| `POST /api/v1/requests/{id}/award` | 定标；高于最低有效单价必须带 `selection_reason`，否则 422 `AWARD_REASON_REQUIRED` | **`PROCUREMENT`** | ✅ 内控深化 A |
| `POST` / `GET /api/v1/requests/{id}/orders` | 下单（可带 `promised_on`，幂等；金额由后端**按明细重算**）、按申请查订单 | 写：**`PROCUREMENT`** | ✅ 内控深化 A |
| `GET /api/v1/orders/{id}` | 订单详情（订单 + 明细 + 收货单） | 登录 + 数据可见 | ✅ 8.2 |
| `GET /api/v1/receipts/queue` | 待收货队列（状态 = `ORDERED`） | **`RECEIVER`** / `PROCUREMENT` | ✅ 8.2 |
| `POST /api/v1/requests/{id}/receipts` | 收货登记（逐行实收；超收或没齐 → 422 并列出差异） | **`RECEIVER`**（内控：采购不能自己收货） | ✅ 8.2 |
| `POST` / `GET /api/v1/requests/{id}/invoices` | 登记发票（**可多张**，幂等；供应商须与订单一致）、发票列表（含已作废） | 写：**`FINANCE`**；读：登录 + 数据可见 | ✅ 8.3 |
| `POST /api/v1/invoices/{id}/void` | 作废发票（改状态、留痕迹；作废后**不参与金额求和**，号可重新登记） | **`FINANCE`** | ✅ 8.3 |
| `GET /api/v1/requests/{id}/match` | 三单匹配预检（新增 `NO_RECEIPT`；**只读**） | `FINANCE` / `PROCUREMENT` | ✅ 内控深化 B |
| `GET /api/v1/payments/queue` | 待付款队列（状态 = `INVOICED`） | **`FINANCE`** | ✅ 8.3 |
| `POST /api/v1/requests/{id}/payments` | 创建付款单（`PENDING`，幂等；只校验"已收票 + 有有效发票"，**不跑匹配**） | **`FINANCE`** | ✅ 8.4 |
| `POST /api/v1/payments/{id}/pay` | **执行付款**（触发三单匹配；旧付款金额失效时 409 `PAYMENT_AMOUNT_STALE`） | **`FINANCE`** | ✅ 内控深化 B |
| `POST /api/v1/payments/{id}/refunds` | **退款冲正**（支持部分退：`refunded_fen` 累计，退满才 `REFUNDED`）；**必须带 `Idempotency-Key`**，业务结果与幂等完成状态原子提交 | **`FINANCE`** | ✅ M16.2 / H-001 |
| `POST /api/v1/payments/{id}/fail` | 标记付款失败（`FAILED` 保留痕迹，**允许重新发起**） | **`FINANCE`** | ✅ 8.4 |
| `GET /api/v1/payments/{id}`、`/api/v1/requests/{id}/payments` | 付款单详情 / 列表（含失败的尝试） | 登录 + 数据可见 | ✅ 8.4 |
| `POST /api/v1/requests/{id}/close` | 归档（`PAID → CLOSED`，终态） | **`FINANCE`** | ✅ 8.4 |

## 七、AI 制度助手（M11 / M12+）

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `POST /api/v1/chat`、`/api/v1/chat/stream` | 问制度（非流式 / **SSE 流式**） | 登录 | ✅ M11 |
| `POST /api/v1/chat/confirm-draft` | **确认 Agent 准备的完整采购草稿**（`proposal_id + confirmation_token + draft`） | 登录 | ✅ Agent V3 |
| `GET /api/v1/chat/sessions`、`/sessions/{id}/messages` | 我的会话与历史消息（**只列自己的**） | 登录 | ✅ M11 |
| `POST` / `GET /api/v1/admin/knowledge-docs`、`/{id}/chunks` | 上传制度（切分 + 向量化；**受理即写 `KNOWLEDGE_DOC_UPLOAD` 审计**）、列表、**看切分结果**（排障入口） | **`ADMIN`** | ✅ M11 / H-002 |
| `POST /api/v1/admin/knowledge-docs/{id}/retry` | **重新处理失败的文档**（用已存原文重跑切分 + 向量化；非 `FAILED` → 409；**认领成功即写 `KNOWLEDGE_DOC_RETRY` 审计**） | **`ADMIN`** | ✅ 阶段 6.7 / H-002 |
| `POST /api/v1/admin/knowledge-docs/{id}/archive` | **停用/归档**（原因必填；退出检索，保留原文/片段；已停用 → 409） | **`ADMIN`** | ✅ 批次 A3 |
| `POST /api/v1/admin/knowledge-docs/{id}/restore` | **恢复停用文档**（重新参与检索，不重算向量；未停用 → 409） | **`ADMIN`** | ✅ 批次 A3 |
| `GET /api/v1/knowledge/docs/{id}/references` | **历史回答引用反查**：按精确文档版本返回回答条数、最近问题、回答时间与版本/片段定位；一条回答引用多个片段仍只算 1 条 | **`ADMIN`** | ✅ H-007 |

## 七之二、内控对账与 Agent 轨迹（M15 / 阶段 4）

| 接口 | 说明 | 认证 | 状态 |
| --- | --- | --- | --- |
| `GET /api/v1/admin/policy/coverage` | **覆盖矩阵**：生效条款 × 各品类审批链逐条比对；`mode` 显式区分 `EXACT / PROBE / NONE` | **`ADMIN`** | ✅ M15 / 语义收口 |
| `GET /api/v1/admin/policy/deviations` | **偏差报告**：只统计 `APPROVED / REJECTED` 的实际执行，并单列匹配、实际评估、未知锚点、未锚定审批流 | **`ADMIN`** | ✅ M15 / 语义收口 |
| `GET /api/v1/admin/policy/deviations/analysis` | **偏差解释证据卡**：关联提交时决策记录，输出确定性 findings、建议与证据限制；不调用 LLM、不写业务 | **`ADMIN`** | ✅ 阶段 5A |
| `POST /api/v1/admin/policy/deviations/explain` | **偏差解释归纳**：用 OpenAI 兼容模型只归纳证据卡；输出过 JSON、字段长度与单号白名单校验 | **`ADMIN`** | ✅ 阶段 5B |
| `GET /api/v1/admin/clauses` | 条款清单（含确认状态） | **`ADMIN`** | ✅ M15 |
| `POST /api/v1/admin/clauses/{id}/confirm` | **条款确认**（人确认后才参与核查） | **`ADMIN`** | ✅ M15 |
| `GET /api/v1/admin/agent-runs`、`/{run_id}` | **Agent 轨迹只读**（列表 + 单步详情；轨迹是证据，无写入口） | **`ADMIN`**（可见范围进 `WHERE`） | ✅ 阶段 4 |
| `GET /api/v1/admin/audit` | **管理动作审计只读**（预算/策略/供应商/品类/部门/账号/知识库制度（上传/重试/停用/恢复）的 before/after；只追加） | **`ADMIN`** | ✅ 批次 A2 / H-002 |

### SSE 事件顺序（协议的一部分）

```
meta  → 会话 id、来源列表、是否调用模型、为什么
step  → Agent 执行步骤（只有走 Agent 时有；`tool_call` / `tool_result` / `guard`）
delta → 正文片段（可能很多条；未调用模型时只有一条）
done  → 结束（带落库后的消息 id、引用校验结果、token、成本、Agent 轮次与停止原因）
error → 出错（**不静默截断**）
```

`meta` **必须先发**：用户能在正文还没出来时就先看到引用来源，信任感强很多；
反过来（先出正文再补来源）用户读完一段断言才发现没有出处，那时的体感是"它在编"。

### `POST /api/v1/chat/confirm-draft` 为什么需要它

`create_purchase_draft` 是**写工具**，标 `mutating=True`：模型第一次调用**只校验、不落库**，
返回一个确认令牌；**人确认之后**才真正创建。理由 —— 草稿也不是无害的：
它占单号、出现在列表里、可能被同事当成真需求去审批。

| 要点 | 做法 |
| --- | --- |
| 请求体 | `{"proposal_id": "...", "confirmation_token": "...", "draft": {...完整提案...}}` |
| 令牌绑定 | `uuid5(actor + proposal_id + 规范化 JSON)`；内容或提案 ID 改变即不匹配 → **404**。同一提案重复确认重放，独立同内容提案可分别创建 |
| 用谁的身份执行 | **确认者自己**（不是 Agent 的）；走**同一个用例** `create_draft` |
| 幂等键 | **令牌本身** —— 重复点确认返回 `replayed=true`，不会建第二张 |
| 未知字段 | 一律拒绝（`**kwargs` 是注入通道） |

✅ 确认卡展示品类、需求日期、动态表单、全部明细、总金额，并明确标注“尚未创建”。
Agent 品类目录与提交预演工具只供原生 Agent，不暴露到 MCP。

## 八、维护规则

- 新增/改动接口时更新本表；**接口清单只在这里有一份**
- 权限口径变化改 [../domain/权限矩阵.md](../domain/权限矩阵.md)（两处的分工是：
  本文件说"有哪些接口"，那份说"谁能用"）
