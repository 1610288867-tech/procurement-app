/** 路由表。
 *
 * M3 起分三层：
 *   /            公开（环境自检，排查用）
 *   /login       公开
 *   其余业务页   要求登录；/admin 还要求 ADMIN 角色
 *
 * 守卫在 `components/RequireAuth.tsx`。它只管体验，
 * **真正的权限由后端独立校验** —— 前端藏菜单拦不住 Postman。
 */

import { lazy, Suspense } from "react";
import { Route, Routes } from "react-router-dom";

import RequireAuth from "./components/RequireAuth";
import { BUDGET_ROLES, FULFILLMENT_ROLES } from "./lib/roles";

const Home = lazy(() => import("./pages/Home"));
const Login = lazy(() => import("./pages/Login"));
const SupplierList = lazy(() => import("./pages/SupplierList"));
const RequestList = lazy(() => import("./pages/requester/RequestList"));
const RequestNew = lazy(() => import("./pages/requester/RequestNew"));
const RequestDetail = lazy(() => import("./pages/requester/RequestDetail"));
const TaskList = lazy(() => import("./pages/approver/TaskList"));
const TaskDetail = lazy(() => import("./pages/approver/TaskDetail"));
const BudgetBoard = lazy(() => import("./pages/finance/BudgetBoard"));
const Fulfillment = lazy(() => import("./pages/Fulfillment"));
const Chat = lazy(() => import("./pages/Chat"));
const AgentTasks = lazy(() => import("./pages/AgentTasks"));
const AdminKnowledge = lazy(() => import("./pages/admin/Knowledge"));
const AdminSuppliers = lazy(() => import("./pages/admin/Suppliers"));
const AdminUsers = lazy(() => import("./pages/admin/Users"));
const AdminCategories = lazy(() => import("./pages/admin/Categories"));
const AdminBudgets = lazy(() => import("./pages/admin/Budgets"));
const AdminPolicyCoverage = lazy(() => import("./pages/admin/PolicyCoverage"));
const AdminDecisionWorkbench = lazy(() => import("./pages/admin/DecisionWorkbench"));
const AdminAgentRuns = lazy(() => import("./pages/admin/AgentRuns"));
const AdminAuditLog = lazy(() => import("./pages/admin/AuditLog"));
const AdminChatBadCases = lazy(() => import("./pages/admin/ChatBadCases"));
const AdminSupplierPerformance = lazy(() => import("./pages/admin/SupplierPerformance"));
const NotFound = lazy(() => import("./pages/NotFound"));

/** 分块加载期间的兜底：保持与骨架一致的占位高度即可。 */
function RouteFallback() {
  return <div style={{ padding: 24, color: "#64716b" }}>加载中…</div>;
}

