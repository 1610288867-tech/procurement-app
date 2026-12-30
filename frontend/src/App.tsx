/** 应用外壳：查询客户端 + 路由 + 「侧边栏 + 顶栏 + 内容区」（M4 建，样式参考主流后台再刷一遍）。
 *
 * ============================ 布局 ============================
 *   ┌──────────┬──────────────────────────────────────────────┐
 *   │ 品牌      │ 顶栏：面包屑（我在哪） ＋ 环境标记            │
 *   ├──────────┼──────────────────────────────────────────────┤
 *   │ 导航分组  │ 内容区（页面自己排版）                        │
 *   │ …        │                                              │
 *   │ 账号卡片  │                                              │
 *   └──────────┴──────────────────────────────────────────────┘
 *
 * 三条不肯让步的约定：
 *
 * 1. **菜单按角色渲染，但它只是体验优化** —— 后端每个接口都会独立校验
 *    （见 components/RequireAuth.tsx 的说明）。前端隐藏菜单拦不住 Postman。
 * 2. **导航项的集合与顺序不要随手改**：浏览器自检拿 `[data-testid=app-nav]` 里的
 *    `<a>` 文本**逐个对**（requester 那条是"恰好这几项"）。要加菜单，
 *    先想清楚自检那条断言要不要同步改。
 * 3. **登录页不套外壳**：`/login` 是全屏分栏（左品牌介绍 + 右表单），
 *    一屏里同时出现"侧边栏显示已登录"和"中间摆着登录表单"是自相矛盾的。
 *
 * 响应式只做一件事：窄屏时侧边栏折到顶部并横向排开。
 * 不做抽屉、不做汉堡菜单 —— 这个系统的用户是办公场景，桌面为主，
 * 多一层交互状态就多一类 bug，而它换不来实际收益。
 */

import {
  Activity,
  BarChart3,
  BookOpen,
  FileText,
  Inbox,
  Package,
  ShieldCheck,
  Tag,
  Truck,
  Wallet,
} from "lucide-react";

import {
  MutationCache,
  QueryCache,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { useEffect } from "react";
import { BrowserRouter, Link, NavLink, useLocation, useNavigate } from "react-router-dom";

import { useLogout, useMe } from "./api/hooks/useAuth";
import { useTodoList } from "./api/hooks/useApprovals";
import { ApiError } from "./api/client";
import { useRequests } from "./api/hooks/useRequests";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { FeedbackProvider, useToast } from "./components/Feedback";
import { canFulfill as canFulfillByRole, canSeeBudgets as canSeeBudgetsByRole } from "./lib/roles";
import AppRoutes from "./router";

/** 这是"数据被别人改了"的 409 吗？（2B.6 / #23，2026-12-22）
 *
 * 全局处理只认 `CONFLICT`（乐观锁版本过期 / 状态已变化）：
 *   - `IDEMPOTENCY_KEY_MISMATCH` 是"键配载荷"对不上，该换键（D8），
 *     刷页面拿不到任何"新版本"，由各表单自己处理；
 *   - 其余 409（同键异载荷之外的幂等瞬时冲突等）也不属于"页面数据旧了"。
 */
export function isVersionConflict(error: unknown): boolean {
  return (
    error instanceof ApiError && error.status === 409 && error.code === "CONFLICT"
  );
}

/** 版本冲突的页面事件：QueryClient 建在 React 树外面拿不到 toast，
 *  这里发一个窗口事件，树内的 `ConflictToastBridge` 负责亮提示。 */
const VERSION_CONFLICT_EVENT = "procurement:version-conflict";

const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: (error) => handleGlobalConflict(error),
  }),
  mutationCache: new MutationCache({
    onError: (error) => handleGlobalConflict(error),
  }),
  defaultOptions: {
    queries: {
      // 只重试"值得重试"的错误：401（登录页接管）、403（无权，重试也没用）、
      // 404（不存在）、422（参数错，服务器明确拒绝）都不重试 ——
      // 对它们重试只会把失败时间拉长三倍，还给用户"转一下就好"的错觉。
      // 429（限流，稍后能成）与 5xx/网络失败值得再试两次。
      retry: (failureCount, error) => {
        const status = (error as { status?: number }).status ?? 0;
        if ([401, 403, 404, 422].includes(status)) return false;
        return status === 429 || status === 0 || status >= 500 ? failureCount < 2 : false;
      },
      refetchOnWindowFocus: false,
    },
  },
});

