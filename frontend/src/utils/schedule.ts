import type { Assignment } from "../types";

export interface MatrixRow {
  employeeId: string;
  cells: Record<string, string | null>;
}

export interface Matrix {
  dates: string[];
  rows: MatrixRow[];
}

export function buildScheduleMatrix(
  employees: string[],
  dates: string[],
  assignments: Assignment[],
): Matrix {
  const rows: MatrixRow[] = employees.map((employeeId) => {
    const cells: Record<string, string | null> = {};
    for (const date of dates) cells[date] = null;
    return { employeeId, cells };
  });
  const index = new Map(rows.map((row) => [row.employeeId, row]));
  for (const a of assignments) {
    const row = index.get(a.employee_id);
    if (!row) continue;
    const current = row.cells[a.date];
    row.cells[a.date] = current ? `${current}+${a.shift_id}` : a.shift_id;
  }
  return { dates, rows };
}
