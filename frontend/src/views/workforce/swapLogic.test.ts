import { describe, expect, it } from "vitest";

import {
  canCancel,
  canTargetDecide,
  swapKindText,
  swapStatusText,
  swapViolationText,
} from "./swapLogic";

const request = {
  status: "pending_target",
  requester: { employee_id: "e1" },
  target: { employee_id: "e2" },
};

describe("swapStatusText", () => {
  it("translates every state", () => {
    expect(swapStatusText("pending_target")).toBe("等待对方确认");
    expect(swapStatusText("pending_manager")).toBe("待主管审批");
    expect(swapStatusText("approved")).toBe("已生效");
    expect(swapStatusText("rejected")).toBe("已拒绝");
    expect(swapStatusText("cancelled")).toBe("已撤回");
    expect(swapStatusText("whatever")).toBe("whatever");
  });
});

describe("swapKindText", () => {
  it("translates the two kinds", () => {
    expect(swapKindText("swap")).toBe("换班");
    expect(swapKindText("giveaway")).toBe("转让");
  });
});

describe("canTargetDecide", () => {
  it("only lets the target act on a pending_target request", () => {
    expect(canTargetDecide(request, "e2")).toBe(true);
    expect(canTargetDecide(request, "e1")).toBe(false);
    expect(canTargetDecide(request, null)).toBe(false);
    expect(canTargetDecide({ ...request, status: "pending_manager" }, "e2")).toBe(false);
  });
});

describe("canCancel", () => {
  it("only lets the requester cancel a pending_target request", () => {
    expect(canCancel(request, "e1")).toBe(true);
    expect(canCancel(request, "e2")).toBe(false);
    expect(canCancel({ ...request, status: "approved" }, "e1")).toBe(false);
  });
});

describe("swapViolationText", () => {
  it("joins every message", () => {
    expect(swapViolationText(null)).toBe("");
    expect(swapViolationText([])).toBe("");
    expect(
      swapViolationText([
        { code: "skill_mismatch", message: "缺少技能：收银" },
        { code: "unavailable", message: "当天不可用" },
      ]),
    ).toBe("缺少技能：收银；当天不可用");
  });
});
