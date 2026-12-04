"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { errorMessageOf, sendWithRenewal } from "@/lib/auth-client";

/** 提交申请（写操作垂直切片）。
 *
 * 幂等键纪律（与 frontend/src/lib/idempotency.ts 同一条）：
 *   - 一次用户动作 = 一把键，键在**发起动作之前**生成，挂在 ref 上；
 *   - 同一动作的重试（网络失败后点重试）**复用同一把键**，服务端才认得出是同一件事；
 *   - 提交成功后才换新键（下一次是新动作）；
 *   - 提交中按钮禁用：双击不会发出第二个请求。
 * 401 → sendWithRenewal 单飞续期后自动重放一次；409/422 如实显示后端消息。 */
export function SubmitAction({ requestId, version }: { requestId: string; version: number }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const keyRef = useRef<string>(crypto.randomUUID());

  async function onSubmit() {
    setBusy(true);
    setError(null);
    try {
      const res = await sendWithRenewal(`/api/v1/requests/${requestId}/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": keyRef.current },
        body: JSON.stringify({ version }),
      });
      if (res.ok) {
        keyRef.current = crypto.randomUUID();
        setDone(true);
        router.refresh(); // 状态变化 → RSC 重渲染后本组件自然消失
      } else {
        setError(`提交失败（${res.status}）：${await errorMessageOf(res)}`);
      }
    } catch {
      // 不把任何可能含 Cookie 的诊断写进页面
      setError("提交失败：网络中断。同一把幂等键，可直接点重试。");
    } finally {
      setBusy(false);
    }
  }

  if (done) return <p className="muted">已提交，进入审批。</p>;
  return (
    <>
      <button onClick={onSubmit} disabled={busy}>
        {busy ? "提交中…" : "提交审批"}
      </button>
      {error && <p className="error-box">{error}</p>}
    </>
  );
}
