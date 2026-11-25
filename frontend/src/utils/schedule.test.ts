import { describe, expect, it } from "vitest";
import { buildScheduleMatrix } from "./schedule";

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
