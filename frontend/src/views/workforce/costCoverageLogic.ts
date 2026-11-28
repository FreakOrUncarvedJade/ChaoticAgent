export interface CostDeltaView {
  cost_delta: number;
}

export interface GapView {
  gap: number;
}

export interface AnalyticsCostView {
  missing_hourly_cost: { employee_name: string; employee_no: string }[];
}

export interface AnalyticsCoverageView {
  basis: "shift_demand" | "interval_demand";
  unconfigured_shifts: string[];
  overtime_warnings: {
    employee_name: string;
    employee_no: string;
    week_start: string;
    hours: number;
    max_weekly_hours: number;
  }[];
}

export interface SummaryCostView {
  total: number;
  hours: number;
  missing_hourly_cost_count: number;
}

export function formatCost(value: number): string {
  return value.toFixed(2);
}

export function costDeltaText(previous: CostDeltaView | null): string {
  if (!previous) return "首个版本";
  if (previous.cost_delta === 0) return "与上一版本持平";
  const sign = previous.cost_delta > 0 ? "+" : "-";
  return `较上一版本 ${sign}${Math.abs(previous.cost_delta).toFixed(2)}`;
}

export function gapText(items: readonly GapView[]): string {
  const total = items.reduce((sum, item) => sum + Math.max(0, item.gap), 0);
  return total === 0 ? "无缺口" : `缺口 ${total} 人班`;
}

export function analyticsHints(
  cost: AnalyticsCostView,
  coverage: AnalyticsCoverageView,
): string[] {
  const hints: string[] = [];
  if (coverage.basis === "interval_demand") {
    hints.push("该班表按时间片需求排班，不提供班次级缺口");
  }
  if (cost.missing_hourly_cost.length > 0) {
    hints.push(`未配置时薪 ${cost.missing_hourly_cost.length} 人，未计入合计`);
  }
  if (coverage.unconfigured_shifts.length > 0) {
    hints.push(`需求声明不可用：${coverage.unconfigured_shifts.join("、")}`);
  }
  for (const warning of coverage.overtime_warnings) {
    hints.push(
      `${warning.employee_name || warning.employee_no} 在 ${warning.week_start} 当周 ` +
        `${warning.hours}h 超过上限 ${warning.max_weekly_hours}h`,
    );
  }
  return hints;
}

export function summaryCostText(cost: SummaryCostView | null): string {
  if (!cost) return "";
  const base = `本期成本 ${formatCost(cost.total)} · ${cost.hours}h`;
  if (cost.missing_hourly_cost_count <= 0) return base;
  return `${base} · ${cost.missing_hourly_cost_count} 人未配置时薪`;
}
