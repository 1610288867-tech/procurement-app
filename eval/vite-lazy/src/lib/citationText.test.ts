import { describe, expect, it } from "vitest";

import { normalizeCitationText } from "./citationText";

const sources = [
  { number: 1, content: "（本文件编号：M11PAGE-ABC）第一条" },
  { number: 2, content: "另一份制度" },
];

describe("normalizeCitationText", () => {
  it("把唯一可映射的文件编号换成来源编号", () => {
    expect(normalizeCitationText("根据[M11PAGE-ABC]，应当招标。", sources)).toBe(
      "根据[1]，应当招标。",
    );
  });

  it("多条来源都包含同一 token 时不猜", () => {
    const ambiguous = [
      { number: 1, content: "（编号：M11PAGE-ABC）" },
      { number: 2, content: "（编号：M11PAGE-ABC）" },
    ];
    expect(normalizeCitationText("根据[M11PAGE-ABC]，……", ambiguous)).toBe(
      "根据[M11PAGE-ABC]，……",
    );
  });

  it("合法数字引用不动", () => {
    expect(normalizeCitationText("根据[1]与[2]，……", sources)).toBe(
      "根据[1]与[2]，……",
    );
  });
});
