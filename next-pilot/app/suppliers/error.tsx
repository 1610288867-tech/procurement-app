"use client";

export default function Error({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="error-box">
      <strong>合格供应商读取出错。</strong>
      <p className="muted">{String(error.message).slice(0, 200)}</p>
      <button onClick={reset} style={{ marginTop: 10 }}>重试</button>
    </div>
  );
}
