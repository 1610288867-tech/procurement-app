/** 制度落地（M15，仅 ADMIN）：**哪条制度没落到审批策略上**。
 *
 * ============================ 这一页要回答的问题 ============================
 * A′ 之前，"制度写了但策略里没有"只能靠人拿两份东西对着看：
 * 条款表（`clauses`）在库里，策略是每个品类的一段 JSON —— 两边都没有一个"比对"的地方。
 * 结果就是**制度写了三级、策略走了两级**，而申请照常通过，谁也不知道。
 *
 * 这一页把每条已确认条款对**全部现行策略**的结论摆出来，分三类：
 *
 *   缺口（GAP）            —— 有的品类的策略缺了这条规定要求的审批级 → 要改策略；
 *   不可机械核查            —— 条款没有可判定的角色要求（或条件引用了金额以外的字段），
 *                             **必须带原因**，且**不算通过**；
 *   已实现（IMPLEMENTED）  —— 在探过的每个金额档上，全部品类的策略都满足。
 *
 * ============================ 两条容易读错的边界 ============================
 * 1. `UNVERIFIABLE` 不是"通过"。它是"查不了"，与"查出来没问题"是两件事 ——
 *    页面上用 warning 色而不是 success 色，就是为了不让它被当成绿灯。
 * 2. "已实现"的强度由 `probed_fen` 决定：界面把探测过的金额一并显示出来。
 *    只写"已实现"而不说探过哪些金额，等于让人相信一个没有边界的结论。
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { request } from "../../api/client";
import type { CoverageOut } from "../../api/generated/types.gen";
import { formatFen } from "../../lib/money";
import {
  Badge,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  HintNote,
  Loading,
  PageHeader,
  Row,
  Stat,
  Table,
} from "../../components/ui";

// ================================================================ 类型（契约供给，2026-12-03 批次 4）

type Coverage = CoverageOut;

/** 三档 → 中文与配色。键是开放集合：后端将来加档位时前端只显示原文、不会崩。 */
const STATUS_STYLE: Record<
  string,
  { label: string; tone: "neutral" | "success" | "warning" | "danger" }
> = {
  GAP: { label: "缺口", tone: "danger" },
  UNVERIFIABLE: { label: "不可机械核查", tone: "warning" },
  IMPLEMENTED: { label: "已实现", tone: "success" },
};

/** 核查强度也必须显式：EXACT 是穷尽结论，PROBE 是弱结论，NONE 是没查。 */
const MODE_LABEL: Record<string, string> = {
  EXACT: "精确阈值",
  PROBE: "弱探测",
  NONE: "未核查",
};

/** 分 → 元；`probed_fen` 是给人看的证据，不该逼他自己除以 100。
 *  换算只走 `lib/money.ts`（项目里唯一允许做单位换算的地方）。 */
function yuan(fen: number): string {
  // formatFen 会带「¥」和千分位；这里只要数字部分，去掉符号即可
  return formatFen(fen).replace("¥", "");
}

// ================================================================ 数据

function useCoverage() {
  return useQuery({
    queryKey: ["admin", "policy-coverage"],
    queryFn: () => request<Coverage>("/api/v1/admin/policy/coverage"),
  });
}

// ================================================================ 页面

export default function AdminPolicyCoverage() {
  const coverage = useCoverage();

  return (
    <div data-testid="policy-coverage">
      <PageHeader
        title="制度落地"
        description="每一条已确认的制度条款，对全部品类审批策略的结论。缺口会指到具体品类。"
        action={
          <Link
            className="rounded-lg border border-line bg-card px-3 py-2 text-sm text-primary hover:bg-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            to="/admin/decision-workbench?tab=deviations"
          >
            查偏差与决策
          </Link>
        }
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "管理员" },
          { label: "制度落地" },
        ]}
      />

      {coverage.isPending ? <Loading label="正在比对制度与策略…" /> : null}
      {coverage.error ? <ErrorNote error={coverage.error} /> : null}

      {coverage.data ? (
        <>
          <div className="mb-6 grid gap-3 sm:grid-cols-3">
            <Stat
              label="缺口"
              value={
                <span data-testid="coverage-gap">{coverage.data.gap}</span>
              }
              hint="有品类的策略缺了规定要求的审批级"
              tone="danger"
            />
            <Stat
              label="不可机械核查"
              value={
                <span data-testid="coverage-unverifiable">
                  {coverage.data.unverifiable}
                </span>
              }
              hint="查不了 ≠ 通过；原因见下表"
              tone="warning"
            />
            <Stat
              label="已实现"
              value={
                <span data-testid="coverage-implemented">
                  {coverage.data.implemented}
                </span>
              }
              hint="在探过的金额档上，全部品类策略都满足"
              tone="success"
            />
          </div>

          <HintNote>
            条款先要经过人工确认才会进这张表 —— 机器抽出来的只是候选。
            「不可机械核查」表示这条规定没法自动判定（例如只写了"应当合理"），
            它<strong>不算落地</strong>，需要人工看。
          </HintNote>

          <div className="mt-6">
            <Card
              title="覆盖矩阵"
              description="按缺口 → 不可核查 → 已实现的顺序排：最该动手的排在最前面。"
            >
              {coverage.data.rows.length === 0 ? (
                <EmptyState>
                  还没有已确认的条款。先到「知识库」上传制度并抽取条款，
                  人工确认后才会进入这张表。
                </EmptyState>
              ) : (
                <Table caption="制度落地覆盖矩阵" sticky dense head={["条款", "状态", "制度要求", "结论依据"]}>
                  {coverage.data.rows.map((row) => {
                    const style =
                      STATUS_STYLE[row.status] ?? {
                        label: row.status,
                        tone: "neutral" as const,
                      };
                    return (
                      <Row key={row.clause_key}>
                        <Cell className="font-mono text-xs">
                          {row.clause_key}
                          <span className="ml-1 text-faint">v{row.version}</span>
                        </Cell>
                        <Cell>
                          <Badge tone={style.tone}>{style.label}</Badge>
                          <span className="ml-1 inline-block align-middle">
                            <Badge tone={row.mode === "EXACT" ? "success" : "neutral"}>
                              {MODE_LABEL[row.mode] ?? row.mode}
                            </Badge>
                          </span>
                        </Cell>
                        <Cell className="max-w-md">
                          <span className="block">{row.requirement || "—"}</span>
                          {row.source_quote ? (
                            <span className="mt-1 block text-xs text-faint">
                              原文：{row.source_quote}
                            </span>
                          ) : null}
                        </Cell>
                        <Cell className="max-w-md text-xs">
                          {row.status === "GAP" ? (
                            <ul className="space-y-1">
                              {row.gaps?.map((gap) => (
                                <li key={gap.policy_code}>
                                  <span className="font-mono text-danger">
                                    {gap.policy_code}
                                  </span>
                                  ：{gap.detail}
                                </li>
                              ))}
                            </ul>
                          ) : row.status === "UNVERIFIABLE" ? (
                            <span className="text-warning">{row.reason || "没有可判定的要求"}</span>
                          ) : (
                            <span className="text-muted">
                              探过{" "}
                              {(row.probed_fen?.length ?? 0) > 0
                                ? row.probed_fen?.map((fen) => `¥${yuan(fen)}`).join(" / ")
                                : "（无金额档）"}
                              ，全部满足
                            </span>
                          )}
                        </Cell>
                      </Row>
                    );
                  })}
                </Table>
              )}
            </Card>
          </div>
        </>
      ) : null}
    </div>
  );
}
