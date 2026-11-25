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

export function toMinutes(value: string): number {
  const [hour, minute] = value.split(":").map(Number);
  return hour * 60 + minute;
}

export function shiftBounds(shift: Pick<Shift, "start" | "end">): { start: number; end: number } {
  const start = toMinutes(shift.start);
  let end = toMinutes(shift.end);
  if (end <= start) end += 24 * 60;
  return { start, end };
}

export function layoutGantt(
  assignments: Assignment[],
  shifts: Shift[],
  pxPerHour = 40,
): GanttBar[] {
  const shiftMap = new Map(shifts.map((s) => [s.id, s]));
  const bars: GanttBar[] = [];
  const occupied = new Map<string, Array<{ start: number; end: number; lane: number }>>();

  for (const a of assignments) {
    const shift = shiftMap.get(a.shift_id);
    if (!shift) continue;
    const { start, end } = shiftBounds(shift);
    const key = `${a.employee_id}:${a.date}`;
    const lanes = occupied.get(key) ?? [];
    let lane = 0;
    while (lanes.some((item) => item.lane === lane && start < item.end && end > item.start)) {
      lane += 1;
    }
    lanes.push({ start, end, lane });
    occupied.set(key, lanes);
    bars.push({
      employeeId: a.employee_id,
      date: a.date,
      shiftId: a.shift_id,
      x: (start / 60) * pxPerHour,
      width: ((end - start) / 60) * pxPerHour,
      lane,
      // 16:00-00:00 恰好结束于 24:00，同样属于跨零点班次（计划测试要求标 true）。
      overnight: end >= 24 * 60,
    });
  }
  return bars;
}