/** 全局版本冲突处理（2B.6 / #23）：失效查询让页面拿到**新版本**，
 *  并发一个窗口事件让树内的桥组件亮"请重试"提示。
 *  只认 CONFLICT —— 幂等键冲突（IDEMPOTENCY_KEY_MISMATCH）等不走这里。
 *  表单自己的 onError 照常执行：全局这层**不碰表单状态**，
 *  用户填的金额、理由、意见一个字都不会丢。 */
function handleGlobalConflict(error: unknown): void {
  if (!isVersionConflict(error)) return;
  void queryClient.invalidateQueries();
  window.dispatchEvent(new CustomEvent(VERSION_CONFLICT_EVENT));
}

const navLinkClass = ({ isActive }: { isActive: boolean }) =>
  "relative flex h-10 shrink-0 items-center gap-2.5 rounded-lg px-3 text-sm transition-colors duration-150 " +
  (isActive
    ? "bg-primary font-medium text-primary-fg before:absolute before:left-1 before:top-1/2 before:hidden before:h-4 before:w-[3px] before:-translate-y-1/2 before:rounded-full before:bg-accent md:bg-white/10 md:text-sidebar-fg md:before:block"
    : "text-body hover:bg-hover hover:text-ink md:bg-transparent md:text-sidebar-muted md:hover:bg-white/[0.06] md:hover:text-sidebar-fg") +
    " focus-visible:outline-primary md:focus-visible:outline-sidebar-fg";

/** 导航图标：lucide 线性图标（18px / strokeWidth 1.6），`currentColor` 跟随文字色。
 *  单独抽出来是为了让菜单项只写一次 `<NavItem icon={…}>`。映射表保持"名字 → 组件"，
 *  菜单数据不用改。 */
const ICONS: Record<string, typeof Activity> = {
  pulse: Activity,
  doc: FileText,
  inbox: Inbox,
  truck: Truck,
  chart: BarChart3,
  tag: Tag,
  shield: ShieldCheck,
  wallet: Wallet,
  // M10 履约工作台。**不复用 `inbox`**：那一个已经是「我的待办」的图标，
  // 两个菜单项长一样时用户会靠读数第二遍来区分——图标就白放了。
  box: Package,
  // M11 制度助手：一本翻开的书（"查制度"最直白的形状）
  book: BookOpen,
};

function Icon({ name }: { name: string }) {
  const Glyph = ICONS[name] ?? FileText;
  return <Glyph aria-hidden="true" className="h-[18px] w-[18px] shrink-0" strokeWidth={1.6} />;
}

function NavItem({
  to,
  end,
  icon,
  badge,
  children,
}: {
  to: string;
  end?: boolean;
  icon?: string;
  badge?: number;
  children: string;
}) {
  return (
    <NavLink to={to} end={end} className={navLinkClass} data-nav-to={to}>
      {icon && <Icon name={icon} />}
      {children}
      {typeof badge === "number" && badge > 0 && (
        <span className="ml-auto inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-accent px-1.5 text-[11px] font-semibold tabular-nums text-white">
          {badge}
        </span>
      )}
    </NavLink>
  );
}

/** 分组小标题：只占位、不可点（不是 `<a>`，所以自检的菜单项断言不会数到它）。 */
function NavGroup({ children }: { children: string }) {
  return (
    <p className="mt-5 hidden shrink-0 px-3 pb-1 text-[11px] font-medium tracking-wide text-sidebar-muted/80 md:block">
      {children}
    </p>
  );
}

