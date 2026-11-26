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

/** 本地覆盖层：键为 `employeeId:date`，值为班次 id；`null` 表示该格已被拖空。 */
export type Overrides = Record<string, string | null>;

export function cellKey(value: Pick<Assignment, "employee_id" | "date">): string {
  return `${value.employee_id}:${value.date}`;
}

/** 服务端 assignments 叠加本地覆盖（拖拽结果），保持原有顺序并把新增格追加在末尾。 */
export function overlayAssignments(base: Assignment[], overrides: Overrides): Assignment[] {
  const result: Assignment[] = [];
  const handled = new Set<string>();
  for (const a of base) {
    const key = cellKey(a);
    const override = Object.prototype.hasOwnProperty.call(overrides, key) ? overrides[key] : undefined;
    if (override === undefined) {
      result.push({ ...a });
      continue;
    }
    if (handled.has(key)) continue;
    handled.add(key);
    if (override !== null) result.push({ employee_id: a.employee_id, date: a.date, shift_id: override });
  }
  for (const [key, shiftId] of Object.entries(overrides)) {
    if (shiftId === null || handled.has(key)) continue;
    const separator = key.indexOf(":");
    result.push({
      employee_id: key.slice(0, separator),
      date: key.slice(separator + 1),
      shift_id: shiftId,
    });
  }
  return result;
}

/** 把 from 格的班次移动到 to 格：源格置空，目标格写入源班次。 */
export function applyMove(overrides: Overrides, from: Assignment, to: Assignment): Overrides {
  if (cellKey(from) === cellKey(to)) return { ...overrides };
  return { ...overrides, [cellKey(from)]: null, [cellKey(to)]: from.shift_id };
}

/** 合并锁定格并按 `employeeId:date` 去重；同一格重复锁定时以最后一次为准。 */
export function mergeLocks(locks: Assignment[], additions: Assignment[]): Assignment[] {
  const merged = new Map<string, Assignment>();
  for (const a of [...locks, ...additions]) merged.set(cellKey(a), { ...a });
  return [...merged.values()];
}
