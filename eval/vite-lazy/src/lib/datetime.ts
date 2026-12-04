/** 时间格式化：全站只在这里把 ISO 字符串变成人看的文字。
 *
 * ============================ 为什么必须集中 ============================
 * 后端的时间是**带 `Z` 的 UTC**（实测：`"submitted_at":"2026-10-04T01:58:59.306004Z"`）。
 * 改之前前端有 9 处 `slice(0, 16 | 19)`，那是把 UTC 当本地时间切 ——
 * 在东八区的屏幕上，每一条时间都比真实时间**早 8 小时**，而且不报错。
 * 另外几处用 `toLocaleString()`（本地时区），于是同一个页面里两套时间基准并存。
 *
 * 所以：**页面不自己拼时间**，一律从这里取。要改格式、要换时区展示，只改这一处。
 *
 * 另一条约定：解析失败不抛错，返回破折号。时间显示错一个字符没人受伤，
 * 但整页因为一条脏数据崩掉（没有 ErrorBoundary 时就是白屏）是另一回事。
 */

const pad = (value: number) => String(value).padStart(2, "0");

function toDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }
  if (typeof value === "number") {
    const fromEpoch = new Date(value);
    return Number.isNaN(fromEpoch.getTime()) ? null : fromEpoch;
  }

  // 后端契约是"带时区的 ISO"。没有时区后缀的也按 UTC 解释：
  // 服务端统一存 UTC，把它当本地时间读会静默偏移，而偏移是看不见的错误。
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
  const date = new Date(hasZone ? value : `${value}Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** `2026-10-04 09:58` —— 表格、详情页里最常用的一种。 */
export function formatDateTime(value: string | number | Date | null | undefined): string {
  const date = toDate(value);
  if (!date) return "—";
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    ` ${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** `2026-10-04` —— 只要日期的场合（资质到期、导出文件名）。 */
export function formatDate(value: string | number | Date | null | undefined): string {
  const date = toDate(value);
  if (!date) return "—";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** `09:58` —— 同一天内的一组事件。 */
export function formatTime(value: string | number | Date | null | undefined): string {
  const date = toDate(value);
  if (!date) return "—";
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 列表里"多久以前"比绝对时间更好扫：`3 天前`。
 *
 * 只用于 7 天内；更早的交给 `formatDate` —— 把三个月前的事写成
 * "97 天前"，读者还得自己换算，那是帮倒忙。
 */
export function formatRelative(
  value: string | number | Date | null | undefined,
  now: Date = new Date(),
): string {
  const date = toDate(value);
  if (!date) return "—";

  const diffMs = now.getTime() - date.getTime();
  if (diffMs < 0) return formatDateTime(date); // 未来时间不做"还剩多久"的推测
  const minutes = Math.floor(diffMs / 60_000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days === 1) return "昨天";
  if (days < 7) return `${days} 天前`;
  return formatDate(date);
}

/** 时间线用：今天/昨天给出时刻，更早给出日期。 */
export function formatSmartTime(
  value: string | number | Date | null | undefined,
  now: Date = new Date(),
): string {
  const date = toDate(value);
  if (!date) return "—";

  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) return `今天 ${formatTime(date)}`;

  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const isYesterday =
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate();
  if (isYesterday) return `昨天 ${formatTime(date)}`;

  return formatDateTime(date);
}
