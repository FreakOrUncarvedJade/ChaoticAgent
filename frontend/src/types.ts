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
}

export interface Employee {
  id: string;
  skills?: string[];
  hourly_cost?: number;
  max_weekly_hours?: number;
  min_weekly_hours?: number;
  unavailable?: string[];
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

export interface SessionDetail {
  session_id: string;
  stage: string;
  status: string | null;
  pending_gate: PendingGate | null;
  solution: SolveResult | null;
  explanation: Explanation | null;
  error: { code: string; message: string; details?: Record<string, unknown> } | null;
  audit_versions: Array<{ version: number; kind: string; actor: string; created_at: string }>;
}
