import { describe, expect, it } from "vitest";
import { canRemind, resolveInitialTeam, summaryEmptyText } from "./operationsLogic";

const teams = [
  { id: "t1", name: "A店" },
  { id: "t2", name: "B店" },
];

describe("resolveInitialTeam", () => {
  it("keeps an accessible requested team without a notice", () => {
    expect(resolveInitialTeam(teams, "t2")).toEqual({ teamId: "t2", notice: "" });
  });

  it("falls back to the first team with a hint when the requested team is inaccessible", () => {
    expect(resolveInitialTeam(teams, "t9")).toEqual({
      teamId: "t1",
      notice: "该团队不可访问，已切换到 A店",
    });
  });

  it("returns empty values for an empty team list", () => {
    expect(resolveInitialTeam([], "t1")).toEqual({ teamId: "", notice: "" });
    expect(resolveInitialTeam([], undefined)).toEqual({ teamId: "", notice: "" });
  });

  it("uses the first team without a notice on a normal load", () => {
    expect(resolveInitialTeam(teams, undefined)).toEqual({ teamId: "t1", notice: "" });
    expect(resolveInitialTeam(teams, "")).toEqual({ teamId: "t1", notice: "" });
  });
});

describe("canRemind", () => {
  it("is false without a publication detail", () => {
    expect(canRemind(null, { pending: 3 })).toBe(false);
  });

  it("is false for a superseded publication", () => {
    expect(canRemind({ status: "superseded" }, { pending: 3 })).toBe(false);
  });

  it("is false when nobody is pending", () => {
    expect(canRemind({ status: "published" }, { pending: 0 })).toBe(false);
  });

  it("is true for a published publication with pending confirmations", () => {
    expect(canRemind({ status: "published" }, { pending: 2 })).toBe(true);
  });
});

describe("summaryEmptyText", () => {
  it("is empty when there are todo items", () => {
    expect(summaryEmptyText(2, 1)).toBe("");
  });

  it("guides to team setup when there are no teams", () => {
    expect(summaryEmptyText(0, 0)).toBe("暂无团队。请先到「团队排班」创建团队并发布班表。");
  });

  it("reports all handled when teams exist without todos", () => {
    expect(summaryEmptyText(2, 0)).toBe("所有团队都已处理完，暂无待办。");
  });
});
