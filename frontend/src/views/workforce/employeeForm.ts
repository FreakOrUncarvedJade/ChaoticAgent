export interface EmployeeFormState {
  employee_no: string;
  display_name: string;
  skills: string;
  attributes: string;
  hourly_cost: number | string;
  max_weekly_hours: number | string;
}

const LIST_SEPARATOR = /[,，]/;

function toFiniteNumber(value: number | string): number {
  if (typeof value === "string" && value.trim() === "") return Number.NaN;
  return Number(value);
}

export function validateEmployeeForm(form: EmployeeFormState): string | null {
  if (!form.employee_no.trim()) return "工号不能为空";
  if (!form.display_name.trim()) return "姓名不能为空";
  const hourlyCost = toFiniteNumber(form.hourly_cost);
  if (!Number.isFinite(hourlyCost) || hourlyCost < 0) {
    return "时薪必须为不小于 0 的数字";
  }
  const maxWeeklyHours = toFiniteNumber(form.max_weekly_hours);
  if (!Number.isFinite(maxWeeklyHours) || maxWeeklyHours <= 0) {
    return "周工时上限必须为大于 0 的数字";
  }
  return null;
}

export function toEmployeePayload(form: EmployeeFormState, teamId: string) {
  return {
    team_id: teamId,
    employee_no: form.employee_no.trim(),
    display_name: form.display_name.trim(),
    skills: form.skills
      .split(LIST_SEPARATOR)
      .map((s) => s.trim())
      .filter(Boolean),
    attributes: Object.fromEntries(
      form.attributes
        .split(LIST_SEPARATOR)
        .map((pair) => pair.split("=").map((s) => s.trim()))
        .filter((pair) => pair.length === 2),
    ),
    hourly_cost: Number(form.hourly_cost),
    max_weekly_hours: Number(form.max_weekly_hours),
  };
}
