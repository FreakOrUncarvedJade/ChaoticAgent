import { describe, expect, it } from "vitest";

import {
  canDecide,
  leaveImpactText,
  leaveStatusText,
  validateLeaveForm,
} from "./leaveLogic";

describe("leaveStatusText", () => {
  it("translates the three states", () => {
    expect(leaveStatusText("pending")).toBe("待审批");
    expect(leaveStatusText("approved")).toBe("已批准");
    expect(leaveStatusText("rejected")).toBe("未通过");
  });
});

describe("leaveImpactText", () => {
  it("says nothing is affected when the schedule has no shifts", () => {
    expect(leaveImpactText(null)).toBe("不影响已发布班表");
    expect(leaveImpactText({ assignment_count: 0, publications: [] })).toBe(
      "不影响已发布班表",
    );
  });

  it("lists the affected version numbers", () => {
    expect(
      leaveImpactText({
        assignment_count: 2,
        publications: [{ version: 3 }, { version: 2 }],
      }),
    ).toBe("影响 2 个班次（v2、v3）");
  });
});

describe("canDecide", () => {
  it("only allows deciding pending requests", () => {
    expect(canDecide("pending")).toBe(true);
    expect(canDecide("approved")).toBe(false);
    expect(canDecide("rejected")).toBe(false);
  });
});

describe("validateLeaveForm", () => {
  const today = "2026-11-28";

  it("accepts a valid request", () => {
    expect(
      validateLeaveForm({ start: "2026-11-30", end: "2026-12-01", reason: "家中有事" }, today),
    ).toEqual([]);
  });

  it("requires both dates", () => {
    expect(validateLeaveForm({ start: "", end: "", reason: "家中有事" }, today)).toEqual([
      "请选择请假起止日期",
    ]);
  });

  it("rejects reversed and past ranges and short reasons together", () => {
    expect(
      validateLeaveForm({ start: "2026-11-27", end: "2026-11-26", reason: "事" }, today),
    ).toEqual([
      "开始日期不能晚于结束日期",
      "不能为过去的日期请假",
      "请假原因至少 2 个字",
    ]);
  });

  it("rejects reasons longer than the API limit", () => {
    expect(
      validateLeaveForm(
        { start: "2026-11-30", end: "2026-11-30", reason: "事".repeat(301) },
        today,
      ),
    ).toEqual(["请假原因不能超过 300 字"]);
  });
});
