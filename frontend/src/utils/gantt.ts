import type { Assignment, Shift } from "../types";

export interface GanttBar {
  employeeId: string;
  date: string;
  shiftId: string;
  x: number;
  width: number;
  lane: number;
  overnight: boolean;
}

export interface GanttWeekBar extends GanttBar {
  /** 周视图中的日期列下标（对应 dates 数组）。 */
  column: number;
}

const MINUTES_PER_DAY = 24 * 60;

export function toMinutes(value: string): number {
  const [hour, minute] = value.split(":").map(Number);
  return hour * 60 + minute;
}

export function shiftBounds(shift: Pick<Shift, "start" | "end">): { start: number; end: number } {
  const start = toMinutes(shift.start);
  let end = toMinutes(shift.end);
  if (end <= start) end += MINUTES_PER_DAY;
  return { start, end };
}

function resolveDates(assignments: Assignment[], dates?: string[]): string[] {
  if (dates && dates.length) return dates;
  return [...new Set(assignments.map((a) => a.date))].sort();
}

/**
 * 按员工做 lane 分配，时间轴折算为跨日绝对分钟：
 * D 日 22:00–06:00 与 D+1 日 00:00–08:00 视为重叠，落到不同 lane。
 */
export function layoutGantt(
  assignments: Assignment[],
  shifts: Pick<Shift, "id" | "start" | "end">[],
  pxPerHour = 40,
  dates?: string[],
): GanttBar[] {
  const shiftMap = new Map(shifts.map((s) => [s.id, s]));
  const dateList = resolveDates(assignments, dates);
  const dateIndex = new Map(dateList.map((date, index) => [date, index]));
  const bars: GanttBar[] = [];
  const occupied = new Map<string, Array<{ start: number; end: number; lane: number }>>();

  for (const a of assignments) {
    const shift = shiftMap.get(a.shift_id);
    if (!shift) continue;
    const dayIndex = dateIndex.get(a.date);
    if (dayIndex === undefined) continue;
    const { start, end } = shiftBounds(shift);
    const absStart = dayIndex * MINUTES_PER_DAY + start;
    const absEnd = dayIndex * MINUTES_PER_DAY + end;
    const lanes = occupied.get(a.employee_id) ?? [];
    let lane = 0;
    while (lanes.some((item) => item.lane === lane && absStart < item.end && absEnd > item.start)) {
      lane += 1;
    }
    lanes.push({ start: absStart, end: absEnd, lane });
    occupied.set(a.employee_id, lanes);
    bars.push({
      employeeId: a.employee_id,
      date: a.date,
      shiftId: a.shift_id,
      x: (start / 60) * pxPerHour,
      width: ((end - start) / 60) * pxPerHour,
      lane,
      // 16:00-00:00 恰好结束于 24:00，同样属于跨零点班次（计划测试要求标 true）。
      overnight: end >= MINUTES_PER_DAY,
    });
  }
  return bars;
}

/** 周视图：横轴按日期列，列内仍按 24 小时定位。 */
export function layoutGanttWeek(
  assignments: Assignment[],
  shifts: Pick<Shift, "id" | "start" | "end">[],
  dates: string[],
  pxPerHour = 40,
): GanttWeekBar[] {
  const columnOf = new Map(dates.map((date, index) => [date, index]));
  return layoutGantt(assignments, shifts, pxPerHour, dates)
    .filter((bar) => columnOf.has(bar.date))
    .map((bar) => ({ ...bar, column: columnOf.get(bar.date) as number }));
}
