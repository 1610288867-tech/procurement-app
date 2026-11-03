/** CSV 导出（阶段 5）。
 *
 * ============================ 为什么自己写 ============================
 * 只为"把当前表格带走"这一件事，引一个导出库不划算；真正容易错的只有三处，
 * 而这三处都会让文件在 Excel 里打开时**看起来是对的、实际是坏的**：
 *
 * 1. **BOM**：不带 `\ufeff` 时 Excel 按 GBK 猜编码，中文列名变成乱码；
 * 2. **引号转义**：字段里出现逗号 / 引号 / 换行时必须整体加引号，且 `"` 要写成 `""`；
 * 3. **行尾**：用 `\r\n`（Excel 与 RFC 4180 都按这个认）。
 *
 * 单元测试见 `csv.test.ts` —— 三处各有一条用例，别只测"能导出"。
 */

const BOM = "\ufeff";
const EOL = "\r\n";

/** Excel 把这些开头的单元格当公式执行：`=1+1`、`+1`、`-1`、`@SUM(...)`。 */
const FORMULA_PREFIX = /^[=+\-@\t\r]/;

function escapeCell(value: string): string {
  // 公式注入：标题这类字段是用户自己填的，导出后在别人的 Excel 里被执行 ——
  // 轻则显示 #NAME?，重则通过 DDE 拉起外部程序。加一个前导单引号强制按文本处理，
  // Excel / LibreOffice / WPS 都认这个约定。
  const cell = FORMULA_PREFIX.test(value) ? `'${value}` : value;
  // 逗号、引号、换行：任何一个出现就整体加引号
  if (/[",\r\n]/.test(cell)) return `"${cell.replaceAll('"', '""')}"`;
  return cell;
}

/** 二维数组 → CSV 文本（含 BOM 与 CRLF）。第一行一般放表头。 */
export function toCsv(rows: readonly (readonly string[])[]): string {
  return BOM + rows.map((row) => row.map(escapeCell).join(",")).join(EOL) + EOL;
}

/** 触发浏览器下载。文件名由调用方给（含日期，方便区分多份导出）。 */
export function downloadCsv(filename: string, csv: string): void {
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.rel = "noopener";
  document.body.append(link);
  link.click();
  link.remove();
  // 立刻 revoke 在部分浏览器会让下载中断，交给下一轮事件循环
  setTimeout(() => URL.revokeObjectURL(url), 0);
}
