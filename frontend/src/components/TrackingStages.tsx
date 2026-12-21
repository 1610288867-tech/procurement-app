/** 全链路阶段条（2026-12-02 阶段二.4）。
 *
 * 五档状态 → 颜色：已完成绿、进行中主色、等待他人琥珀、异常阻塞红、未开始灰。
 * 数据来自 `GET /requests/{id}/tracking`（后端统一派生，本组件只渲染）。
 */
import type { TrackingStage } from "../api/client";

const STATE_STYLE: Record<string, string> = {
  已完成: "bg-success-bg text-success",
  进行中: "bg-section text-primary",
  // `bg-warn-bg text-warn` 这两个类不存在（正确的是 bg-warning-bg / text-warning），
  // 之前渲染出来是无样式的白底，五档颜色实际上缺了一档
  等待他人: "bg-warning-bg text-warning",
  异常阻塞: "bg-danger-bg text-danger",
  未开始: "bg-section text-muted",
};

export function TrackingStages({ stages }: { stages: TrackingStage[] }) {
  return (
    <ol className="space-y-2">
      {stages.map((stage) => (
        <li key={stage.key} className="flex items-center gap-3 text-sm">
          <span className={`inline-flex h-6 min-w-14 justify-center rounded-full px-2 ${STATE_STYLE[stage.state] ?? "bg-section text-muted"}`}>
            {stage.state}
          </span>
          <span className="w-24 shrink-0 font-medium text-ink">{stage.title}</span>
          <span className="text-muted">{stage.detail}</span>
        </li>
      ))}
    </ol>
  );
}