export default function AppRoutes() {
  return (
    <Suspense fallback={<RouteFallback />}>
      <Routes>
      <Route path="/" element={<Home />} />
      <Route path="/login" element={<Login />} />

      <Route
        path="/suppliers"
        element={
          <RequireAuth>
            <SupplierList />
          </RequireAuth>
        }
      />

      {/* 采购申请列表与详情：**查看不要求归属部门** —— 后端本来就允许
          ADMIN / GM 跨部门看（domain/permissions），无部门的系统管理员
          也会被这里挡住，首页"最近申请"、供应商绩效的链接点进去 404。
          「查看谁能看」由后端的可见范围判定；「发起申请」才需要部门
          （部门决定预算与审批链），所以只有 /requests/new 保留 requireDepartment。 */}
      <Route
        path="/requests"
        element={
          <RequireAuth>
            <RequestList />
          </RequireAuth>
        }
      />
      <Route
        path="/requests/new"
        element={
          <RequireAuth requireDepartment>
            <RequestNew />
          </RequireAuth>
        }
      />
      <Route
        path="/requests/:id"
        element={
          <RequireAuth>
            <RequestDetail />
          </RequireAuth>
        }
      />

      {/* 审批（M6）：不限角色，登录即可 ——
          「我的待办」对谁都是空的还是满的，由**后端按当前级过滤**决定，
          前端不预先按角色判断（那样只会把"该不该看到"讲成两套规则）。 */}
      <Route
        path="/approvals/tasks"
        element={
          <RequireAuth>
            <TaskList />
          </RequireAuth>
        }
      />
      <Route
        path="/approvals/tasks/:id"
        element={
          <RequireAuth>
            <TaskDetail />
          </RequireAuth>
        }
      />

      {/* 预算看板（M7）：**只读**，财务与管理员可见。
          "看钱"与"改钱"刻意分成两个入口 —— 改预算仍然只走 /admin/budgets。 */}
      <Route
        path="/budgets"
        element={
          <RequireAuth roles={[...BUDGET_ROLES]}>
            <BudgetBoard />
          </RequireAuth>
        }
      />

      {/* 履约工作台（M10）：询价定标 → 下单收货 → 收票匹配 → 付款归档。
          守卫给的是**三个履约角色之一**（采购 / 收货 / 财务）—— 与后端各接口的
          `require_roles` 同源。页面内部再按角色决定显示哪几个队列，
          所以一个只有 RECEIVER 的账号进来只会看到"待收货"。
          注意：这里**不放** `requireDepartment` —— 收货与付款是公司级职责，
          不需要归属部门（财务账号本来就可能不属于任何业务部门）。 */}
      <Route
        path="/fulfillment"
        element={
          <RequireAuth roles={[...FULFILLMENT_ROLES]}>
            <Fulfillment />
          </RequireAuth>
        }
      />

      {/* 制度助手（M11）：**登录即可**，不限角色 —— 制度是给所有人看的，
          与后端 `/api/v1/chat*` 的口径一致（那边也只要求登录）。
          会话历史只列自己的，那一条由后端按 `user_id` 过滤。 */}
      <Route
        path="/chat"
        element={
          <RequireAuth>
            <Chat />
          </RequireAuth>
        }
      />

      <Route
        path="/agent-tasks"
        element={
          <RequireAuth>
            <AgentTasks />
          </RequireAuth>
        }
      />

      {/* 知识库管理（M11）：仅管理员。改知识库等于改"制度依据"，
          而依据被改过之后所有回答的可信度都会变 ——
          所以它的入口与 `/admin/*` 其余项放在一起。 */}
      <Route
        path="/admin/knowledge"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminKnowledge />
          </RequireAuth>
        }
      />

      <Route
        path="/admin/suppliers"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminSuppliers />
          </RequireAuth>
        }
      />
      {/* 账号生命周期（审查添加项 2，2026-12-22）：仅管理员。
          停用/解冻/改角色部门/重置口令都写审计；不能对本人执行。 */}
      <Route
        path="/admin/users"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminUsers />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/categories"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminCategories />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/budgets"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminBudgets />
          </RequireAuth>
        }
      />
      {/* 制度落地（M15）：仅管理员。"哪条制度没落到策略上"是内控视角，
          会直接暴露策略的漏洞 —— 与 `/admin/*` 其余项同一口径。 */}
      <Route
        path="/admin/policy-coverage"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminPolicyCoverage />
          </RequireAuth>
        }
      />
      {/* 内控决策工作台（阶段 3）：仅管理员。条款确认、决策图和重放会暴露
          内控缺口与历史策略原文，因此入口与制度落地同级同权限。 */}
      <Route
        path="/admin/decision-workbench"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminDecisionWorkbench />
          </RequireAuth>
        }
      />
      {/* Agent 轨迹（阶段 4.2）：仅管理员。轨迹里有**别人的提问原文**，
          普通用户不该看到同部门的同事问了什么 —— 这是内控视角，不是"自己的记录"。 */}
      <Route
        path="/admin/agent-runs"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminAgentRuns />
          </RequireAuth>
        }
      />
      {/* 审计日志（批次 A2）：仅管理员。这里记的是"谁改了预算/策略/账号"，
          属于内控证据，不是个人操作历史。 */}
      <Route
        path="/admin/audit"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminAuditLog />
          </RequireAuth>
        }
      />
      {/* 坏例池（H-008）：仅管理员。用户评价内容里可能含业务提问原文。 */}
      <Route
        path="/admin/chat-bad-cases"
        element={
          <RequireAuth roles={["ADMIN"]}>
            <AdminChatBadCases />
          </RequireAuth>
        }
      />
      {/* 供应商绩效（阶段 6.2）：采购/财务/管理员。
          里面有同行报价与中标价的差额 —— 申请人看到等于摊开比价底牌。 */}
      <Route
        path="/admin/supplier-performance"
        element={
          <RequireAuth roles={["ADMIN", "PROCUREMENT", "FINANCE"]}>
            <AdminSupplierPerformance />
          </RequireAuth>
        }
      />
      {/* 兜底：地址打错 / 链接过期时给一条回去的路。
          放在最后一行，React Router 按顺序匹配，前面的具体路径优先。 */}
      <Route path="*" element={<NotFound />} />
      </Routes>
    </Suspense>
  );
}
