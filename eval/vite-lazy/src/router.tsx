/** 路由表（懒加载对照版）。
 *
 * 与主线 router.tsx 唯一的差异：页面组件改为 React.lazy 按路由代码分割，
 * 外层套一个 Suspense 兜底；路由路径、守卫与角色列表一字未改。
 * 目的：把「路由级懒加载后的 Vite」作为同口径对照，验证主线
 * 「整包前置」是实现问题还是 Vite 技术上限。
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
const AdminKnowledge = lazy(() => import("./pages/admin/Knowledge"));
const AdminSuppliers = lazy(() => import("./pages/admin/Suppliers"));
const AdminCategories = lazy(() => import("./pages/admin/Categories"));
const AdminBudgets = lazy(() => import("./pages/admin/Budgets"));
const AdminPolicyCoverage = lazy(() => import("./pages/admin/PolicyCoverage"));
const AdminAgentRuns = lazy(() => import("./pages/admin/AgentRuns"));
const AdminAuditLog = lazy(() => import("./pages/admin/AuditLog"));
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

        {/* 采购申请（M5）：不限角色，但**要求账号有归属部门**。 */}
        <Route
          path="/requests"
          element={
            <RequireAuth requireDepartment>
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
            <RequireAuth requireDepartment>
              <RequestDetail />
            </RequireAuth>
          }
        />

        {/* 审批（M6）：不限角色，登录即可。 */}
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

        {/* 预算看板（M7）：只读，财务与管理员可见。 */}
        <Route
          path="/budgets"
          element={
            <RequireAuth roles={[...BUDGET_ROLES]}>
              <BudgetBoard />
            </RequireAuth>
          }
        />

        {/* 履约工作台（M10）：三个履约角色之一可见。 */}
        <Route
          path="/fulfillment"
          element={
            <RequireAuth roles={[...FULFILLMENT_ROLES]}>
              <Fulfillment />
            </RequireAuth>
          }
        />

        {/* 制度助手（M11）：登录即可。 */}
        <Route
          path="/chat"
          element={
            <RequireAuth>
              <Chat />
            </RequireAuth>
          }
        />

        {/* 知识库管理（M11）：仅管理员。 */}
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
        {/* 制度落地（M15）：仅管理员。 */}
        <Route
          path="/admin/policy-coverage"
          element={
            <RequireAuth roles={["ADMIN"]}>
              <AdminPolicyCoverage />
            </RequireAuth>
          }
        />
        {/* Agent 轨迹（阶段 4.2）：仅管理员。 */}
        <Route
          path="/admin/agent-runs"
          element={
            <RequireAuth roles={["ADMIN"]}>
              <AdminAgentRuns />
            </RequireAuth>
          }
        />
        {/* 审计日志（批次 A2）：仅管理员。 */}
        <Route
          path="/admin/audit"
          element={
            <RequireAuth roles={["ADMIN"]}>
              <AdminAuditLog />
            </RequireAuth>
          }
        />
        {/* 供应商绩效（阶段 6.2）：采购/财务/管理员。 */}
        <Route
          path="/admin/supplier-performance"
          element={
            <RequireAuth roles={["ADMIN", "PROCUREMENT", "FINANCE"]}>
              <AdminSupplierPerformance />
            </RequireAuth>
          }
        />
        {/* 兜底：地址打错 / 链接过期时给一条回去的路。 */}
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Suspense>
  );
}
