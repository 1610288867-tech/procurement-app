/** 金额换算唯一入口（与主前端 lib/money.ts 同原则）：库内一律整数分。 */
export function formatFen(fen: number): string {
  return "¥" + (fen / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
