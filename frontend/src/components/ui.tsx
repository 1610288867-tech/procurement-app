/** 界面原语（M4 设计系统）。
 *
 * 这里只放"每个页面都要用、而且必须长得一样"的东西：卡片、表单字段、按钮、
 * 表格、状态徽标、错误提示。
 *
 * ============================ 为什么要有这一层 ============================
 * 之前每个页面各写各的 `className`：三个管理页的输入框边框色不完全一致、
 * 错误提示的红有好几种、表格间距靠手感。改一次风格就要改六处，而且总会漏一处。
 *
 * 现在颜色的**取值**在 `index.css` 的 `@theme` 里（换肤只动那一个文件），
 * 用法的**约定**在这里（页面不直接写颜色，只选组件）。
 * 一条纪律：**后端 422 的 message 必须原样显示**。`ErrorNote` 只负责排版，
 * 绝不改写、绝不吞掉 `request_id` —— 那是管理员唯一能自救的线索。
 */

import type {
  ButtonHTMLAttributes,
  InputHTMLAttributes,
  ReactElement,
  ReactNode,
  SelectHTMLAttributes,
} from "react";
import {
  cloneElement,
  forwardRef,
  isValidElement,
  useEffect,
  useId,
  useState,
} from "react";
import { Link } from "react-router-dom";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import { Loader2, Search, X } from "lucide-react";

import { ApiError } from "../api/client";

// ------------------------------------------------------------------ 容器

/** 卡片：界面里最主要的分区容器。
 *
 * `id` 是给"本页导航"用的锚点（`PageToc`）—— 长页面（申请详情）靠它做页内跳转，
 * 这是参考站（文档站 / 博客）里最实用的一个排版手法：内容长到要滚动时，
 * 右侧给一条目录，读者不必来回滚。
 */
