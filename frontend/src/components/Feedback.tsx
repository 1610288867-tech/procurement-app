/** 操作反馈：轻提示（Toast）与确认对话框（Confirm）。
 *
 * ============================ 为什么需要这一层 ============================
 * 改之前全站 31 处写操作里，**只有 1 处**告诉用户"成功了"（知识库上传）。
 * 其余的情况是：点「提交」→ 列表悄悄刷新 → 用户不确定刚才那下到底成没成，
 * 于是再点一次。对审批系统来说，这不是观感问题，是重复提交问题。
 *
 * 两条取舍：
 *
 * 1. **成功用 Toast，失败留在原地（ErrorNote）**。
 *    失败要能读到原因、要能就地改，弹一个几秒就消失的浮动条是反的。
 *    （Carbon 的 Notification 指南也是这个分工：toast 只放"完成/已保存"这类一句话。）
 *
 * 2. **确认用页面内的对话框，不用 `window.confirm`**。
 *    原生确认框没法说明"这一步到底改的是什么"（例如「丢弃」只是改状态、
 *    之后还能在筛选里找回），也不能给危险动作一个红色的确认键。
 *    确认键的文案要写动作本身（「丢弃这张申请」），不要写「确定」——
 *    「确定」确认的是"我刚才点了按钮"，不是"我知道会发生什么"。
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { Button } from "./ui";

// ------------------------------------------------------------------ Toast

type ToastTone = "success" | "error" | "info";
type ToastItem = { id: number; tone: ToastTone; message: string };

type ToastApi = {
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
};

const ToastContext = createContext<ToastApi | null>(null);

const TOAST_STYLE: Record<ToastTone, string> = {
  success: "border-success/30 bg-success-bg text-success",
  error: "border-danger/30 bg-danger-bg text-danger",
  info: "border-line bg-card text-body",
};

const TOAST_PREFIX: Record<ToastTone, string> = {
  success: "已完成",
  error: "没有完成",
  info: "提示",
};

/** 全局轻提示。必须在 `<ToastProvider>` 之内使用。 */
export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error("useToast 必须在 <FeedbackProvider> 之内使用");
  return api;
}

// ------------------------------------------------------------------ Confirm

type ConfirmOptions = {
  title: string;
  description?: ReactNode;
  /** 确认键文案：写动作本身（「丢弃这张申请」），不要写「确定」。 */
  confirmLabel?: string;
  cancelLabel?: string;
  /** 不可逆或代价高的动作给红色确认键。 */
  danger?: boolean;
};

type ConfirmApi = (options: ConfirmOptions) => Promise<boolean>;

const ConfirmContext = createContext<ConfirmApi | null>(null);

/** 页面内确认框。`await confirm({...})` 返回 true 才继续。 */
export function useConfirm(): ConfirmApi {
  const api = useContext(ConfirmContext);
  if (!api) throw new Error("useConfirm 必须在 <FeedbackProvider> 之内使用");
  return api;
}

// ------------------------------------------------------------------ Provider

let seed = 0;

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  const push = useCallback(
    (tone: ToastTone, message: string) => {
      const id = ++seed;
      setToasts((current) => [...current.slice(-2), { id, tone, message }]);
      // 常驻 5 秒：够读完一行中文，又不至于糊在屏幕上挡操作。
      // 有错就多停一会儿 —— 错误信息通常比"已保存"长。
      timers.current.set(
        id,
        setTimeout(() => dismiss(id), tone === "error" ? 8000 : 5000),
      );
    },
    [dismiss],
  );

  useEffect(() => {
    const pending = timers.current;
    return () => {
      for (const timer of pending.values()) clearTimeout(timer);
      pending.clear();
    };
  }, []);

  const toast = useMemo<ToastApi>(
    () => ({
      success: (message) => push("success", message),
      error: (message) => push("error", message),
      info: (message) => push("info", message),
    }),
    [push],
  );

  const [pending, setPending] = useState<{
    options: ConfirmOptions;
    resolve: (value: boolean) => void;
  } | null>(null);

  const confirm = useCallback<ConfirmApi>((options) => {
    return new Promise<boolean>((resolve) => {
      setPending({ options, resolve });
    });
  }, []);

  const settle = useCallback(
    (value: boolean) => {
      setPending((current) => {
        current?.resolve(value);
        return null;
      });
    },
    [],
  );

  return (
    <ToastContext.Provider value={toast}>
      <ConfirmContext.Provider value={confirm}>
        {children}
        {pending && (
          <ConfirmDialog
            options={pending.options}
            onCancel={() => settle(false)}
            onConfirm={() => settle(true)}
          />
        )}
        {/* 读屏器靠这个区域播报；视觉上是右下角一列，最多三条（更多也读不完）。 */}
        <div
          aria-live="polite"
          aria-atomic="false"
          className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-full max-w-sm flex-col gap-2 px-4 sm:px-0"
        >
          {toasts.map((toastItem) => (
            <div
              key={toastItem.id}
              className={
                "pointer-events-auto flex items-start gap-3 rounded-md border px-3 py-2 text-sm shadow-pop " +
                TOAST_STYLE[toastItem.tone] + " fade-enter"
              }
            >
              <span className="mt-0.5 shrink-0 text-xs font-medium opacity-80">
                {TOAST_PREFIX[toastItem.tone]}
              </span>
              <span className="min-w-0 flex-1">{toastItem.message}</span>
              <button
                type="button"
                onClick={() => dismiss(toastItem.id)}
                className="-mr-1 shrink-0 rounded-sm px-1 text-xs opacity-60 transition-opacity hover:opacity-100"
                aria-label="关闭这条提示"
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      </ConfirmContext.Provider>
    </ToastContext.Provider>
  );
}

function ConfirmDialog({
  options,
  onCancel,
  onConfirm,
}: {
  options: ConfirmOptions;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const titleId = useId();
  const descriptionId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef<Element | null>(null);

  // 打开时记住"从哪来的"，关闭时把焦点还回去 —— 否则键盘用户会被扔回页面顶部。
  useEffect(() => {
    restoreFocus.current = document.activeElement;
    cancelRef.current?.focus();
    return () => {
      if (restoreFocus.current instanceof HTMLElement) restoreFocus.current.focus();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onCancel]);

  return (
    <div
      className="fade-enter fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={options.description ? descriptionId : undefined}
        className="w-full max-w-md rounded-xl border border-line bg-card p-6 shadow-pop dialog-enter"
      >
        <h2 id={titleId} className="text-lg font-semibold text-ink">
          {options.title}
        </h2>
        {options.description && (
          <div id={descriptionId} className="mt-2 space-y-2 text-sm text-body">
            {options.description}
          </div>
        )}
        <div className="mt-6 flex justify-end gap-3">
          <Button ref={cancelRef} variant="ghost" onClick={onCancel}>
            {options.cancelLabel ?? "取消"}
          </Button>
          <Button variant={options.danger ? "danger" : "primary"} onClick={onConfirm}>
            {options.confirmLabel ?? "确认"}
          </Button>
        </div>
      </div>
    </div>
  );
}
