/** 申请详情里的决策快照摘要。
 *
 * 这里只做“当时为什么这么判”的第一屏；完整图、重放和快照原文留在
 * 管理员工作台，避免申请详情路由把 React Flow 打进默认包。
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import {
  Badge,
  Card,
  ErrorNote,
  HintNote,
  Loading,
  Stat,
} from "./ui";
import { formatDateTime } from "../lib/datetime";

export function DecisionSnapshot({
  requestId,
  isAdmin,
}: {
  requestId: string;
  isAdmin: boolean;
}) {
  const decisionQuery = useQuery({
    queryKey: ["decision", requestId],
    queryFn: () => api.decision(requestId),
  });
  const decision = decisionQuery.data;

  return (
    <Card
      title="决策快照"
      id="section-decision"
      description="提交时的策略、条款与输入已固化；后续改策略不会改写这笔申请的判定依据。"
      action={
        decision ? (
          <Badge tone={decision.replay_compatibility === "COMPATIBLE" ? "success" : "warning"}>
            {decision.replay_compatibility === "COMPATIBLE" ? "可兼容重放" : "只能查看历史"}
          </Badge>
        ) : undefined
      }
    >
      {decisionQuery.isPending ? <Loading label="正在读取决策快照…" /> : null}
      {decisionQuery.error ? (
        <>
          <ErrorNote error={decisionQuery.error} />
          <HintNote>缺少快照通常表示这笔申请提交于决策记录功能上线之前。</HintNote>
        </>
      ) : null}

      {decision ? (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="策略版本" value={`第 ${decision.policy_version} 版`} />
            <Stat
              label="引擎版本"
              value={<span className="font-mono text-base">{decision.engine_version}</span>}
            />
            <Stat label="条款快照" value={decision.clause_snapshots.length} hint="提交时命中" />
            <Stat
              label="计划差异"
              value={
                decision.divergence
                  ? (decision.divergence.missing ?? []).length +
                    (decision.divergence.extra ?? []).length
                  : 0
              }
              hint={
                decision.divergence
                  ? "存在缺失或多出的执行角色"
                  : "计划与实际没有角色差异"
              }
              tone={decision.divergence ? "warning" : "success"}
            />
          </div>
          <p className="mt-3 text-xs text-faint">
            决策时间：{formatDateTime(decision.created_at)}
          </p>
          {isAdmin ? (
            <Link
              className="mt-3 inline-block text-sm text-primary hover:underline"
              to={`/admin/decision-workbench?request=${requestId}&tab=decision`}
            >
              打开内控决策工作台
            </Link>
          ) : null}
        </>
      ) : null}
    </Card>
  );
}