export function Card({
  title,
  description,
  action,
  children,
  className = "",
  id,
}: {
  title?: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  id?: string;
}) {
  return (
    <section
      id={id}
      className={
        "scroll-mt-24 rounded-xl border border-line bg-card p-4 shadow-card md:p-6 " +
        className
      }
    >
      {(title || action) && (
        <div className="mb-4 flex items-baseline justify-between gap-4">
          {title && (
            <div>
              <h2 className="text-lg leading-7 font-semibold text-ink">{title}</h2>
              {description && (
                <p className="mt-1 text-xs text-muted">{description}</p>
              )}
            </div>
          )}
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

/** 面包屑的一节：给了 `to` 就能点回上级。 */
export type Crumb = { label: string; to?: string };

/** 页面标题区：面包屑 + 标题 + 说明 + 右侧操作。
 *
 * 面包屑是"我在哪一层"的答案（参考站的做法：`您的位置：首页 > …`）。
 * 它**只反映导航层级**，不掺业务状态 —— 状态有状态徽标，两件事不要混在一行里。
 */
export function PageHeader({
  title,
  description,
  action,
  breadcrumb,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
  breadcrumb?: Crumb[];
}) {
  return (
    <header>
      {breadcrumb && breadcrumb.length > 0 && (
        // 只在窄屏显示：宽屏上面有粘性顶栏，那里已经有一条同样的面包屑
        // （顶栏在窄屏是隐藏的，所以这一条是移动端的兜底）—— 两条同时出现就是噪音。
        <nav
          aria-label="面包屑"
          className="mb-2 flex flex-wrap items-center gap-1 text-xs md:hidden"
        >
          {breadcrumb.map((crumb, index) => (
            <span key={crumb.label + index} className="flex items-center gap-1">
              {index > 0 && <span className="text-faint">/</span>}
              {crumb.to ? (
                <Link to={crumb.to} className="text-muted hover:text-ink">
                  {crumb.label}
                </Link>
              ) : (
                <span className="text-body">{crumb.label}</span>
              )}
            </span>
          ))}
        </nav>
      )}
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl leading-8 font-semibold text-ink">{title}</h1>
          {description && (
            <p className="mt-1 text-sm text-muted">{description}</p>
          )}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
    </header>
  );
}

/** 指标卡：一个大数字 + 一句标签（工作台、看板用）。
 *
 * 为什么单独做成原语：数字要等宽（`tabular-nums`）才能上下对齐 ——
 * 这是"看起来专业"和"看起来像凑的"之间最便宜的一条分界线。
 */
export function Stat({
  label,
  value,
  hint,
  to,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  to?: string;
  tone?: "default" | "success" | "warning" | "danger";
}) {
  const toneClass = {
    default: "text-ink",
    success: "text-success",
    warning: "text-warning",
    danger: "text-danger",
  }[tone];

  const body = (
    <>
      <p className="text-xs text-muted">{label}</p>
      <p className={`mt-1 max-w-full text-[clamp(1.375rem,2vw,1.75rem)] leading-9 font-semibold tracking-tight tabular-nums ${toneClass}`}>
        {value}
      </p>
      {hint && <p className="mt-1 text-xs text-faint">{hint}</p>}
    </>
  );

  const shell =
    "block min-w-0 rounded-xl border border-line bg-card px-4 py-3 shadow-card transition-[border-color,background-color,box-shadow,transform] duration-150 " +
    "hover:-translate-y-px hover:border-line-strong hover:bg-section/40 hover:shadow-pop";
  return to ? (
    <Link to={to} className={`${shell} hover:border-line-strong hover:bg-section/60`}>
      {body}
    </Link>
  ) : (
    <div className={shell}>{body}</div>
  );
}

/** 本页导航（右侧粘性目录）。
 *
 * 长页面（申请详情：内容 / 明细 / 审批进度 / 时间线）最缺的就是"我现在读到哪、
 * 还剩什么"，参考站的文档页与博客都靠右侧目录解决。
 *
 * **条目由调用方按"实际渲染出来的分区"给** —— 目录里出现一个页面上没有的锚点，
 * 比没有目录更糟（点过去什么都不动）。草稿没有审批流，所以草稿就不该有那一条。
 */
export function PageToc({
  items,
  title = "本页导航",
}: {
  items: { id: string; label: string }[];
  title?: string;
}) {
  const [active, setActive] = useState(items[0]?.id ?? "");
  // 依赖用"id 列表"而不是数组本身：调用方多半是内联构造的数组，
  // 每次渲染都是新引用，直接依赖它会让观察器每帧重挂一次。
  const key = items.map((item) => item.id).join(",");

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
        if (visible?.target.id) setActive(visible.target.id);
      },
      // 顶部留出粘性顶栏的高度，底部收窄：这样"当前分区"是视觉上正在读的那一段
      { rootMargin: "-88px 0px -60% 0px", threshold: 0 },
    );
    for (const id of key.split(",")) {
      const element = id ? document.getElementById(id) : null;
      if (element) observer.observe(element);
    }
    return () => observer.disconnect();
  }, [key]);

  if (items.length === 0) return null;

  return (
    <nav
      aria-label={title}
      data-testid="page-toc"
      className="sticky top-24 hidden rounded-lg border border-line bg-card p-3 shadow-card lg:block"
    >
      <p className="mb-2 px-2 text-xs text-faint">{title}</p>
      <ul className="space-y-0.5">
        {items.map((item) => (
          <li key={item.id}>
            <a
              href={`#${item.id}`}
              className={
                "block rounded-sm px-2 py-1 text-sm transition-colors " +
                (active === item.id
                  ? "bg-section font-medium text-ink"
                  : "text-muted hover:bg-hover hover:text-ink")
              }
            >
              {item.label}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** 通用小徽标（加急、类型标签等）。语义色仍是既有那四组。 */
export function Badge({
  children,
  tone = "neutral",
}: {
  children: ReactNode;
  tone?: "neutral" | "success" | "warning" | "danger";
}) {
  const toneClass = {
    neutral: "bg-section text-muted",
    success: "bg-success-bg text-success",
    warning: "bg-warning-bg text-warning",
    danger: "bg-danger-bg text-danger",
  }[tone];
  return (
    <span className={`inline-flex h-6 items-center whitespace-nowrap rounded-full px-2.5 text-xs ${toneClass}`}>
      {children}
    </span>
  );
}

// ------------------------------------------------------------------ 表单

/** 字段容器：标签在上，控件在下，宽度可调。
 *
 * 无障碍上的两个细节（改之前是缺的）：
 * 1. 单个原生控件走**显式** `label htmlFor`。之前是"label 包住一切"，
 *    连提示文字也在 label 里 —— 读屏器把可访问名读成「标题 必填，最多 200 字」，
 *    标签和帮助文本糊成一句。
 * 2. `error` 通过 `aria-describedby` 挂到控件上，并带 `role="alert"`。
 *    之前表单错误只出现在卡片底部一条，屏幕上的红字和具体那个输入框没有关联，
 *    读屏用户（以及视线在别处的用户）无法知道是哪一栏错了。
 */
export function Field({
  label,
  hint,
  error,
  children,
  className = "",
}: {
  label: string;
  hint?: string;
  error?: string;
  children: ReactNode;
  className?: string;
}) {
  const autoId = useId();
  const hintId = hint ? `${autoId}-hint` : undefined;
  const errorId = error ? `${autoId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;

  const control =
    isValidElement(children) &&
    typeof children.type === "string" &&
    ["input", "select", "textarea"].includes(children.type)
      ? (children as ReactElement<Record<string, unknown>>)
      : null;

  // 不是单个原生控件时（外面包了一层 div、或者一组单选），退回隐式包裹：
  // 至少"点标签聚焦控件"还能用，而显式 htmlFor 指到 div 上会让它失效。
  if (!control) {
    return (
      <div className={`flex flex-col gap-1 text-sm ${className}`}>
        <label className="flex flex-col gap-1">
          <span className="text-muted">{label}</span>
          {children}
        </label>
        {hint && <span className="text-xs text-faint">{hint}</span>}
        {error && (
          <span role="alert" className="text-xs text-danger">
            {error}
          </span>
        )}
      </div>
    );
  }

  const controlId =
    (control.props.id as string | undefined) ?? `${autoId}-control`;
  const cloned = cloneElement(control, {
    id: controlId,
    "aria-describedby":
      (control.props["aria-describedby"] as string | undefined) ?? describedBy,
    "aria-invalid": error ? true : control.props["aria-invalid"],
  } as Record<string, unknown>);

  return (
    <div className={`flex flex-col gap-1 text-sm ${className}`}>
      <label htmlFor={controlId} className="text-muted">
        {label}
      </label>
      {cloned}
      {hint && (
        <span id={hintId} className="text-xs text-faint">
          {hint}
        </span>
      )}
      {error && (
        <span id={errorId} role="alert" className="text-xs text-danger">
          {error}
        </span>
      )}
    </div>
  );
}

export const inputClass =
  "rounded-lg border border-line-strong bg-white px-3 py-2 text-sm text-ink " +
  "transition-colors duration-150 placeholder:text-faint hover:border-faint " +
  "focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary " +
  "disabled:bg-section disabled:text-faint";

export function Input(props: InputHTMLAttributes<HTMLInputElement>) {
  const { className = "", ...rest } = props;
  return <input {...rest} className={`${inputClass} h-10 ${className}`} />;
}

export function Select(props: SelectHTMLAttributes<HTMLSelectElement>) {
  const { className = "", ...rest } = props;
  return <select {...rest} className={`${inputClass} h-10 ${className}`} />;
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "danger" | "ghost";
  /** `block` 占满整行（登录按钮、表单主操作）；`sm` 是表格行内的小按钮。 */
  size?: "sm" | "md";
  block?: boolean;
  /** 提交中：禁用并显示小旋转指示，按钮宽度不变。 */
  loading?: boolean;
};

/** `forwardRef`：确认对话框要把焦点放到「取消」上，侧边栏之类也可能需要引用按钮。
 *  组件本身仍是普通函数，只是把 ref 透传给原生 `<button>`。 */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = "primary",
    size = "md",
    block = false,
    loading = false,
    className = "",
    type = "button",
    children,
    disabled,
    ...rest
  },
  ref,
) {
  const styles = {
    primary: "bg-primary text-primary-fg hover:bg-primary-hover",
    danger: "bg-danger text-white hover:opacity-90",
    ghost: "border border-line-strong bg-white text-body hover:bg-hover",
  }[variant];
  const sizes = {
    sm: "h-8 px-3 text-xs",
    md: "h-10 px-4 text-sm",
  }[size];
  return (
    <button
      ref={ref}
      type={type}
      {...rest}
      disabled={disabled || loading}
      className={
        "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50 " +
        `${sizes} ${styles} ${block ? "w-full" : ""} ${className}`
      }
    >
      {loading && <Loader2 aria-hidden="true" className="h-3.5 w-3.5 animate-spin" />}
      {children}
    </button>
  );
});

// ------------------------------------------------------------------ 反馈

/** 把后端错误原样展示；带 request_id 时一并给出，方便对日志。
 *
 * `role="alert"`：异步请求失败时，读屏器要主动播报 —— 否则错误只"画在屏幕上"，
 * 键盘/读屏用户完全不知道刚才那一下没成功。
 */
export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  const message = (error as Error).message;
  const requestId = error instanceof ApiError ? error.requestId : undefined;
  return (
    <p
      role="alert"
      className="mt-3 whitespace-pre-wrap rounded-lg border border-danger/30 bg-danger-bg px-3 py-2 text-sm text-danger"
    >
      {message}
      {requestId && (
        <span className="ml-1 text-faint">（request_id: {requestId}）</span>
      )}
    </p>
  );
}

/** 次要提示（不是错误，只是说明）。 */
export function HintNote({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-lg border border-warning/30 bg-warning-bg px-3 py-2 text-sm text-warning">
      {children}
    </p>
  );
}

export function Loading({ label = "加载中…" }: { label?: string }) {
  return (
    <p role="status" aria-live="polite" className="text-sm text-muted">
      {label}
    </p>
  );
}

/** 骨架条：只表达“这里有内容正在到达”，不表达业务数据。 */
export function Skeleton({ className = "" }: { className?: string }) {
  return <div aria-hidden="true" className={`skeleton rounded-md ${className}`} />;
}

/** 卡片型骨架：高度与常见首屏卡接近，减少数据到达后的跳动。 */
export function SkeletonCard({ rows = 3 }: { rows?: number }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-xl border border-line bg-card p-4 shadow-card md:p-6"
    >
      <Skeleton className="h-5 w-28" />
      <div className="mt-4 space-y-3">
        {Array.from({ length: rows }, (_, index) => (
          <Skeleton key={index} className="h-4 w-full last:w-2/3" />
        ))}
      </div>
    </div>
  );
}

/** 表格骨架：不猜测行数之外的表头结构，只保持列表高度。 */
export function SkeletonTable({ rows = 5 }: { rows?: number }) {
  return (
    <div role="status" aria-live="polite" className="space-y-2">
      <Skeleton className="h-8 w-full" />
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} className="h-10 w-full" />
      ))}
    </div>
  );
}

/** 空状态：居中的一句话，可选一个"接下来该做什么"的入口。
 *
 * 空列表最忌讳只写"暂无数据" —— 用户真正的疑问是"那我该干什么"。
 */
export function EmptyState({
  children,
  action,
}: {
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-line px-4 py-8 text-center md:px-6">
      <p className="text-sm text-muted">{children}</p>
      {action}
    </div>
  );
}

/** 状态徽标。绿色=在用，灰色=停用；不引入第三、第四种颜色。 */
export function StatusBadge({ active }: { active: boolean }) {
  return (
    <span
      className={
        "inline-flex h-6 items-center gap-1.5 rounded-full px-2.5 text-xs " +
        (active
          ? "bg-success-bg text-success"
          : "bg-section text-muted")
      }
    >
      <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-current" />
      {active ? "启用" : "停用"}
    </span>
  );
}

/** 采购申请状态的中文名与配色（M5 建，M6 补两个，M10 补三个履约状态）。
 *
 * 六种状态用六种观感，但只从既有语义色里取：草稿中性、审批中偏提示、
 * 撤回/丢弃是终态但不代表出错（所以用中性灰而不是红色）。
 * **红色只留给"被驳回"**（M6）—— 那才是需要人立刻处理的；
 * `SOURCING`（审批通过、进入询价）用成功色，它是这条申请第一次"往前走"。
 *
 * M10 的三个履约状态都沿用成功色：它们都是"事情在往前走"，
 * 与 `SOURCING` 同一类观感 —— 配色不为了区分而区分，**要区分的是"要不要人处理"**。
 * （不加这三行的话，徽章会原样显示 `AWARDED` 这样的英文码：`?? status` 是兜底，
 *   它保证不崩，但不保证好看。）
 */
const REQUEST_STATUS_STYLE: Record<string, { label: string; className: string }> = {
  DRAFT: { label: "草稿", className: "bg-section text-muted" },
  IN_APPROVAL: { label: "审批中", className: "bg-warning-bg text-warning" },
  SOURCING: { label: "询价中", className: "bg-success-bg text-success" },
  AWARDED: { label: "已定标", className: "bg-success-bg text-success" },
  ORDERED: { label: "已下单", className: "bg-success-bg text-success" },
  RECEIVED: { label: "已收货", className: "bg-success-bg text-success" },
  INVOICED: { label: "已收票", className: "bg-success-bg text-success" },
  PAID: { label: "已付款", className: "bg-success-bg text-success" },
  CLOSED: { label: "已归档", className: "bg-section text-muted" },
  REJECTED: { label: "已驳回", className: "bg-danger-bg text-danger" },
  WITHDRAWN: { label: "已撤回", className: "bg-section text-faint" },
  DISCARDED: { label: "已丢弃", className: "bg-section text-faint" },
  TERMINATED: { label: "已终止", className: "bg-section text-faint" },
};

export function RequestStatusBadge({ status }: { status: string }) {
  const style = REQUEST_STATUS_STYLE[status];
  return (
    <span
      className={
        "inline-flex h-6 items-center gap-1.5 rounded-full px-2.5 text-xs " +
        (style?.className ?? "bg-section text-muted")
      }
    >
      <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-current" />
      {style?.label ?? status}
    </span>
  );
}

// ------------------------------------------------------------------ 表格

/** 表格：默认给"能横向扫、能贴顶"的密度设置。
 *
 * 三个可选参数都是为**密集数据**服务的（B2B 工具与消费级产品最大的区别就在这里）：
 * `caption` 给读屏器一句"这张表是什么"（视觉上隐藏），`sticky` 让表头在滚动时贴顶，
 * `dense` 把行高压到 8px —— 一屏能多看三到四行。
 */
export function Table({
  head,
  children,
  caption,
  sticky = false,
  dense = false,
}: {
  head: ReactNode[];
  children: ReactNode;
  caption?: string;
  sticky?: boolean;
  dense?: boolean;
}) {
  return (
    // ⚠️ 横向滚动容器会让 `position: sticky` 失效（overflow-x: auto 会把它变成
    // 滚动祖先，表头于是"贴"在这个 div 上而不是视口上）。所以只在窄屏开滚动，
    // 宽屏让表头真的贴顶 —— 两者要的是不同东西，不能都讨好。
    <div className={sticky ? "max-lg:overflow-x-auto" : "overflow-x-auto"}>
      <table className="w-full min-w-[720px] border-collapse text-left text-sm">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead
          className={
            "border-b border-line text-xs text-muted " +
            (sticky ? "sticky top-0 z-10 bg-section/95 backdrop-blur-sm" : "")
          }
        >
          <tr>
            {head.map((cell, index) => (
              <th
                key={index}
                scope="col"
                className={
                  "whitespace-nowrap px-3 font-medium first:pl-4 last:pr-4 " +
                  (dense ? "py-1.5" : "py-2")
                }
              >
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

/** 表格行：统一的底部分隔线 + 悬停高亮。
 *
 * 悬停高亮不是装饰：待办与申请列表一行有六七列、还要横向扫金额，
 * 没有行高亮时很容易看串行。
 */
export function Row({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <tr
      className={
        "border-b border-line/60 transition-colors last:border-0 hover:bg-section/50 " +
        className
      }
    >
      {children}
    </tr>
  );
}

/** 单元格：`align="right"` 用于金额/计数 —— 右对齐 + `tabular-nums` 才能一眼扫出量级差异。 */
export function Cell({
  children,
  className = "",
  align = "left",
}: {
  children: ReactNode;
  className?: string;
  align?: "left" | "right";
}) {
  const alignment =
    align === "right" ? "text-right tabular-nums" : "text-left";
  return (
    <td className={`px-3 py-3 first:pl-4 last:pr-4 ${alignment} text-body ${className}`}>{children}</td>
  );
}

// ------------------------------------------------------------------ 审批（M6）

/** 审批任务状态 → 中文与配色。
 *
 * 词表里**没有"还没轮到"**：那件事由审批流的 `current_step_order` 表达，
 * 界面上显示成时间轴的"未开始 ○"是算出来的（见 `ApprovalTimeline`）。
 */
const TASK_STATUS_STYLE: Record<string, { label: string; className: string }> = {
  PENDING: { label: "待处理", className: "bg-warning-bg text-warning" },
  APPROVED: { label: "已通过", className: "bg-success-bg text-success" },
  REJECTED: { label: "已驳回", className: "bg-danger-bg text-danger" },
  CANCELLED: { label: "已取消", className: "bg-section text-faint" },
};

export function TaskStatusBadge({ status }: { status: string }) {
  const style = TASK_STATUS_STYLE[status];
  return (
    <span
      className={
        "inline-flex h-6 items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 text-xs " +
        (style?.className ?? "bg-section text-muted")
      }
    >
      <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-current" />
      {style?.label ?? status}
    </span>
  );
}

// ------------------------------------------------------------------ 列表工具栏

/** 列表工具栏：搜索 + 筛选插槽 + 右侧动作 + 结果数一行。
 *
 * 搜索是**受控**的：本地过滤（供应商/品类/预算/知识库这类小表）由调用方直接过滤内存数组；
 * 服务端筛选（Agent/审计）由调用方把值并进查询串。工具栏不关心是哪一种。
 */
export function ListToolbar({
  searchValue,
  onSearchChange,
  searchPlaceholder = "搜索…",
  filters,
  actions,
  resultInfo,
}: {
  searchValue?: string;
  onSearchChange?: (value: string) => void;
  searchPlaceholder?: string;
  filters?: ReactNode;
  actions?: ReactNode;
  resultInfo?: ReactNode;
}) {
  return (
    <div className="mb-4 space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        {onSearchChange && (
          <div className="relative">
            <Search
              aria-hidden="true"
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted"
            />
            <input
              type="search"
              value={searchValue ?? ""}
              onChange={(event) => onSearchChange(event.target.value)}
              placeholder={searchPlaceholder}
              aria-label="搜索"
              className={inputClass + " h-10 w-64 pl-9"}
            />
          </div>
        )}
        {filters}
        {actions != null && <div className="ml-auto flex items-center gap-2">{actions}</div>}
      </div>
      {resultInfo != null && <p className="text-xs text-muted">{resultInfo}</p>}
    </div>
  );
}

// ------------------------------------------------------------------ 弹窗原语

/** 弹窗原语（Radix Dialog 封装）：焦点锁定、Esc 关闭、关闭后焦点返回由 Radix 处理。
 *
 * 窄屏接近全屏（宽 = 视口 − 24px，高 ≤ 92dvh）：表单内容自己滚动，
 * 底部操作栏固定 —— 输入到一半按钮还在，不随内容被推走。
 * `width="lg"` 给「品类审批规则」这类宽表单；规则列表在内容区独立滚动。
 */
export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  width = "md",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  width?: "md" | "lg";
}) {
  const descriptionId = useId();
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fade-enter fixed inset-0 z-50 bg-ink/40" />
        <DialogPrimitive.Content
          aria-describedby={description ? descriptionId : undefined}
          className={
            "dialog-enter fixed left-1/2 top-1/2 z-50 flex max-h-[92dvh] w-[calc(100vw-1.5rem)] -translate-x-1/2 -translate-y-1/2 flex-col rounded-xl border border-line bg-card shadow-pop sm:w-full " +
            (width === "lg" ? "sm:max-w-3xl" : "sm:max-w-lg")
          }
        >
          <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-6 py-4">
            <div className="min-w-0">
              <DialogPrimitive.Title className="text-base font-semibold text-ink">
                {title}
              </DialogPrimitive.Title>
              {description && (
                <div id={descriptionId} className="mt-1 text-xs text-muted">
                  {description}
                </div>
              )}
            </div>
            <DialogPrimitive.Close
              className="shrink-0 rounded-md p-1 text-muted transition-colors duration-150 hover:bg-section hover:text-ink"
              aria-label="关闭弹窗"
            >
              <X aria-hidden="true" className="h-4 w-4" />
            </DialogPrimitive.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">{children}</div>
          {footer != null && (
            <div className="flex shrink-0 items-center justify-end gap-3 border-t border-line px-6 py-4">
              {footer}
            </div>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

/** 带原因的确认弹窗：停用供应商、停用制度这类"要留痕的危险动作"。
 *
 * 原因必填；提交中不允许 Esc/点遮罩关掉（半截提交比不提交更糟）；
 * 后端 422/409 显示在弹窗里，不自动关闭 —— 那是用户唯一能自救的线索。
 */
export function ReasonConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  reasonLabel = "原因（必填）",
  reasonPlaceholder = "填写原因（会记入审计）",
  confirmLabel = "确认",
  pending = false,
  error,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: ReactNode;
  reasonLabel?: string;
  reasonPlaceholder?: string;
  confirmLabel?: string;
  pending?: boolean;
  error?: string | null;
  /** reason 已 trim 且非空才会调用。 */
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  useEffect(() => {
    if (!open) setReason("");
  }, [open]);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && pending) return;
        onOpenChange(next);
      }}
      title={title}
      description={description}
      footer={
        <>
          <DialogPrimitive.Close asChild>
            <Button variant="ghost" disabled={pending}>
              取消
            </Button>
          </DialogPrimitive.Close>
          <Button
            variant="danger"
            loading={pending}
            disabled={reason.trim() === "" || pending}
            onClick={() => onConfirm(reason.trim())}
          >
            {pending ? "提交中…" : confirmLabel}
          </Button>
        </>
      }
    >
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="text-muted">{reasonLabel}</span>
        <textarea
          autoFocus
          rows={3}
          maxLength={200}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          placeholder={reasonPlaceholder}
          className={inputClass + " resize-none"}
        />
      </label>
      {error && (
        <p
          role="alert"
          className="mt-3 whitespace-pre-wrap rounded-lg border border-danger/30 bg-danger-bg px-3 py-2 text-sm text-danger"
        >
          {error}
        </p>
      )}
    </Dialog>
  );
}
