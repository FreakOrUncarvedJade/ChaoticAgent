import { describe, expect, it } from "vitest";
import {
  applyMove,
  buildScheduleMatrix,
  cellKey,
  mergeLocks,
  overlayAssignments,
  type Overrides,
} from "./schedule";

describe("buildScheduleMatrix", () => {
  it("fills cells by employee and date", () => {
    const matrix = buildScheduleMatrix(
      ["E1", "E2"],
      ["2026-12-07", "2026-12-08"],
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E2", date: "2026-12-08", shift_id: "night" },
      ],
    );
    expect(matrix.rows[0].cells["2026-12-07"]).toBe("morning");
    expect(matrix.rows[0].cells["2026-12-08"]).toBeNull();
    expect(matrix.rows[1].cells["2026-12-08"]).toBe("night");
  });

  it("marks duplicate shifts on the same day", () => {
    const matrix = buildScheduleMatrix(
      ["E1"],
      ["2026-12-07"],
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E1", date: "2026-12-07", shift_id: "night" },
      ],
    );
    expect(matrix.rows[0].cells["2026-12-07"]).toBe("morning+night");
  });

  it("keeps column order stable", () => {
    const matrix = buildScheduleMatrix(["E2", "E1"], ["2026-12-08", "2026-12-07"], []);
    expect(matrix.dates).toEqual(["2026-12-08", "2026-12-07"]);
    expect(matrix.rows.map((r) => r.employeeId)).toEqual(["E2", "E1"]);
  });
});

describe("drag move overrides", () => {
  const base = [
    { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
    { employee_id: "E2", date: "2026-12-08", shift_id: "night" },
  ];

  it("empties the source cell and fills the target cell", () => {
    const overrides = applyMove({}, base[0], { employee_id: "E2", date: "2026-12-07", shift_id: "morning" });
    const merged = overlayAssignments(base, overrides);
    expect(merged.some((a) => a.employee_id === "E1" && a.date === "2026-12-07")).toBe(false);
    expect(merged).toContainEqual({ employee_id: "E2", date: "2026-12-07", shift_id: "morning" });
    expect(merged).toContainEqual(base[1]);
  });

  it("overwrites an occupied target cell with the moved shift", () => {
    const target = { employee_id: "E2", date: "2026-12-08", shift_id: "evening" };
    const merged = overlayAssignments(base, applyMove({}, base[0], target));
    const atTarget = merged.filter((a) => cellKey(a) === cellKey(target));
    expect(atTarget).toEqual([{ employee_id: "E2", date: "2026-12-08", shift_id: "morning" }]);
  });

  it("merges overrides across several moves", () => {
    const first = applyMove({}, base[0], { employee_id: "E3", date: "2026-12-07", shift_id: "morning" });
    const second = applyMove(first, base[1], { employee_id: "E3", date: "2026-12-08", shift_id: "night" });
    expect(second).toEqual({
      "E1:2026-12-07": null,
      "E2:2026-12-08": null,
      "E3:2026-12-07": "morning",
      "E3:2026-12-08": "night",
    } satisfies Overrides);
    const merged = overlayAssignments(base, second);
    expect(merged.every((a) => a.employee_id === "E3")).toBe(true);
    expect(merged).toHaveLength(2);
  });

  it("ignores a move onto the same cell", () => {
    expect(applyMove({}, base[0], { ...base[0] })).toEqual({});
  });

  it("deduplicates locks by employee and date", () => {
    const locked = mergeLocks(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "morning" }],
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E2", date: "2026-12-07", shift_id: "night" },
      ],
    );
    expect(locked).toHaveLength(2);
    expect(locked.map(cellKey)).toEqual(["E1:2026-12-07", "E2:2026-12-07"]);
  });
});
