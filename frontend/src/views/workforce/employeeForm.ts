export interface EmployeeFormState {
  employee_no: string;
  display_name: string;
  skills: string;
  attributes: string;
  hourly_cost: number | string;
  max_weekly_hours: number | string;
}

export function toEmployeePayload(form: EmployeeFormState, teamId: string) {
  return {
    team_id: teamId,
    employee_no: form.employee_no.trim(),
    display_name: form.display_name.trim(),
    skills: form.skills
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean),
    attributes: Object.fromEntries(
      form.attributes
        .split(",")
        .map((pair) => pair.split("=").map((s) => s.trim()))
        .filter((pair) => pair.length === 2),
    ),
    hourly_cost: Number(form.hourly_cost),
    max_weekly_hours: Number(form.max_weekly_hours),
  };
}
