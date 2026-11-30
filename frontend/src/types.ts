export interface Assignment {
  employee_id: string;
  date: string;
  shift_id: string;
}

export interface Shift {
  id: string;
  start: string;
  end: string;
  demand?: number;
  required_skills?: string[];
  requirements: Record<string, string>;
  demand_by_weekday?: Record<number, number> | null;
}

export interface Employee {
  id: string;
  skills?: string[];
  attributes: Record<string, string>;
  hourly_cost?: number;
  max_weekly_hours?: number;
  min_weekly_hours?: number;
  unavailable?: string[];
  preferences?: { avoid_shifts?: string[] } & Record<string, unknown>;
}

export interface Horizon {
  start: string;
  days: number;
}

export interface ConstraintSetting {
  type: string;
  level: "hard" | "soft";
  weight: number;
  params: Record<string, unknown>;
}

export interface ScheduleProblemPayload {
  version: string;
  template: string;
  horizon: Horizon;
  shifts: Shift[];
  employees: Employee[];
  constraints: ConstraintSetting[];
  demand_intervals?: unknown[];
  prior_assignments?: unknown[];
}

export interface TemplateStats {
  shifts: number;
  employees: number;
  constraints: number;
  days: number;
  special: number;
}

export interface TemplateItem {
  id: string;
  name: string;
  source: "builtin" | "custom";
  read_only: boolean;
  stats: TemplateStats | null;
  updated_at: string | null;
  created_by: string;
  invalid: boolean;
}

export interface TemplateDetail extends TemplateItem {
  payload: ScheduleProblemPayload;
}

export interface ValidationIssue {
  code: string;
  severity: "error" | "warning";
  message: string;
  constraint_index?: number | null;
}

export interface ValidationReport {
  ok: boolean;
  issues: ValidationIssue[];
  stats: Record<string, unknown>;
}

export interface ConstraintViolation {
  constraint_index: number;
  constraint_type: string;
  message: string;
  details: Record<string, unknown>;
}

export interface Explanation {
  summary: string;
  binding: string[];
  per_employee: Record<string, string>;
  cost: Record<string, number>;
  fairness: Record<string, unknown>;
  violations: string[];
  citations?: Record<string, string[]>;
}

export interface SolveResult {
  status: "optimal" | "feasible" | "infeasible" | "timeout" | "cancelled";
  assignments: Assignment[];
  objective: number;
  optimal: boolean;
  solve_time_s: number;
  metrics: Record<string, number | Record<string, number>>;
  violations: ConstraintViolation[];
  message: string;
}

export interface PendingGate {
  gate: "constraints" | "result";
  problem?: {
    horizon: { start: string; days: number };
    constraints: Array<{ type: string; level: string; weight: number; params: Record<string, unknown> }>;
    shifts: Shift[];
    employees: Employee[];
  };
  validation?: ValidationReport;
  solution?: SolveResult;
  explanation?: Explanation;
  locks?: Assignment[];
}

export interface ScheduleEditChange {
  op: "move" | "swap" | "remove";
  employee_id: string;
  date: string;
  from_shift_id: string;
  to_employee_id?: string | null;
  to_date?: string | null;
  to_shift_id?: string | null;
}

export interface ScheduleEditViolation {
  constraint_index: number;
  constraint_type: string;
  message: string;
  details: Record<string, unknown>;
}

export interface ScheduleEditProposal {
  draft_id: string;
  reply: string;
  ops: unknown[];
  changes: ScheduleEditChange[];
  violations: ScheduleEditViolation[];
  errors: Array<{ op: string; message: string }>;
  preview: Assignment[];
}

export interface AssistantMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantQuestion {
  id: string;
  prompt: string;
  options: string[];
  allow_free_text: boolean;
}

export interface AssistantGap {
  field: string;
  label: string;
  blocking: boolean;
}

export interface AssistantResponse {
  reply: string;
  questions: AssistantQuestion[];
  draft: ScheduleProblemPayload | null;
  gaps: AssistantGap[];
  assumptions: string[];
  ready: boolean;
  validation: ValidationReport | null;
  assistant_version: string;
}

export interface FailureImpact {
  index: number;
  type: string;
  label: string;
  level: string;
  employee_ids: string[];
  dates: string[];
  suggestion: string;
}

export interface SessionDetail {
  session_id: string;
  team_id: string | null;
  stage: string;
  status: string | null;
  pending_gate: PendingGate | null;
  solution: SolveResult | null;
  explanation: Explanation | null;
  error: { code: string; message: string; details?: Record<string, unknown> } | null;
  audit_versions: Array<{ version: number; kind: string; actor: string; created_at: string }>;
}