function Sidebar() {
  const me = useMe();
  const logout = useLogout();
  const navigate = useNavigate();
  const isAdmin = me.data?.roles.includes("ADMIN") ?? false;
  // 能不能发起采购申请，看**有没有部门**，不看角色：
  // 部门决定预算归属与审批链，没有它连草稿都建不出来（后端 422 `NO_DEPARTMENT`）。
  // 判据与路由守卫 `RequireAuth requireDepartment` 必须同源，否则会出现
  // "菜单里有、点进去被拦"或反过来的错配。
  const canRequest = me.isSuccess && Boolean(me.data?.department_id);
  // 预算看板（M7）是**只读**的：财务与管理员的职责里都包含"看钱"，
  // 而改钱仍然只走管理员那条路径。判据与路由守卫的角色列表必须同源 ——
  // 所以两处都引同一份 `lib/roles.ts`（M14.2 收口）。
  const canSeeBudgets = me.isSuccess && canSeeBudgetsByRole(me.data?.roles);

  // 「履约工作台」（M10）：三个履约角色之一可见。
  // ⚠️ 这条判断与 `router.tsx` 里那条路由守卫的**角色列表必须同源** ——
  // 以前两边各写一份字面量、靠注释提醒"一起改"，现在都引 `lib/roles.ts`。
  const canFulfill = me.isSuccess && canFulfillByRole(me.data?.roles);
  // 阶段 6.2：绩效页里有同行报价与中标价的差额，只给采购/财务/管理员。
  // 与接口的角色门槛保持一致：界面隐藏只是体验，后端 `require_roles` 才是边界。
  const canSeeSupplierPerformance = Boolean(
    me.data?.roles.some(
      (role) => role === "ADMIN" || role === "PROCUREMENT" || role === "FINANCE",
    ),
  );
  const todo = useTodoList(1, 0, me.isSuccess);
  const isRequester = canRequest && me.data?.roles.includes("REQUESTER") === true;
  const drafts = useRequests({ status: "DRAFT", limit: 1, enabled: isRequester });

  const location = useLocation();
  useEffect(() => {
    const navPaths = [
      "/",
      "/requests",
      "/approvals/tasks",
      "/suppliers",
      "/chat",
      "/fulfillment",
      "/budgets",
      "/admin/categories",
      "/admin/suppliers",
      "/admin/budgets",
      "/admin/knowledge",
      "/admin/policy-coverage",
      "/admin/decision-workbench",
      "/admin/agent-runs",
      "/agent-tasks",
      "/admin/audit",
      "/admin/supplier-performance",
    ];
    const activeNavPath = navPaths.find(
      (path) =>
        location.pathname === path ||
        (path !== "/" && location.pathname.startsWith(`${path}/`)),
    );
    if (!activeNavPath) return;
    const escapedPath = CSS.escape(activeNavPath);
    document
      .querySelector<HTMLElement>(`[data-nav-to="${escapedPath}"]`)
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [location.pathname]);

  return (
    <aside className="flex w-full shrink-0 flex-col gap-3 bg-section p-4 md:sticky md:top-0 md:h-screen md:w-60 md:border-r md:border-white/5 md:bg-sidebar md:p-4 md:text-sidebar-fg">
      <Link to="/" className="flex shrink-0 items-center gap-3 focus-visible:outline-primary md:focus-visible:outline-sidebar-fg">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary text-sm font-semibold text-primary-fg">
          采
        </span>
        <span className="min-w-0">
          <span className="block truncate text-sm font-semibold text-ink md:text-sidebar-fg">
            企业采购审批
          </span>
          <span className="block text-xs text-muted md:text-sidebar-muted">
            本地演示环境
          </span>
        </span>
      </Link>

      <nav
        data-testid="app-nav"
        className="scroll-dark relative flex scroll-px-2 gap-1 overflow-x-auto pb-1 md:min-h-0 md:flex-1 md:flex-col md:overflow-x-visible md:overflow-y-auto md:pb-0"
      >
        {!me.data && (
          <p className="shrink-0 px-3 text-sm text-muted md:text-sidebar-muted">未登录</p>
        )}
        {me.data && (
          <>
            <NavItem to="/" end icon="pulse">
              工作台
            </NavItem>
            <NavGroup>我的工作</NavGroup>
            {canRequest && (
              <NavItem
                to="/requests"
                icon="doc"
                badge={isRequester ? drafts.data?.total : undefined}
              >
                我的申请
              </NavItem>
            )}
            <NavItem to="/approvals/tasks" icon="inbox" badge={todo.data?.total}>
              我的待办
            </NavItem>
            <NavItem to="/agent-tasks" icon="pulse">
              Agent 任务
            </NavItem>
            <NavItem to="/chat" icon="book">
              制度助手
            </NavItem>

            <NavGroup>采购协同</NavGroup>
            <NavItem to="/suppliers" icon="truck">
              合格供应商
            </NavItem>
            {canFulfill && (
              <NavItem to="/fulfillment" icon="box">
                履约工作台
              </NavItem>
            )}
            {canSeeSupplierPerformance && (
              <NavItem to="/admin/supplier-performance" icon="truck">
                供应商绩效
              </NavItem>
            )}

            {canSeeBudgets && (
              <>
                <NavGroup>财务与经营</NavGroup>
                <NavItem to="/budgets" icon="chart">
                  预算看板
                </NavItem>
              </>
            )}

            {isAdmin && (
              <>
                <NavGroup>系统管理</NavGroup>
                <NavItem to="/admin/categories" icon="tag">
                  采购品类
                </NavItem>
                <NavItem to="/admin/suppliers" icon="shield">
                  供应商管理
                </NavItem>
                <NavItem to="/admin/users" icon="inbox">
                  账号管理
                </NavItem>
                <NavItem to="/admin/budgets" icon="wallet">
                  预算配置
                </NavItem>
                <NavItem to="/admin/knowledge" icon="book">
                  知识库
                </NavItem>
                <NavItem to="/admin/policy-coverage" icon="doc">
                  制度落地
                </NavItem>
                <NavItem to="/admin/decision-workbench" icon="pulse">
                  内控决策
                </NavItem>
                <NavItem to="/admin/agent-runs" icon="pulse">
                  Agent 轨迹
                </NavItem>
                <NavItem to="/admin/audit" icon="shield">
                  审计日志
                </NavItem>
                <NavItem to="/admin/chat-bad-cases" icon="doc">
                  坏例池
                </NavItem>
              </>
            )}
          </>
        )}
      </nav>

      <div className="mt-auto flex shrink-0 items-center justify-between border-t border-line pt-3 text-sm md:border-white/10">
        {me.data ? (
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <span
              aria-hidden="true"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white text-xs font-medium text-body md:bg-white/10 md:text-sidebar-fg"
            >
              {me.data.full_name.slice(0, 1)}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-body md:text-sidebar-fg">
                {me.data.full_name}
              </span>
              <span className="block truncate text-xs text-faint md:text-sidebar-muted">
                {me.data.roles.map((role) => ROLE_LABELS[role] ?? role).join(" · ")}
              </span>
            </span>
            <button
              type="button"
              className="shrink-0 rounded-lg px-2 py-1 text-muted transition-colors duration-150 hover:bg-hover hover:text-ink disabled:opacity-50 md:text-sidebar-muted md:hover:bg-white/10 md:hover:text-sidebar-fg"
              disabled={logout.isPending}
              onClick={() =>
                logout.mutate(undefined, {
                  onSuccess: () => navigate("/login", { replace: true }),
                })
              }
            >
              退出
            </button>
          </div>
        ) : (
          <NavLink
            to="/login"
            className="inline-block rounded-lg px-3 py-2 text-muted transition-colors duration-150 hover:bg-hover hover:text-ink md:text-sidebar-muted md:hover:bg-white/10 md:hover:text-sidebar-fg"
          >
            登录
          </NavLink>
        )}
      </div>
    </aside>
  );
}

/** 角色码 → 中文。账号区是给人读的；菜单可见性仍用原始角色码判断（lib/roles）。
 *  没有映射的码原样显示 —— 新角色忘了加映射的表现应该是"看到一个英文码"，
 *  而不是"账号区少了一段"。 */
const ROLE_LABELS: Record<string, string> = {
  REQUESTER: "申请人",
  APPROVER: "审批人",
  DEPT_MANAGER: "部门主管",
  DEPT_HEAD: "部门负责人",
  PROCUREMENT: "采购",
  RECEIVER: "收货",
  FINANCE: "财务",
  ADMIN: "管理员",
};

/** 路由 → 面包屑与页面名。**只写导航层级，不写业务状态。** */
const PAGE_LABELS: { match: RegExp; label: string; parent?: { label: string; to: string } }[] = [
  { match: /^\/$/, label: "工作台" },
  { match: /^\/requests\/new$/, label: "新建申请", parent: { label: "我的申请", to: "/requests" } },
  { match: /^\/requests\/[^/]+$/, label: "申请详情", parent: { label: "我的申请", to: "/requests" } },
  { match: /^\/requests$/, label: "我的申请" },
  { match: /^\/approvals\/tasks\/[^/]+$/, label: "审批任务", parent: { label: "我的待办", to: "/approvals/tasks" } },
  { match: /^\/approvals\/tasks$/, label: "我的待办" },
  { match: /^\/suppliers$/, label: "合格供应商" },
  { match: /^\/budgets$/, label: "预算看板" },
  // 履约工作台之前漏在 PAGE_LABELS 里，面包屑只剩一个"首页"
  { match: /^\/fulfillment$/, label: "履约工作台" },
  // M11：制度问答。**不限角色**（制度是给所有人看的），所以父级是「首页」。
  { match: /^\/chat$/, label: "制度助手" },
  { match: /^\/admin\/categories$/, label: "采购品类", parent: { label: "系统管理", to: "/" } },
  { match: /^\/admin\/suppliers$/, label: "供应商管理", parent: { label: "系统管理", to: "/" } },
  { match: /^\/admin\/users$/, label: "账号管理", parent: { label: "系统管理", to: "/" } },
  { match: /^\/admin\/budgets$/, label: "预算配置", parent: { label: "系统管理", to: "/" } },
  { match: /^\/admin\/knowledge$/, label: "知识库", parent: { label: "系统管理", to: "/" } },
  {
    match: /^\/admin\/policy-coverage$/,
    label: "制度落地",
    parent: { label: "系统管理", to: "/" },
  },
  {
    match: /^\/admin\/decision-workbench$/,
    label: "内控决策",
    parent: { label: "系统管理", to: "/" },
  },
  { match: /^\/agent-tasks$/, label: "Agent 任务" },
  {
    match: /^\/admin\/agent-runs$/,
    label: "Agent 轨迹",
    parent: { label: "系统管理", to: "/" },
  },
  {
    match: /^\/admin\/audit$/,
    label: "审计日志",
    parent: { label: "系统管理", to: "/" },
  },
  {
    match: /^\/admin\/chat-bad-cases$/,
    label: "坏例池",
    parent: { label: "系统管理", to: "/" },
  },
  {
    match: /^\/admin\/supplier-performance$/,
    label: "供应商绩效",
    parent: { label: "系统管理", to: "/" },
  },
];

function TopBar() {
  const location = useLocation();
  const current = PAGE_LABELS.find((item) => item.match.test(location.pathname));

  return (
    <div className="sticky top-0 z-10 hidden h-14 shrink-0 items-center justify-between gap-4 border-b border-line bg-page px-6 md:flex md:px-8">
      <nav aria-label="面包屑" className="flex items-center gap-1.5 text-xs">
        <Link to="/" className="text-muted transition-colors hover:text-ink">
          首页
        </Link>
        {current && current.label !== "工作台" && (
          <>
            <span className="text-faint">/</span>
            {current.parent ? (
              <>
                <Link
                  to={current.parent.to}
                  className="text-muted transition-colors hover:text-ink"
                >
                  {current.parent.label}
                </Link>
                <span className="text-faint">/</span>
              </>
            ) : null}
            <span className="text-body">{current.label}</span>
          </>
        )}
      </nav>

      <div className="flex items-center gap-3 text-xs text-muted">
        <span className="rounded-full border border-accent/25 bg-accent-bg px-2.5 py-1 text-accent">
          本地演示 · 合成数据
        </span>
        <a
          // 相对路径 + 代理（dev 走 vite、容器走 nginx）：写死后端地址在
          // 换端口或容器部署下必然 404（2026-12-20 审查）。
          href="/docs"
          target="_blank"
          rel="noreferrer"
          className="transition-colors hover:text-ink"
        >
          接口文档 ↗
        </a>
      </div>
    </div>
  );
}

/** 外壳。`/login` 走独立全屏布局（见文件头第 3 条）；`/chat` 是全高沉浸页：
 *  会话栏 + 消息流 + 固定输入区自己管理滚动，不套 max-w 容器、不随文档滚动 ——
 *  否则消息一长，输入框就被推出屏幕，"继续对话"要先滚动去找输入框。 */
function Shell() {
  const location = useLocation();

  if (location.pathname === "/login") {
    return (
      <div className="min-h-screen bg-page">
        <ErrorBoundary>
          <AppRoutes />
        </ErrorBoundary>
      </div>
    );
  }

  const immersive = location.pathname === "/chat";

  return (
    <div
      className={
        immersive
          ? "flex h-dvh flex-col overflow-hidden bg-page md:h-screen md:flex-row"
          : "flex min-h-screen flex-col bg-page md:flex-row"
      }
    >
      {/* 键盘用户先 Tab 到这里，回车直接跳到正文（跳过侧边栏十几项菜单） */}
      <a href="#main" className="skip-link">
        跳到主要内容
      </a>
      <Sidebar />
      <div className={"flex min-w-0 flex-1 flex-col" + (immersive ? " min-h-0" : "")}>
        <TopBar />
        {immersive ? (
          <main id="main" tabIndex={-1} className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div key={location.pathname} className="page-enter flex min-h-0 flex-1 flex-col">
              <ErrorBoundary>
                <AppRoutes />
              </ErrorBoundary>
            </div>
          </main>
        ) : (
          <main
            id="main"
            tabIndex={-1}
            className="min-w-0 flex-1 px-6 py-6 md:px-10 md:py-8"
          >
            <div key={location.pathname} className="page-enter mx-auto max-w-6xl space-y-6">
              <ErrorBoundary>
                <AppRoutes />
              </ErrorBoundary>
            </div>
          </main>
        )}
      </div>
    </div>
  );
}

/** 版本冲突提示桥（2B.6 / #23）：QueryClient 在 React 树外，
 *  全局 409 处理通过窗口事件把"请重试"递进树内来亮 toast。
 *  只提示，不打断 —— 表单里填的东西原样保留，用户核对后自己重提交。 */
export function ConflictToastBridge() {
  const toast = useToast();
  useEffect(() => {
    const onConflict = () =>
      toast.info("数据刚被他人更新：页面数据已自动刷新，请核对后重试（你填写的内容未丢失）");
    window.addEventListener(VERSION_CONFLICT_EVENT, onConflict);
    return () => window.removeEventListener(VERSION_CONFLICT_EVENT, onConflict);
  }, [toast]);
  return null;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <FeedbackProvider>
        <ConflictToastBridge />
        <BrowserRouter>
          <Shell />
        </BrowserRouter>
      </FeedbackProvider>
    </QueryClientProvider>
  );
}
