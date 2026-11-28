import { describe, expect, it } from "vitest";

import { candidateLabel, gapEmptyText, gapRows } from "./gapLogic";

describe("gapRows", () => {
  it("keeps only positive gaps and sorts by date then shift", () => {
    const rows = [
      { date: "2026-12-12", shift_id: "cashier", demand: 1, assigned: 0, gap: 1 },
      { date: "2026-12-10", shift_id: "morning", demand: 2, assigned: 2, gap: 0 },
      { date: "2026-12-10", shift_id: "evening", demand: 1, assigned: 0, gap: 1 },
      { date: "2026-12-11", shift_id: "morning", demand: 2, assigned: 3, gap: -1 },
    ];

    expect(gapRows(rows).map((row) => `${row.date}-${row.shift_id}`)).toEqual([
      "2026-12-10-evening",
      "2026-12-12-cashier",
    ]);
  });
});

describe("candidateLabel", () => {
  it("prefers name with employee number", () => {
    expect(
      candidateLabel({ employee_id: "e1", employee_no: "E1", employee_name: "张三" }),
    ).toBe("张三（E1）");
    expect(
      candidateLabel({ employee_id: "e1", employee_no: "E1", employee_name: "" }),
    ).toBe("E1");
    expect(candidateLabel({ employee_id: "e1", employee_no: "", employee_name: "" })).toBe(
      "e1",
    );
  });
});

describe("gapEmptyText", () => {
  it("explains interval demand", () => {
    expect(gapEmptyText("interval_demand", [])).toBe(
      "该版本按时间片排班，暂不支持班次级缺口",
    );
  });

  it("says there is no gap when everything is covered", () => {
    expect(
      gapEmptyText("shift_demand", [
        { date: "2026-12-10", shift_id: "morning", demand: 1, assigned: 1, gap: 0 },
      ]),
    ).toBe("当前版本没有缺口");
  });

  it("stays quiet when a gap exists", () => {
    expect(
      gapEmptyText("shift_demand", [
        { date: "2026-12-10", shift_id: "morning", demand: 2, assigned: 1, gap: 1 },
      ]),
    ).toBe("");
  });
});
