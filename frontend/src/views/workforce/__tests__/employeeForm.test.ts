import { describe, expect, it } from "vitest";

import { toEmployeePayload } from "../employeeForm";

describe("toEmployeePayload", () => {
  it("trims fields and parses skills and attributes", () => {
    const payload = toEmployeePayload(
      {
        employee_no: " E001 ",
        display_name: " 张三 ",
        skills: "cashier, barista",
        attributes: "门店=A, 等级=3",
        hourly_cost: "22",
        max_weekly_hours: "40",
      },
      "t1",
    );
    expect(payload).toEqual({
      team_id: "t1",
      employee_no: "E001",
      display_name: "张三",
      skills: ["cashier", "barista"],
      attributes: { 门店: "A", 等级: "3" },
      hourly_cost: 22,
      max_weekly_hours: 40,
    });
  });

  it("drops empty entries and malformed attribute pairs", () => {
    const payload = toEmployeePayload(
      {
        employee_no: "E002",
        display_name: "李四",
        skills: " , ,",
        attributes: "门店=A, 缺少等号",
        hourly_cost: 18,
        max_weekly_hours: 32,
      },
      "t2",
    );
    expect(payload.skills).toEqual([]);
    expect(payload.attributes).toEqual({ 门店: "A" });
    expect(payload.hourly_cost).toBe(18);
    expect(payload.max_weekly_hours).toBe(32);
  });
});
