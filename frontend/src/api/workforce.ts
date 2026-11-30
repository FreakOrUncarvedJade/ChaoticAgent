import { notifyUnauthorized } from "./client";

const BASE = import.meta.env.VITE_WORKFORCE_API_BASE ?? "/workforce-api";

export interface Violation {
  code: string;
  message: string;
}

export class WorkforceApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public violations: Violation[] = [],
  ) {
    super(message);
    this.name = "WorkforceApiError";
  }
}

const WORKFORCE_ERROR_MESSAGES: Record<string, string> = {
  employee_no_exists: "工号已存在",
  team_name_exists: "团队名称已存在",
  availability_overlap: "该员工在该日期已有可用性记录",
  account_exists: "该员工已开通账号",
  not_found: "资源不存在或无权访问",
  invalid_time: "时间格式或时段无效",
  employee_not_in_team: "员工不属于该团队",
  empty_schedule: "班表为空，无法发布",
  decline_reason_required: "拒绝原因至少 4 个字",
  password_change_required: "请先修改初始密码",
  publication_superseded: "该版本已被替换，无法提醒",
  forbidden: "无权进行该操作",
  invalid_shift_time: "班次时间数据异常，请检查该版本排班",
  leave_reason_required: "请假原因至少 2 个字",
  invalid_date_range: "开始日期不能晚于结束日期",
  leave_in_past: "不能为过去的日期请假",
  leave_overlap: "该时间段已有未结束的请假申请",
  leave_already_decided: "该申请已处理，请刷新",
  leave_expired: "请假日期已过去，无法批准",
  decision_note_required: "拒绝理由至少 2 个字",
  leave_decision_conflict: "申请已被处理，请刷新后重试",
  invalid_publication_payload: "班表数据异常，无法生成新版本",
  invalid_swap_payload: "换班信息不完整，请检查班次选择",
  swap_rule_violation: "换班不符合规则，请查看具体原因",
  swap_already_decided: "该申请已被处理，请刷新",
  swap_stale: "班表已变化，请刷新后重试",
  swap_conflict: "有人同时处理了该换班，请刷新",
  not_eligible: "该员工不符合补位条件",
  gap_filled: "缺口已被补上，请刷新",
  assistant_upstream_error: "AI 服务暂时不可用，请稍后重试",
  kb_upstream_error: "知识库服务暂时不可用，请稍后重试",
  kb_not_configured: "知识库未配置，请联系管理员",
  assistant_rate_limited: "操作过于频繁，请稍后再试",
};

const WORKFORCE_VALIDATION_MESSAGE = "输入有误，请检查表单";
const WORKFORCE_FALLBACK_MESSAGE = "操作失败，请稍后重试";

export function humanizeWorkforceError(detail: unknown): string {
  if (typeof detail === "string") {
    return WORKFORCE_ERROR_MESSAGES[detail] ?? WORKFORCE_FALLBACK_MESSAGE;
  }
  if (Array.isArray(detail)) return WORKFORCE_VALIDATION_MESSAGE;
  if (detail && typeof detail === "object") {
    const { code, message } = detail as { code?: unknown; message?: unknown };
    if (typeof code === "string") {
      return (
        WORKFORCE_ERROR_MESSAGES[code] ??
        (typeof message === "string" && message.trim() ? message : WORKFORCE_FALLBACK_MESSAGE)
      );
    }
  }
  return WORKFORCE_FALLBACK_MESSAGE;
}

function detailViolations(detail: unknown): Violation[] {
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return [];
  const raw = (detail as { violations?: unknown }).violations;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is Violation =>
      !!item &&
      typeof item === "object" &&
      typeof (item as Violation).code === "string" &&
      typeof (item as Violation).message === "string",
  );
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
    // FastAPI HTTPException wraps the code in ``detail``; SsaError returns
    // ``{code, message, details}`` at the top level. Accept both shapes.
    const detail = body?.detail ?? body;
    throw new WorkforceApiError(
      resp.status,
      humanizeWorkforceError(detail),
      detailViolations(detail),
    );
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
  auto_schedule_enabled: boolean;
  schedule_lead_days: number;
  managers: string[];
  employee_count: number;
}

export function listTeams() {
  return request<{ items: Team[] }>("/teams");
}

