# ER 图与当前数据模型

> 当前共 **40 张业务表**。本文维护表清单、关系和关键不变量；字段类型、默认值、索引和约束的实现事实以
> `backend/app/infrastructure/records/` 与 `backend/migrations/versions/` 为准。
> 22 表规划及早期实现进度见 [历史快照](history/ER-图-全文-2026-12-01.md)。
> 最后更新：2026-12-16

## 一、表清单

| 分组 | 表 | 职责 |
| --- | --- | --- |
| 组织与账号 | `departments` | 部门树、启停和上下级关系 |
|  | `users` | 账号、部门、口令哈希、启停与 `token_version` |
|  | `user_roles` | 用户与角色的多对多关系 |
| 主数据 | `suppliers` | 供应商准入、资质有效期、停用原因 |
|  | `purchase_categories` | 品类、动态表单 schema、审批策略及版本 |
|  | `budgets` | 部门 × 年度 × 品类的总额、预留、实付和版本 |
|  | `budget_transactions` | RESERVE / RELEASE / SPEND / REFUND 对账流水 |
| 采购申请 | `purchase_requests` | 申请主单、状态、版本、需求日期和动态表单结果 |
|  | `purchase_items` | 申请明细、单位、数量、单价和行金额 |
|  | `request_events` | 申请只追加事件与时间线 |
|  | `idempotency_records` | 幂等占位、载荷指纹和可重放响应 |
|  | `attachments` | 附件元数据、私有对象键、哈希和软删除 |
| 审批 | `approval_flows` | 审批实例、当前级、策略快照与策略版本 |
|  | `approval_tasks` | 或签/会签任务、候选人、决定和意见 |
|  | `clauses` | 条款来源、人工确认、可核查性和审批要求 |
|  | `decision_records` | 提交时输入、策略、条款与输出审批链的追加式决策快照 |
| 履约 | `quotations` | 报价单价、有效期、状态、定标理由和附件 |
|  | `purchase_orders` | 订单快照、供应商、金额和承诺交期 |
|  | `purchase_order_lines` | 独立订单明细快照 |
|  | `goods_receipts` | 收货单、订单、收货人和时间 |
|  | `goods_receipt_lines` | 每个订单行的验收合格数量 |
|  | `invoices` | 多张发票、有效/作废状态、金额、税额和影像 |
|  | `payments` | 付款尝试、金额、状态、失败原因和累计退款 |
|  | `payment_refunds` | 只追加的每次退款明细 |
| 知识库与对话 | `knowledge_docs` | 制度身份、版本、原文、处理状态和启停 |
|  | `knowledge_chunks` | 切片正文、向量、序号和定位信息 |
|  | `chat_sessions` | 用户自己的会话 |
|  | `chat_messages` | 问题、回答、引用快照、评测与用量信息 |
|  | `chat_feedback` | 一人一票的回答反馈与坏例草稿池 |
|  | `agent_runs` | Agent 状态、轨迹、回答、停止原因和单调版本 |
|  | `agent_tasks` | 持久长任务目标、租约、版本和结果 |
|  | `agent_task_events` | 只追加任务状态事实 |
| 内控与运行时 | `audit_logs` | 成功管理动作的白名单 before/after |
|  | `denied_attempts` | 被拒绝请求的独立安全留痕 |
|  | `rate_limit_events` | 共享限流与配额事件 |
|  | `rate_limit_leases` | 原子限流租约 |
|  | `circuit_breaker_state` | 按模型共享的熔断与半开状态 |
|  | `policy_deviation_snapshots` | 审批事件驱动的单行确定性偏差证据卡 |
|  | `event_outbox` | 白名单事件的 Outbox 与跨来源去重键 |
|  | `event_deliveries` | 按收件人展开的只追加通知投递事实 |

数据库中的 `alembic_version` 是迁移元数据，恢复演练留下的 `pitr_probe` 是验证证据，均不计入 40 张业务表。

## 二、主业务关系

```text
departments ──< users ──< user_roles
    │             │
    │             └──< purchase_requests >── purchase_categories
    │                          │
    └──< budgets >─────────────┤
                               ├──< purchase_items
                               ├──< request_events
                               ├──< attachments
                               ├──< approval_flows ──< approval_tasks
                               ├──< quotations
                               ├──< purchase_orders ──< purchase_order_lines
                               ├──< goods_receipts ──< goods_receipt_lines
                               ├──< invoices
                               └──< payments ──< payment_refunds
```

- `purchase_requests.amount_total` 由后端按申请明细重算，订单金额也由订单行重算。
- `purchase_requests.budget_id` 是有意的软引用；历史申请与后续预算行可能脱离，证据包须标记 `DETACHED`。
- 订单行是独立凭证快照，不因申请后续编辑而变化。
- 一个申请可有多张发票和多次付款尝试；失败、作废和退款记录均保留。
- 付款部分唯一索引限制当前有效尝试，`UNIQUE(request_id, attempt_no)` 区分历史尝试。

