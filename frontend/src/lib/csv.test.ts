import { describe, expect, it } from "vitest";

import { toCsv } from "./csv";

describe("toCsv", () => {
  it("带 BOM 与 CRLF：Excel 打开中文不乱码", () => {
    const text = toCsv([["单号", "金额"]]);
    expect(text.startsWith("\ufeff")).toBe(true);
    expect(text).toBe("\ufeff单号,金额\r\n");
  });

  it("逗号 / 引号 / 换行 都按 RFC 4180 转义", () => {
    const text = toCsv([["a,b", 'say "hi"', "两行\n内容"]]);
    expect(text).toContain('"a,b"');
    expect(text).toContain('"say ""hi"""');
    expect(text).toContain('"两行\n内容"');
  });

  it("普通字段不加引号（否则整份文件都是引号，肉眼没法读）", () => {
    expect(toCsv([["PR-2026-0001", "1200.00"]])).toBe(
      "\ufeffPR-2026-0001,1200.00\r\n",
    );
  });

  it("以 = + - @ 开头的字段加前导单引号（防 Excel 公式注入）", () => {
    const text = toCsv([['=HYPERLINK("http://evil")', "+1", "-1", "@SUM(A1)"]]);
    expect(text).toContain(`"'=HYPERLINK(""http://evil"")"`);
    expect(text).toContain("'+1");
    expect(text).toContain("'-1");
    expect(text).toContain("'@SUM(A1)");
  });
});
