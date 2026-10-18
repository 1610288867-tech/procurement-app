/**
 * 角色可见性判据 —— **一处定义，三处引用**（M14.2）。
 *
 * 为什么值得单独一个文件：同一条判断原本分散在三个地方，
 * 而且每一处都带着"必须同源"的注释：
 *
 *     路由守卫  router.tsx      RequireAuth roles={[...]}
 *     侧边菜单  App.tsx         canFulfill / canSeeBudgets
 *     首页卡片  pages/Home.tsx  同样两份判断
 *
 * 注释只能提醒人，阻止不了漂移。真实后果是**四分之一秒的错配**：
 * 菜单上有、点进去被守卫拦下（或反过来，页面进得去但入口不见了）。
 * 这种错配在浏览器自检里不一定撞得到，因为它只在你改了一处时出现。
 *
 * ⚠️ 这里的列表必须与后端 `require_roles(...)` 一致 —— 前端隐藏入口不是权限，
 * 真正的拦截在后端。所以这几组角色名变了，两侧一起改。
 */

/** 履约工作台的三个角色：采购（询价定标/下单）、收货、财务（收票/付款）。 */
export const FULFILLMENT_ROLES = ["PROCUREMENT", "RECEIVER", "FINANCE"] as const;

/** 预算看板是**只读**的"看钱"入口：财务与管理员。改钱只走 /admin/budgets。 */
export const BUDGET_ROLES = ["FINANCE", "ADMIN"] as const;

function hasAny(roles: readonly string[], allowed: readonly string[]): boolean {
  return roles.some((role) => allowed.includes(role));
}

/** 能不能进履约工作台（菜单入口 + 路由守卫共用这一条）。 */
export function canFulfill(roles: readonly string[] | undefined): boolean {
  return hasAny(roles ?? [], FULFILLMENT_ROLES);
}

/** 能不能看预算看板。 */
export function canSeeBudgets(roles: readonly string[] | undefined): boolean {
  return hasAny(roles ?? [], BUDGET_ROLES);
}