## 三、审批关系与当前级

```text
purchase_categories.approval_policy + version
                  │ 提交时复制
                  ▼
purchase_requests ──< approval_flows
                         ├── policy_snapshot / policy_version / policy_snapshot_schema_version
                         ├── approver_selection（每级候选与实际选择事实）
                         ├── current_step_order
                         └──< approval_tasks
                                ├── step_order / role / mode
                                ├── assignee_id / decided_by
                                ├── status / comment / version
                                └── clause_key / clause_version
purchase_requests ──1── decision_records（提交事务写入）
```

- 所有审批任务可在提交时建立，但只有 `step_order = current_step_order` 的当前级可处理。
- `SINGLE` 表示该级任一合格人员处理；`ALL` 表示预分配人员全部处理，
  人数上限 5，超过按 `full_name, id` 稳定裁剪并保存候选/选择计数。
- 提交人排除、部门范围和当前级判断都必须进入实际查询或条件更新。
- 历史策略通过快照、品类版本和快照结构版本复核；未知结构版本只读，不用当前品类策略覆盖历史解释。
- 新锚点按 `(clause_key, clause_version)` 归因；缺版本的存量锚点按证据不足单列。
- `decision_records` 只追加和读取：保存输入、策略、命中条款和输出链；重放不读取现行策略，也没有任务、预算、事件或状态副作用。

## 四、预算与资金关系

```text
budgets 1 ──< budget_transactions >── purchase_requests
                         │
                         ├── RESERVE：提交占用
                         ├── RELEASE：驳回、撤回或实付差额释放
                         ├── SPEND：成功付款结转
                         └── REFUND：退款冲回

payments 1 ──< payment_refunds
payments.refunded_fen = 当前累计退款；部分退仍为 PAID，退满才 REFUNDED
```

- 可用预算 = 总额 − 预留 − 实付；占用使用数据库条件更新，不能先查再写。
- 预算流水包含申请引用和种类约束，防止同一业务动作重复记账。
- 申请、付款、退款、事件和预算之间通过对账与证据包核对，不另造一份汇总真相。

## 五、知识库、Agent 与条款

```text
knowledge_docs ──< knowledge_chunks
      │                  │
      │                  └── clauses 的来源引用
      │
chat_sessions ──< chat_messages.sources（JSONB 引用快照）
      │                  │
      ├──< chat_feedback
      ├──< agent_runs     └── GIN 支持按精确 doc_id 反查
      └──< agent_tasks ──< agent_task_events

policy_deviation_snapshots ←─ 审批事件确定性刷新

agent_runs.version + status 防止旧 Worker 覆盖新 Worker
```

- 检索只选择当前生效且启用的制度版本；不同 embedding 模型不混用向量。
- 引用来源随回答保存不可变快照，不单独建 `chat_sources` 表。
- 条款必须保留来源并经人工确认后才参与核查；不可机械核查不能冒充已覆盖。
- Agent 轨迹只追加事实证据，续跑和收尾使用状态与版本条件。
- 长任务只执行只读问答；任务完成/失败才生成投递事件。

## 5.1 白名单事件投递

```text
request_events / policy_deviation_snapshots / agent_task_events
                  │ 白名单路由
                  ▼
event_outbox 1 ──< event_deliveries >── users
```

- `event_outbox.event_id` 去重审批完成/驳回、发票匹配失败、可行动偏差投影和任务完成/失败。
- `request_id` 或 `task_id` 是首批线程键；偏差投影用源事件 ID 派生稳定通知 ID。
- 收件人只按固定受众展开：业务事件给申请所有者，偏差告警给活跃管理员，任务结果给任务所有者。
- 投递记录只追加；API 按 `recipient_id + seq` 增量读取，不提供外部信道或自动业务动作。

## 六、审计与运行时表的分工

| 表 | 回答的问题 |
| --- | --- |
| `request_events` | 这张申请发生过哪些业务变化 |
| `audit_logs` | 哪个管理动作由谁执行，白名单前后值是什么 |
| `denied_attempts` | 谁在哪个接口被拒绝，原因和 request_id 是什么 |
| `rate_limit_events` / `rate_limit_leases` | 共享限流与配额如何判定 |
| `circuit_breaker_state` | 模型连续失败、熔断和半开状态如何跨请求共享 |
| `event_outbox` / `event_deliveries` | 哪个白名单事件需要通知谁，客户端如何按水位重放 |

## 七、主单状态机

```text
DRAFT → IN_APPROVAL → SOURCING → AWARDED → ORDERED → RECEIVED
      → INVOICED → PAID → CLOSED

REJECTED / WITHDRAWN / DISCARDED 为独立终止或退出分支
```

实际合法转移以 `domain/state_machine.py` 为准。当前不包含部分收货状态；新增状态必须同步修改枚举、转移、数据库 CHECK 和测试。
