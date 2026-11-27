import { describe, expect, it } from "vitest";
import { buildPrintGrid } from "./publicationGrid";
import type { PublicationDetail } from "../../api/workforce";

const detail: PublicationDetail = {
  id: "pub_1",
  team_id: "t1",
  session_id: "s1",
  version: 1,
  period_start: "2026-12-07",
  days: 3,
  status: "published",
  published_at: null,
  confirmations: [],
  assignments: [
    { id: "a1", employee_id: "e1", employee_no: "E1", employee_name: "张三",
      date: "2026-12-07", shift_id: "morning", start_time: "08:00", end_time: "16:00" },
    { id: "a2", employee_id: "e1", employee_no: "E1", employee_name: "张三",
      date: "2026-12-07", shift_id: "evening", start_time: "16:00", end_time: "00:00" },
    { id: "a3", employee_id: "e2", employee_no: "E2", employee_name: "李四",
      date: "2026-12-09", shift_id: "morning", start_time: "08:00", end_time: "16:00" },
  ],
};

describe("buildPrintGrid", () => {
  it("builds dates and multi-shift cells", () => {
    const grid = buildPrintGrid(detail);
    expect(grid.dates).toEqual(["2026-12-07", "2026-12-08", "2026-12-09"]);
    expect(grid.employees.map((row) => row.name)).toEqual(["李四", "张三"]);
    expect(grid.cells.e1["2026-12-07"]).toEqual([
      "morning 08:00-16:00",
      "evening 16:00-00:00",
    ]);
    expect(grid.cells.e1["2026-12-08"]).toBeUndefined();
  });
});
