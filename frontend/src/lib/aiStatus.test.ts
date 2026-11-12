import { describe, expect, it } from "vitest";

import { describeDependency, describeDetail } from "./aiStatus";
import type { AiDependencyStatus } from "../api/client";

function status(overrides: Partial<AiDependencyStatus> = {}): AiDependencyStatus {
  return {
    model: "qwen-test",
    reachable: true,
    model_present: true,
    detail: "ok",
    latency_ms: 12,
    ...overrides,
  };
}

describe("describeDependency", () => {
  it("未配置对话模型时明确说走本地兜底", () => {
    expect(
      describeDependency(status({ configured: false, mode: "local" }), "llm"),
    ).toBe("未配置 · 本地兜底");
  });

  it("可达且模型已安装时显示模型名", () => {
    expect(describeDependency(status(), "llm")).toBe("qwen-test · 可达");
  });

  it("模型没装时优先说“未安装”，不笼统说不可达", () => {
    expect(describeDependency(status({ model_present: false }), "embedding")).toBe(
      "qwen-test · 未安装",
    );
  });

  it("连不上时说不可达", () => {
    expect(describeDependency(status({ reachable: false }), "embedding")).toBe(
      "qwen-test · 不可达",
    );
  });

  it("本地哈希 embedding 不显示成“不可达”", () => {
    expect(
      describeDependency(
        status({ provider: "local", model: null, reachable: true }),
        "embedding",
      ),
    ).toBe("本地哈希 · 离线");
  });
});

describe("describeDetail", () => {
  it("已知原因翻成中文", () => {
    expect(describeDetail("model_missing")).toBe("模型未安装");
    expect(describeDetail("timeout")).toBe("超时");
  });

  it("5xx 归为服务端错误", () => {
    expect(describeDetail("http_503")).toBe("服务端错误");
  });

  it("未知原因原样返回，不吞掉排障信息", () => {
    expect(describeDetail("something_new")).toBe("something_new");
  });
});
