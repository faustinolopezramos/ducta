import { describe, expect, it } from "vitest";
import { initialEnv, mustFallBackToBase } from "./envChoice";

describe("initialEnv", () => {
  const envs = ["base", "dev", "staging", "prod"];
  it("starts in the latest run's environment when the project declares it", () => {
    expect(initialEnv("dev", envs, ["dev", "prod"])).toBe("dev");
  });
  it("does not start in an undeclared environment (it showed 'Run staging')", () => {
    expect(initialEnv("staging", envs, ["dev", "prod"])).toBeNull();
  });
  it("base is always fine; no run means no pick", () => {
    expect(initialEnv("base", envs, ["dev"])).toBe("base");
    expect(initialEnv(undefined, envs, ["dev"])).toBeNull();
  });
  it("without a declared list, any offered environment is fine", () => {
    expect(initialEnv("staging", envs, null)).toBe("staging");
  });
});

describe("mustFallBackToBase", () => {
  it("falls back under a project that does not offer the environment", () => {
    expect(mustFallBackToBase("qa", ["dev"], "p1")).toBe(true);
    expect(mustFallBackToBase("dev", ["dev"], "p1")).toBe(false);
  });
  it("keeps the choice outside a project (the env jumped to base between pages)", () => {
    expect(mustFallBackToBase("staging", ["dev"], null)).toBe(false);
  });
});