export function updateTeam(
  teamId: string,
  body: Partial<
    Pick<
      Team,
      "name" | "description" | "timezone" | "active" | "auto_schedule_enabled" | "schedule_lead_days"
    >
  >,
) {
  return request<Team>(`/teams/${encodeURIComponent(teamId)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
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
  team_id: string;
  session_id: string;
  version: number;
  period_start: string;
  days: number;
  status: "published" | "superseded";
  published_at: string | null;
}

export interface PublicationDetail extends Publication {
  assignments: {
    id: string;
    employee_id: string;
    employee_no: string;
    employee_name: string;
    date: string;
    shift_id: string;
    start_time: string;
    end_time: string;
  }[];
  confirmations: {
    employee_id: string;
    employee_name: string;
    status: "pending" | "confirmed" | "declined";
    reason: string;
    responded_at: string | null;
  }[];
}

export function listPublications(teamId: string) {
  return request<{ items: Publication[] }>(
    `/publications?team_id=${encodeURIComponent(teamId)}`,
  );
}

export function getPublication(publicationId: string) {
  return request<PublicationDetail>(`/publications/${encodeURIComponent(publicationId)}`);
}

export interface PublicationAnalytics {
  publication: {
    id: string;
    version: number;
    period_start: string;
    days: number;
    status: string;
  };
  cost: {
    total: number;
    hours: number;
    by_employee: {
      employee_id: string;
      employee_no: string;
      employee_name: string;
      hours: number;
      hourly_cost: number;
      cost: number;
    }[];
    by_date: { date: string; hours: number; cost: number }[];
    by_shift: { shift_id: string; hours: number; cost: number }[];
    missing_hourly_cost: {
      employee_id: string;
      employee_no: string;
      employee_name: string;
    }[];
  };
  coverage: {
    basis: "shift_demand" | "interval_demand";
    items: {
      date: string;
      shift_id: string;
      demand: number;
      assigned: number;
      gap: number;
    }[];
    total_gap: number;
    unconfigured_shifts: string[];
    overtime_warnings: {
      employee_id: string;
      employee_no: string;
      employee_name: string;
      week_start: string;
      hours: number;
      max_weekly_hours: number;
    }[];
  };
  fairness: {
    total_hours: number;
    gini_hours: number;
    gini_night: number;
    gini_weekend: number;
    by_employee: {
      employee_id: string;
      employee_no: string;
      employee_name: string;
      hours: number;
      shifts: number;
      night_shifts: number;
      weekend_shifts: number;
    }[];
  };
  previous: {
    publication_id: string;
    version: number;
    cost_delta: number;
    hours_delta: number;
    total_gap_delta: number;
  } | null;
}

export function getPublicationAnalytics(publicationId: string) {
  return request<PublicationAnalytics>(
    `/publications/${encodeURIComponent(publicationId)}/analytics`,
  );
}

export async function downloadPublicationCsv(publicationId: string): Promise<Blob> {
  const resp = await fetch(
    `${BASE}/publications/${encodeURIComponent(publicationId)}/export.csv`,
    { credentials: "include" },
  );
  if (!resp.ok) {
    if (resp.status === 401) notifyUnauthorized();
    const body = await resp.json().catch(() => null);
    throw new WorkforceApiError(resp.status, humanizeWorkforceError(body?.detail ?? body));
  }
  return resp.blob();
}

export interface NotificationItem {
  id: string;
  type: string;
  title: string;
  body: string;
  link: string;
  read: boolean;
  created_at: string;
}

export function listNotifications() {
  return request<{ items: NotificationItem[]; unread: number }>("/notifications");
}

export function markNotificationRead(notificationId: string) {
  return request<{ id: string; read: boolean }>(
    `/notifications/${encodeURIComponent(notificationId)}/read`,
    { method: "POST" },
  );
}

export interface MySchedule {
  publication: Pick<Publication, "id" | "version" | "period_start" | "days"> | null;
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

export interface OperationsSummaryItem {
  team_id: string;
  team_name: string;
  publication: Pick<
    Publication,
    "id" | "version" | "period_start" | "days" | "status" | "published_at"
  > | null;
  counts: { pending: number; confirmed: number; declined: number; total: number };
  cost: { total: number; hours: number; missing_hourly_cost_count: number } | null;
  pending_leaves: number;
  pending_swaps: number;
}

export function getOperationsSummary() {
  return request<{ items: OperationsSummaryItem[] }>("/operations/summary");
}

export function sendReminders(publicationId: string, employeeIds?: string[]) {
  return request<{ reminded: number; skipped_no_account: number; message: string }>(
    `/publications/${encodeURIComponent(publicationId)}/reminders`,
    {
      method: "POST",
      body: JSON.stringify(employeeIds ? { employee_ids: employeeIds } : {}),
    },
  );
}

export function myCalendarUrl() {
  return request<{ url: string }>("/me/calendar");
}

export function resetCalendarToken(employeeId: string) {
  return request<{ url: string }>(
    `/employees/${encodeURIComponent(employeeId)}/calendar-token/reset`,
    { method: "POST" },
  );
}

export interface LeaveImpact {
  publications: {
    publication_id: string;
    version: number;
    assignments: {
      date: string;
      shift_id: string;
      start_time: string;
      end_time: string;
    }[];
  }[];
  assignment_count: number;
}

export interface LeaveRequestItem {
  id: string;
  employee_id: string;
  employee_no: string;
  employee_name: string;
  team_id: string;
  start_date: string;
  end_date: string;
  reason: string;
  status: "pending" | "approved" | "rejected";
  decision_note: string;
  decided_by: string;
  decided_at: string | null;
  created_at: string | null;
  impact?: LeaveImpact;
}

export function submitLeaveRequest(body: {
  start_date: string;
  end_date: string;
  reason: string;
}) {
  return request<LeaveRequestItem>("/me/leave-requests", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function myLeaveRequests() {
  return request<{ items: LeaveRequestItem[] }>("/me/leave-requests");
}

export function listLeaveRequests(teamId: string, status?: string) {
  const suffix = status ? `&status=${encodeURIComponent(status)}` : "";
  return request<{ items: LeaveRequestItem[] }>(
    `/leave-requests?team_id=${encodeURIComponent(teamId)}${suffix}`,
  );
}

export interface LeaveDecisionResult {
  id: string;
  status: string;
  decision_note?: string;
  availability_id?: string;
  revisions: { publication_id: string; version: number; removed_assignments: number }[];
}

export function decideLeaveRequest(
  requestId: string,
  action: "approve" | "reject",
  note = "",
) {
  return request<LeaveDecisionResult>(
    `/leave-requests/${encodeURIComponent(requestId)}/decision`,
    { method: "POST", body: JSON.stringify({ action, note }) },
  );
}

export interface Teammate {
  employee_id: string;
  employee_no: string;
  display_name: string;
  assignments: {
    date: string;
    shift_id: string;
    start_time: string;
    end_time: string;
  }[];
}

export function listTeammates() {
  return request<{ publication_id: string | null; items: Teammate[] }>("/me/teammates");
}

export interface SwapEmployeeRef {
  employee_id: string;
  employee_no: string;
  employee_name: string;
}

export interface SwapRequestItem {
  id: string;
  team_id: string;
  publication_id: string;
  kind: "swap" | "giveaway";
  status: "pending_target" | "pending_manager" | "approved" | "rejected" | "cancelled";
  requester: SwapEmployeeRef;
  target: SwapEmployeeRef;
  date: string;
  shift_id: string;
  target_date: string | null;
  target_shift_id: string | null;
  reason: string;
  target_note: string;
  approver_note: string;
  created_at: string | null;
  validation?: Violation[];
}

export interface SwapDecisionResult extends Omit<SwapRequestItem, "status"> {
  status: string;
  version?: number;
}

export function submitSwapRequest(body: {
  publication_id: string;
  kind: "swap" | "giveaway";
  target_employee_id: string;
  date: string;
  shift_id: string;
  target_date?: string;
  target_shift_id?: string;
  reason?: string;
}) {
  return request<SwapDecisionResult>("/me/swap-requests", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function mySwapRequests() {
  return request<{ items: SwapRequestItem[] }>("/me/swap-requests");
}

export function decideSwapTarget(
  requestId: string,
  action: "accept" | "reject",
  note = "",
) {
  return request<SwapDecisionResult>(
    `/swap-requests/${encodeURIComponent(requestId)}/target-decision`,
    { method: "POST", body: JSON.stringify({ action, note }) },
  );
}

export function cancelSwapRequest(requestId: string) {
  return request<SwapDecisionResult>(
    `/me/swap-requests/${encodeURIComponent(requestId)}/cancel`,
    { method: "POST" },
  );
}

export function listSwapRequests(teamId: string, status?: string) {
  const suffix = status ? `&status=${encodeURIComponent(status)}` : "";
  return request<{ items: SwapRequestItem[] }>(
    `/swap-requests?team_id=${encodeURIComponent(teamId)}${suffix}`,
  );
}

export function decideSwapRequest(
  requestId: string,
  action: "approve" | "reject",
  note = "",
) {
  return request<SwapDecisionResult>(
    `/swap-requests/${encodeURIComponent(requestId)}/decision`,
    { method: "POST", body: JSON.stringify({ action, note }) },
  );
}

export interface GapItem {
  date: string;
  shift_id: string;
  demand: number;
  assigned: number;
  gap: number;
  start_time: string;
  end_time: string;
  required_skills: string[];
}

export interface GapCandidate {
  employee_id: string;
  employee_no: string;
  employee_name: string;
  weekly_hours: number;
  hours_after: number;
  cost_delta: number;
}

export interface GapExcluded {
  employee_id: string;
  employee_no: string;
  employee_name: string;
  reason: string;
}

export interface GapList {
  publication: { id: string; version: number };
  basis: string;
  items: GapItem[];
}

export function getPublicationGaps(publicationId: string) {
  return request<GapList>(
    `/publications/${encodeURIComponent(publicationId)}/gaps`,
  );
}

export function getGapCandidates(publicationId: string, date: string, shiftId: string) {
  return request<{ items: GapCandidate[]; excluded: GapExcluded[] }>(
    `/publications/${encodeURIComponent(publicationId)}/gaps/candidates` +
      `?date=${encodeURIComponent(date)}&shift_id=${encodeURIComponent(shiftId)}`,
  );
}

export function fillGap(
  publicationId: string,
  body: { date: string; shift_id: string; employee_id: string },
) {
  return request<{
    publication_id: string;
    version: number;
    date: string;
    shift_id: string;
    employee_id: string;
  }>(`/publications/${encodeURIComponent(publicationId)}/gaps/fill`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface AssistantMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantToolCall {
  name: string;
  ok: boolean;
  summary: string;
}

export interface AssistantCitation {
  chunk_id: string;
  content: string;
  source: string;
  heading: string;
  score: number;
  rerank_score?: number;
}

export interface AssistantChatResponse {
  reply: string;
  tool_calls: AssistantToolCall[];
  citations: AssistantCitation[];
  citations_valid: boolean;
  model: string;
  prompt_version: string;
  degraded: boolean;
}

export interface DailyBriefNarrative {
  title: string;
  summary: string;
  highlights: string[];
  risks: string[];
  actions: string[];
  citation_ids: string[];
}

export interface BriefResponse {
  facts: Record<string, unknown>;
  narrative: DailyBriefNarrative;
  degraded: boolean;
  citations_valid: boolean;
}

export interface HandoverNote {
  summary: string;
  key_events: string[];
  pending_items: string[];
  next_shift_notes: string[];
  checklist: string[];
}

export interface HandoverResponse {
  content: HandoverNote;
  facts: Record<string, unknown>;
  degraded?: boolean;
  citations_valid: boolean;
}

export interface NoticeResponse {
  title: string;
  body: string;
  recipients: { employee_id: string; display_name: string }[];
  degraded: boolean;
  citations_valid: boolean;
}

export interface ShiftNote {
  id: string;
  team_id: string;
  kind: "handover" | "brief";
  note_date: string;
  shift_id: string | null;
  content: Record<string, unknown>;
  status: string;
  author_user_id: string;
  created_at: string;
}

export function assistantChat(teamId: string, messages: AssistantMessage[]) {
  return request<AssistantChatResponse>("/assistant/chat", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, messages }),
  });
}

export function assistantBrief(teamId: string, date: string) {
  return request<BriefResponse>("/assistant/brief", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, date }),
  });
}

export function assistantHandover(teamId: string, date: string, shiftId: string | null, freeText: string) {
  return request<HandoverResponse>("/assistant/handover/draft", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, date, shift_id: shiftId, free_text: freeText }),
  });
}

export function assistantNotice(teamId: string) {
  return request<NoticeResponse>("/assistant/notice/draft", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, tone: "concise" }),
  });
}

export function saveAssistantNote(payload: {
  team_id: string;
  kind: "handover" | "brief";
  note_date: string;
  shift_id?: string | null;
  content: Record<string, unknown>;
  status?: "draft" | "final";
}) {
  return request<ShiftNote>("/assistant/notes", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listAssistantNotes(teamId: string, kind?: "handover" | "brief") {
  const suffix = kind ? `&kind=${kind}` : "";
  return request<{ items: ShiftNote[] }>(`/assistant/notes?team_id=${teamId}${suffix}`);
}
