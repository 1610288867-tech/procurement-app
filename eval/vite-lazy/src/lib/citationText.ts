/**
 * 把“能唯一映射到来源的文件编号”归一成 `[n]`（阶段 12）。
 *
 * 后端在落库前也会做同一件事；这里再做一次是因为 **SSE 已经发出的 delta 不会回改**。
 * 典型输入：`根据[M11PAGE-XXXX]，……` → `根据[1]，……`。
 *
 * 规则刻意保守：只处理非数字方括号；只有该 token 在恰好一条来源的原文里出现才替换；
 * 多条来源都包含（同制度多版本）时保持原样，不猜。
 */
export interface CitationSourceLike {
  number: number;
  content: string;
}

export function normalizeCitationText(
  text: string,
  sources: CitationSourceLike[],
): string {
  return text.replace(/\[([^\]\d][^\]]{0,120})\]/g, (match, rawToken: string) => {
    const token = rawToken.trim();
    if (!token) return match;
    const hits = sources.filter((source) => source.content.includes(token));
    const only = hits.length === 1 ? hits[0] : undefined;
    return only ? `[${only.number}]` : match;
  });
}
