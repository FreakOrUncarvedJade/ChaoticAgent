export interface GapRowView {
  date: string;
  shift_id: string;
  demand: number;
  assigned: number;
  gap: number;
}

export interface CandidateView {
  employee_id: string;
  employee_no: string;
  employee_name: string;
}

export function gapRows<T extends GapRowView>(items: readonly T[]): T[] {
  return items
    .filter((item) => item.gap > 0)
    .sort(
      (left, right) =>
        left.date.localeCompare(right.date) ||
        left.shift_id.localeCompare(right.shift_id),
    );
}

export function candidateLabel(candidate: CandidateView): string {
  const name = candidate.employee_name || candidate.employee_no || candidate.employee_id;
  if (candidate.employee_name && candidate.employee_no) {
    return `${candidate.employee_name}（${candidate.employee_no}）`;
  }
  return name;
}

export function gapEmptyText(basis: string, items: readonly GapRowView[]): string {
  if (basis === "interval_demand") {
    return "该版本按时间片排班，暂不支持班次级缺口";
  }
  if (!items.some((item) => item.gap > 0)) return "当前版本没有缺口";
  return "";
}
