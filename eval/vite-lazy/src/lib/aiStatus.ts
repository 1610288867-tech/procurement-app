/** AI 依赖状态的可读文案（H-003）。
 *
 * 抽成纯函数而不是写在 JSX 里，是为了让“状态 → 文案”的映射可以被 Vitest
 * 钉住：这几句文案是现场排障时**第一眼**看到的东西，改错了比没显示更误导。
 */

import type { AiDependencyStatus } from "../api/client";

export type DependencyKind = "llm" | "embedding";

/** 一行说明：模型名 + 是否可达 / 是否安装 / 是否走本地兜底。 */
export function describeDependency(
  status: AiDependencyStatus,
  kind: DependencyKind,
): string {
  const fallback = kind === "llm" ? "对话模型" : (status.provider ?? "Embedding");
  const model = status.model ?? fallback;

  if (kind === "llm" && (status.configured === false || status.mode === "local")) {
    return "未配置 · 本地兜底";
  }
  if (status.provider === "local") {
    return "本地哈希 · 离线";
  }
  if (status.reachable === null) {
    return `${model} · 未检查`;
  }
  if (status.reachable === false) {
    return `${model} · 不可达`;
  }
  if (status.model_present === false) {
    return `${model} · 未安装`;
  }
  return `${model} · 可达`;
}

/** 把后端的枚举原因翻成一句人话；未知值原样显示（不让排障信息丢在映射表外）。 */
export function describeDetail(detail: string): string {
  const labels: Record<string, string> = {
    ok: "可达",
    local: "本地",
    not_configured: "未配置",
    reachable: "可达",
    auth_required: "可达（需密钥）",
    model_missing: "模型未安装",
    timeout: "超时",
    unreachable: "不可达",
    invalid_url: "地址无效",
    invalid_provider: "提供方无效",
    invalid_response: "响应无法解析",
  };
  const label = labels[detail];
  if (label !== undefined) return label;
  if (detail.startsWith("http_5")) return "服务端错误";
  return detail;
}
