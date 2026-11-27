import { describe, expect, it } from "vitest";
import type { ScheduleProblemPayload } from "../types";
import {
  clonePayload,
  formFromPayload,
  mergeFormIntoRaw,
  nextCopyName,
  parsePayloadJson,
  validatePayload,
} from "./templatePayload";

const base: ScheduleProblemPayload = {
  version: "1.0",
  template: "X",
  horizon: { start: "2026-12-07", days: 7 },
  shifts: [
    {
      id: "day",
      start: "08:00",
      end: "20:00",
      demand: 2,
      required_skills: ["RN"],
      requirements: {},
    },
  ],
  employees: [
    {
      id: "E1",
      skills: ["RN"],
      attributes: {},
      hourly_cost: 40,
      max_weekly_hours: 40,
      preferences: { avoid_shifts: ["night"], wanted_shifts: ["day"] },
    },
  ],
  constraints: [{ type: "coverage", level: "hard", weight: 1, params: {} }],
  demand_intervals: [{ weekday: 1 }],
  prior_assignments: [],
};

describe("validatePayload", () => {
  it("accepts a valid payload", () => {
    expect(validatePayload(base)).toBeNull();
  });

  it("rejects times outside the 30 minute grid", () => {
    const payload = clonePayload(base);
    payload.shifts[0].start = "08:15";
    expect(validatePayload(payload)).toContain("30 分钟网格");
  });

  it("rejects duplicate shift and employee ids", () => {
    const dupShift = clonePayload(base);
    dupShift.shifts = [dupShift.shifts[0], { ...dupShift.shifts[0] }];
    expect(validatePayload(dupShift)).toContain("班次 id 重复");

    const dupEmployee = clonePayload(base);
    dupEmployee.employees = [dupEmployee.employees[0], { ...dupEmployee.employees[0] }];
    expect(validatePayload(dupEmployee)).toContain("员工 id 重复");
  });
});

describe("mergeFormIntoRaw", () => {
  it("keeps advanced fields and raw preferences while applying form values", () => {
    const raw = clonePayload(base);
    const form = formFromPayload(raw);
    delete form.employees[0].preferences;
    form.employees[0].max_weekly_hours = 32;
    form.horizon.days = 14;

    const merged = mergeFormIntoRaw(raw, form, "Y");
    expect(merged.template).toBe("Y");
    expect(merged.horizon.days).toBe(14);
    expect(merged.employees[0].max_weekly_hours).toBe(32);
    expect(merged.employees[0].preferences?.wanted_shifts).toEqual(["day"]);
    expect(merged.demand_intervals).toEqual([{ weekday: 1 }]);
    expect(merged.prior_assignments).toEqual([]);
  });
});

describe("parsePayloadJson", () => {
  it("roundtrips a payload", () => {
    expect(parsePayloadJson(JSON.stringify(base)).shifts[0].id).toBe("day");
  });

  it("rejects malformed json", () => {
    expect(() => parsePayloadJson("{")).toThrow("JSON 解析失败");
    expect(() => parsePayloadJson('{"horizon":{}}')).toThrow("horizon");
  });
});

describe("nextCopyName", () => {
  it("appends copy suffix without collisions", () => {
    expect(nextCopyName("A", [])).toBe("A 副本");
    expect(nextCopyName("A", ["a 副本"])).toBe("A 副本 2");
    expect(nextCopyName("A", ["A 副本", "A 副本 2"])).toBe("A 副本 3");
  });
});
