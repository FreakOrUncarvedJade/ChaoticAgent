import { describe, expect, it } from "vitest";
import { layoutGantt, shiftBounds } from "./gantt";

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
});
