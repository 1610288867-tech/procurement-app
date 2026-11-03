/** 404：地址不存在时给一条回去的路，而不是一块空白。
 *
 * 之前路由表里没有 `path="*"`，输错地址（或点了过期链接）会渲染成"只有外壳、
 * 正文全空"的样子 —— 看起来像页面加载失败，实际是"这里什么都没有"。
 */

import { Link } from "react-router-dom";

import { Card, PageHeader } from "../components/ui";

export default function NotFound() {
  return (
    <>
      <PageHeader
        title="页面不存在"
        description="这个地址没有对应的页面。可能是链接过期，或者路径打错了。"
      />
      <Card>
        <p className="font-mono text-xs text-muted">{window.location.pathname}</p>
        <div className="mt-4 flex flex-wrap items-center gap-4 text-sm">
          <Link to="/" className="text-primary hover:underline">
            回到工作台
          </Link>
          <Link to="/requests" className="text-body hover:underline">
            我的申请
          </Link>
          <Link to="/approvals/tasks" className="text-body hover:underline">
            我的待办
          </Link>
        </div>
      </Card>
    </>
  );
}
