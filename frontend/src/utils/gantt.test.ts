import { describe, expect, it } from "vitest";
import { layoutGantt, layoutGanttWeek, shiftBounds } from "./gantt";

const shifts = [
  { id: "morning", start: "08:00", end: "16:00" },
  { id: "evening", start: "16:00", end: "00:00" },
  { id: "night", start: "00:00", end: "08:00" },
];

describe("gantt layout", () => {
  it("computes x and width in pixels", () => {
    const bars = layoutGantt(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "morning" }],
      shifts,
      40,
    );
    expect(bars[0].x).toBe(320);
    expect(bars[0].width).toBe(320);
  });

  it("treats 16:00-00:00 as 8 hours and marks overnight", () => {
    expect(shiftBounds({ start: "16:00", end: "00:00" })).toEqual({ start: 960, end: 1440 });
    const bars = layoutGantt(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "evening" }],
      shifts,
      40,
    );
    expect(bars[0].overnight).toBe(true);
    expect(bars[0].width).toBe(320);
  });

  it("assigns different lanes to overlapping shifts", () => {
    const bars = layoutGantt(
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
      ],
      shifts,
      40,
    );
    expect(bars[0].lane).toBe(0);
    expect(bars[1].lane).toBe(1);
  });

  it("ignores unknown shift ids", () => {
    expect(layoutGantt([{ employee_id: "E1", date: "2026-12-07", shift_id: "ghost" }], shifts)).toEqual([]);
  });

  it("counts overnight spill into the next day lane", () => {
    const cross = { id: "cross", start: "22:00", end: "06:00" };
    const bars = layoutGantt(
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "cross" },
        { employee_id: "E1", date: "2026-12-08", shift_id: "night" },
      ],
      [...shifts, cross],
      40,
      ["2026-12-07", "2026-12-08"],
    );
    expect(bars[0].lane).toBe(0);
    // D+1 00:00-08:00 与 D 日 22:00-06:00 的溢出尾段重叠，分到不同 lane。
    expect(bars[1].lane).toBe(1);
  });
});

describe("week gantt layout", () => {
  const dates = ["2026-12-07", "2026-12-08"];

  it("places the same employee's bars in different date columns", () => {
    const bars = layoutGanttWeek(
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E1", date: "2026-12-08", shift_id: "morning" },
      ],
      shifts,
      dates,
      10,
    );
    expect(bars.map((bar) => bar.column)).toEqual([0, 1]);
    expect(bars.map((bar) => bar.lane)).toEqual([0, 0]);
  });

  it("keeps overnight marking and overhang inside the column", () => {
    const cross = { id: "cross", start: "22:00", end: "02:00" };
    const bars = layoutGanttWeek(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "cross" }],
      [...shifts, cross],
      dates,
      10,
    );
    expect(bars[0].overnight).toBe(true);
    expect(bars[0].column).toBe(0);
    expect(bars[0].x + bars[0].width).toBeGreaterThan(24 * 10);
  });
});
