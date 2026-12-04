"use client";

// error.tsx：路由段渲染抛错时的兜底（客户端组件），提供"重试"恢复。
export default function Error({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="error-box">
      <strong>页面出错了。</strong>
      <p className="muted">{String(error.message).slice(0, 200)}</p>
      <button onClick={reset} style={{ marginTop: 10 }}>重试</button>
    </div>
  );
}
