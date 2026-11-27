import type {
  ConstraintSetting,
  Employee,
  Horizon,
  ScheduleProblemPayload,
  Shift,
} from "../types";

export interface TemplateForm {
  horizon: Horizon;
  shifts: Shift[];
  employees: Employee[];
  constraints: ConstraintSetting[];
}

export function clonePayload(payload: ScheduleProblemPayload): ScheduleProblemPayload {
  return JSON.parse(JSON.stringify(payload)) as ScheduleProblemPayload;
}

export function formFromPayload(payload: ScheduleProblemPayload): TemplateForm {
  return {
    horizon: { ...payload.horizon },
    shifts: payload.shifts.map((shift) => ({ ...shift })),
    employees: payload.employees.map((employee) => ({ ...employee })),
    constraints: payload.constraints.map((constraint) => ({
      ...constraint,
      params: { ...constraint.params },
    })),
  };
}

/** Merge form-edited fields into the raw payload, keeping advanced fields untouched. */
export function mergeFormIntoRaw(
  raw: ScheduleProblemPayload,
  form: TemplateForm,
  name: string,
): ScheduleProblemPayload {
  const rawEmployees = new Map(raw.employees.map((employee) => [employee.id, employee]));
  const employees = form.employees.map((employee) => {
    const base = rawEmployees.get(employee.id);
    const preferences = { ...(base?.preferences ?? {}), ...(employee.preferences ?? {}) };
    return { ...base, ...employee, preferences };
  });
  return {
    ...raw,
    template: name,
    horizon: { ...form.horizon },
    shifts: form.shifts.map((shift) => ({ ...shift })),
    employees,
    constraints: form.constraints.map((constraint) => ({
      ...constraint,
      params: { ...constraint.params },
    })),
  };
}

const TIME_PATTERN = /^([01]\d|2[0-3]):([0-5]\d)$/;
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

function checkTime(value: string, label: string): string | null {
  if (!TIME_PATTERN.test(value)) return `${label}必须为 HH:MM 格式`;
  const [hour, minute] = value.split(":").map(Number);
  if ((hour * 60 + minute) % 30 !== 0) return `${label}必须对齐 30 分钟网格（:00/:30）`;
  return null;
}

export function validatePayload(payload: ScheduleProblemPayload): string | null {
  if (!DATE_PATTERN.test(payload.horizon.start)) return "排班开始日期必须为 YYYY-MM-DD";
  if (Number.isNaN(Date.parse(`${payload.horizon.start}T00:00:00`))) return "排班开始日期不合法";
  if (!Number.isInteger(payload.horizon.days) || payload.horizon.days < 1 || payload.horizon.days > 56) {
    return "排班天数必须在 1..56 之间";
  }

  const shiftIds = new Set<string>();
  for (const shift of payload.shifts) {
    if (!shift.id.trim()) return "班次 id 不能为空";
    if (shiftIds.has(shift.id)) return `班次 id 重复：${shift.id}`;
    shiftIds.add(shift.id);
    const timeError = checkTime(shift.start, "班次开始时间") ?? checkTime(shift.end, "班次结束时间");
    if (timeError) return timeError;
    if (shift.start === shift.end) return `班次 ${shift.id} 的开始时间不能等于结束时间`;
    if ((shift.demand ?? 0) < 0) return `班次 ${shift.id} 的需求人数不能为负`;
  }

  const employeeIds = new Set<string>();
  for (const employee of payload.employees) {
    if (!employee.id.trim()) return "员工 id 不能为空";
    if (employeeIds.has(employee.id)) return `员工 id 重复：${employee.id}`;
    employeeIds.add(employee.id);
    if ((employee.max_weekly_hours ?? 0) < 0) return `员工 ${employee.id} 的周工时上限不能为负`;
  }

  return null;
}

export function parsePayloadJson(text: string): ScheduleProblemPayload {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch (error) {
    throw new Error(`JSON 解析失败：${error instanceof Error ? error.message : String(error)}`);
  }
  if (!value || typeof value !== "object") throw new Error("JSON 顶层必须是对象");
  const payload = value as Partial<ScheduleProblemPayload>;
  if (!payload.horizon || !Array.isArray(payload.shifts) || !Array.isArray(payload.employees)) {
    throw new Error("JSON 必须包含 horizon、shifts、employees");
  }
  if (!Array.isArray(payload.constraints)) {
    throw new Error("JSON 必须包含 constraints 数组");
  }
  return {
    version: payload.version ?? "1.0",
    template: payload.template ?? "custom",
    ...payload,
    shifts: payload.shifts.map((shift) => ({ ...shift, requirements: shift.requirements ?? {} })),
    employees: payload.employees.map((employee) => ({
      ...employee,
      attributes: employee.attributes ?? {},
    })),
  } as ScheduleProblemPayload;
}

export function nextCopyName(base: string, existing: string[]): string {
  const taken = new Set(existing.map((name) => name.trim().toLowerCase()));
  let candidate = `${base} 副本`;
  let index = 2;
  while (taken.has(candidate.toLowerCase())) {
    candidate = `${base} 副本 ${index}`;
    index += 1;
  }
  return candidate;
}

export function splitList(value: string): string[] {
  return value
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}
