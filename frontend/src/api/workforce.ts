import { notifyUnauthorized } from "./client";

const BASE = import.meta.env.VITE_WORKFORCE_API_BASE ?? "/workforce-api";

export class WorkforceApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "WorkforceApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    if (resp.status === 401) notifyUnauthorized();
    const body = await resp.json().catch(() => null);
    const message =
      typeof body?.detail === "string" ? body.detail : `请求失败 ${resp.status}`;
    throw new WorkforceApiError(resp.status, message);
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export interface WorkforceProfile {
  role: "admin" | "manager" | "employee";
  teams: { id: string; name: string }[];
  employee_id: string | null;
}

export function fetchProfile() {
  return request<WorkforceProfile>("/me/profile");
}

export interface Team {
  id: string;
  name: string;
  description: string;
  timezone: string;
  active: boolean;
  managers: string[];
  employee_count: number;
}

export function listTeams() {
  return request<{ items: Team[] }>("/teams");
}

export function createTeam(body: { name: string; description?: string }) {
  return request<Team>("/teams", { method: "POST", body: JSON.stringify(body) });
}

export function setManagers(teamId: string, userIds: string[]) {
  return request<Team>(`/teams/${teamId}/managers`, {
    method: "PUT",
    body: JSON.stringify({ user_ids: userIds }),
  });
}

export interface Employee {
  id: string;
  user_id: string | null;
  team_id: string;
  employee_no: string;
  display_name: string;
  skills: string[];
  attributes: Record<string, string>;
  hourly_cost: number;
  max_weekly_hours: number;
  active: boolean;
}

export function listEmployees(teamId: string) {
  return request<{ items: Employee[] }>(`/employees?team_id=${encodeURIComponent(teamId)}`);
}

export function createEmployee(body: {
  team_id: string;
  employee_no: string;
  display_name: string;
  skills: string[];
  attributes: Record<string, string>;
  hourly_cost: number;
  max_weekly_hours: number;
}) {
  return request<Employee>("/employees", { method: "POST", body: JSON.stringify(body) });
}

export function inviteEmployee(id: string) {
  return request<{ user_id: string; username: string; temporary_password: string }>(
    `/employees/${id}/invite`,
    { method: "POST" },
  );
}

export interface Availability {
  id: string;
  employee_id: string;
  start_date: string;
  end_date: string;
  start_time: string | null;
  end_time: string | null;
  kind: "unavailable" | "preferred";
  note: string;
  status: string;
}

export function listAvailability(employeeId: string, start: string, end: string) {
  return request<{ items: Availability[] }>(
    `/availability?employee_id=${encodeURIComponent(employeeId)}&start=${start}&end=${end}`,
  );
}

export function createAvailability(body: {
  employee_id: string;
  start_date: string;
  end_date: string;
  start_time?: string;
  end_time?: string;
  kind: "unavailable" | "preferred";
  note?: string;
}) {
  return request<Availability>("/availability", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface Publication {
  id: string;
  version: number;
  period_start: string;
  days: number;
}

export interface MySchedule {
  publication: Publication | null;
  assignments: {
    id: string;
    date: string;
    shift_id: string;
    start_time: string;
    end_time: string;
  }[];
  confirmation: { status: string; reason: string } | null;
}

export function mySchedule() {
  return request<MySchedule>("/me/schedule");
}

export function respondConfirmation(publicationId: string, action: "confirm" | "decline", reason = "") {
  return request<{ status: string }>(
    `/publications/${publicationId}/confirmations`,
    { method: "POST", body: JSON.stringify({ action, reason }) },
  );
}
