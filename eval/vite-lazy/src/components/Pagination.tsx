/** 列表分页脚：条数 + 区间 + 上一页/下一页。
 *
 * ============================ 为什么需要它 ============================
 * 后端每个列表接口都支持 `limit/offset`，但前端只传 `limit`、从不传 `offset`，
 * 页面却照实渲染 `total` —— 「共 137 条」下面只列着 20 行，且没有入口能看到剩下的。
 * 这是"数字说真话、界面说假话"，比直接截断更糟。
 *
 * 三条主张：
 *
 * 1. **「共 N 条」与「第 a–b 条」一起给**。只给总数，用户不知道自己在第几屏；
 *    只给区间，又不知道总量还有多少。
 * 2. **上一页/下一页，不做页码条**。这个系统的列表按状态筛选后一页就 20 行，
 *    翻到第 3 页已经是极端情况；页码条要多维护一套省略号逻辑，收益接近零。
 * 3. **只有一页时不渲染**。永远显示一个禁用的「上一页」是纯粹的视觉噪音。
 */

import { Button } from "./ui";

export function Pagination({
  page,
  pageSize,
  total,
  onChange,
  unit = "条",
}: {
  /** 1 起。 */
  page: number;
  pageSize: number;
  total: number;
  onChange: (page: number) => void;
  unit?: string;
}) {
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, total);

  // 只有一页时不渲染翻页按钮，但「共 N 条」要留着 ——
  // 那是这一页唯一能看出"后面还有没有"的地方，删掉它就成了静默截断。
  if (pageCount <= 1) {
    return (
      <p className="mt-4 border-t border-line pt-4 text-sm text-muted">
        共 {total} {unit}
      </p>
    );
  }

  return (
    <nav
      aria-label="列表分页"
      className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4 text-sm"
    >
      <p className="text-muted">
        共 {total} {unit}
        {total > 0 && (
          <span className="ml-1 text-faint">
            · 第 {from}–{to} {unit}
          </span>
        )}
      </p>
      <div className="flex items-center gap-2">
        <Button
          variant="ghost"
          size="sm"
          disabled={page <= 1}
          onClick={() => onChange(page - 1)}
        >
          上一页
        </Button>
        <span className="min-w-16 text-center text-xs text-muted">
          第 {page} / {pageCount} 页
        </span>
        <Button
          variant="ghost"
          size="sm"
          disabled={page >= pageCount}
          onClick={() => onChange(page + 1)}
        >
          下一页
        </Button>
      </div>
    </nav>
  );
}
