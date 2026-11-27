import type { PublicationDetail } from "../../api/workforce";

export interface PrintGrid {
  employees: { id: string; name: string }[];
  dates: string[];
  cells: Record<string, Record<string, string[]>>;
}

export function addDays(iso: string, offset: number): string {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + offset)).toISOString().slice(0, 10);
}

export function buildPrintGrid(detail: PublicationDetail): PrintGrid {
  const names = new Map<string, string>();
  const cells: Record<string, Record<string, string[]>> = {};
  for (const item of detail.assignments) {
    names.set(
      item.employee_id,
      item.employee_name || item.employee_no || item.employee_id,
    );
    cells[item.employee_id] ??= {};
    (cells[item.employee_id][item.date] ??= []).push(
      `${item.shift_id} ${item.start_time}-${item.end_time}`,
    );
  }
  const employees = [...names.entries()]
    .map(([id, name]) => ({ id, name }))
    .sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
  const dates = Array.from({ length: detail.days }, (_, index) =>
    addDays(detail.period_start, index),
  );
  return { employees, dates, cells };
}
