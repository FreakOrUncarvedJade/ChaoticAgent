import { describe, expect, it } from "vitest";

import { toEmployeePayload, validateEmployeeForm } from "../employeeForm";

const validForm = {
  employee_no: "E001",
  display_name: "张三",
  skills: "cashier",
  attributes: "门店=A",
  hourly_cost: 20,
  max_weekly_hours: 40,
};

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

  it("splits skills and attributes on full-width commas", () => {
    const payload = toEmployeePayload(
      { ...validForm, skills: "收银，理货", attributes: "门店=A，等级=3" },
      "t3",
    );
    expect(payload.skills).toEqual(["收银", "理货"]);
    expect(payload.attributes).toEqual({ 门店: "A", 等级: "3" });
  });
});

describe("validateEmployeeForm", () => {
  it("accepts a valid form", () => {
    expect(validateEmployeeForm(validForm)).toBeNull();
  });

  it("rejects blank employee number and name", () => {
    expect(validateEmployeeForm({ ...validForm, employee_no: "  " })).toBe("工号不能为空");
    expect(validateEmployeeForm({ ...validForm, display_name: "" })).toBe("姓名不能为空");
  });

  it("rejects a cleared hourly cost input instead of submitting 0", () => {
    expect(validateEmployeeForm({ ...validForm, hourly_cost: "" })).toBe(
      "时薪必须为不小于 0 的数字",
    );
  });

  it("rejects max_weekly_hours of 0", () => {
    expect(validateEmployeeForm({ ...validForm, max_weekly_hours: 0 })).toBe(
      "周工时上限必须为大于 0 的数字",
    );
  });

  it("rejects non-numeric number inputs", () => {
    expect(validateEmployeeForm({ ...validForm, hourly_cost: "abc" })).not.toBeNull();
    expect(validateEmployeeForm({ ...validForm, max_weekly_hours: " " })).not.toBeNull();
  });
});
