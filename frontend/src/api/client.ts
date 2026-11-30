import type {
  Assignment,
  AssistantResponse,
  ScheduleEditProposal,
  ScheduleProblemPayload,
  SessionDetail,
  TemplateDetail,
  TemplateItem,
  ValidationReport,
} from "../types";

const BASE = import.meta.env.VITE_API_BASE ?? "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function onUnauthorized(handler: () => void): void {
  unauthorizedHandler = handler;
}

export function notifyUnauthorized(): void {
  unauthorizedHandler?.();
}

interface ErrorBody {
  detail?: unknown;
  message?: string;
}

function errorMessage(body: ErrorBody | null, status: number): string {
  if (body) {
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return "请求参数校验失败";
    if (typeof body.message === "string") return body.message;
  }
  return `请求失败 ${status}`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    const body = (await resp.json().catch(() => null)) as ErrorBody | null;
    if (resp.status === 401 && !path.startsWith("/v1/auth/login")) notifyUnauthorized();
    throw new ApiError(resp.status, errorMessage(body, resp.status));
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export function startSession(body: {
  requirement_text: string;
  scenario_id?: string;
  template?: string;
  template_id?: string;
  problem?: ScheduleProblemPayload;
  problem_confirmed?: boolean;
  team_id?: string;
}) {
  return request<{ session_id: string; job_id: string }>("/v1/sessions", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function getSession(id: string) {
  return request<SessionDetail>(`/v1/sessions/${id}`);
}

export interface ScorecardItem {
  label: string;
  score: number;
  value: number;
  detail: string;
}

export interface Scorecard {
  status: string;
  overall: number;
  grade: string;
  review_required: boolean;
  items: {
    coverage: ScorecardItem;
    hard_constraints: ScorecardItem;
    fairness: ScorecardItem;
  };
  metrics: {
    cost: number;
    total_hours: number;
    coverage_shortfall: number;
    hard_violations: number;
    gini_hours: number;
    gini_night: number;
    night_shifts: number;
    weekend_shifts: number;
  };
}

export function getScorecard(id: string) {
  return request<Scorecard>(`/v1/sessions/${id}/scorecard`);
}

export function proposeScheduleEdit(id: string, instruction: string) {
  return request<ScheduleEditProposal>(`/v1/sessions/${id}/edits`, {
    method: "POST",
    body: JSON.stringify({ instruction }),
  });
}

export function confirmScheduleEdit(id: string, draftId: string) {
  return request<{ status: string }>(`/v1/sessions/${id}/edits/${draftId}/confirm`, {
    method: "POST",
  });
}

export function discardScheduleEdit(id: string, draftId: string) {
  return request<{ status: string }>(`/v1/sessions/${id}/edits/${draftId}/discard`, {
    method: "POST",
  });
}

export function submitReview(
  id: string,
  body: { review_id: string; gate: string; decision: "approve" | "reject"; comment?: string; locks?: Assignment[] },
) {
  return request<{ job_id: string; duplicate: boolean }>(`/v1/sessions/${id}/reviews`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function cancelSession(id: string) {
  return request<{ cancelled: boolean }>(`/v1/sessions/${id}/cancel`, { method: "POST" });
}

export function publishSession(id: string) {
  return request<{ publication_id: string; version: number }>(`/v1/sessions/${id}/publish`, {
    method: "POST",
  });
}

export interface AuditDiff {
  from: number;
  to: number;
  changed_keys: string[];
  changes: Record<string, { from: unknown; to: unknown }>;
}

export function getAuditDiff(id: string, a: number, b: number) {
  return request<AuditDiff>(`/v1/sessions/${id}/audit/${a}/diff/${b}`);
}

export interface AuditOverviewSummary {
  versions: number;
  reviews: number;
  approved: number;
  rejected: number;
  auto_runs: number;
  auto_failed: number;
  published_periods: number;
}

export interface AuditVersionRow {
  session_id: string;
  version: number;
  kind: string;
  actor: string;
  created_at: string;
}

export interface AuditReviewRow {
  session_id: string;
  gate: string;
  decision: string;
  comment: string | null;
  actor: string;
  created_at: string;
}

export interface AuditAutoRunRow {
  session_id: string | null;
  team_id: string;
  period_start: string;
  days: number;
  status: string;
  message: string | null;
  created_at: string;
}

export interface AuditOverview {
  summary: AuditOverviewSummary;
  versions: AuditVersionRow[];
  reviews: AuditReviewRow[];
  auto_runs: AuditAutoRunRow[];
}

export function getAuditOverview(limit = 20) {
  return request<AuditOverview>(`/v1/audit/overview?limit=${limit}`);
}

export function subscribeEvents(
  id: string,
  onEvent: (payload: { stage: string; status: string | null; progress: number; message: string | null }) => void,
  onError?: () => void,
  onOpen?: () => void,
): () => void {
  const source = new EventSource(`${BASE}/v1/sessions/${id}/events`);
  source.onmessage = (event) => onEvent(JSON.parse(event.data));
  if (onError) source.onerror = () => onError();
  if (onOpen) source.onopen = () => onOpen();
  return () => source.close();
}

export interface UserInfo {
  id: string;
  username: string;
  created_at: string | null;
  last_login_at: string | null;
  is_admin: boolean;
  must_change_password: boolean;
}

export interface LlmSettings {
  provider: "mock" | "dashscope" | "openai";
  base_url: string;
  model: string;
  api_key_masked: string;
  updated_at: string | null;
}

export interface LlmTestResult {
  ok: boolean;
  latency_ms: number;
  model: string;
  message: string;
}

export function login(body: { username: string; password: string }) {
  return request<void>("/v1/auth/login", { method: "POST", body: JSON.stringify(body) });
}

export function logout() {
  return request<void>("/v1/auth/logout", { method: "POST" });
}

export function fetchMe() {
  return request<UserInfo>("/v1/auth/me");
}

export function changePassword(body: { old_password: string; new_password: string }) {
  return request<void>("/v1/auth/password", { method: "POST", body: JSON.stringify(body) });
}

export function getLlmSettings() {
  return request<LlmSettings>("/v1/settings/llm");
}

export function saveLlmSettings(body: {
  provider: LlmSettings["provider"];
  base_url: string;
  model: string;
  api_key?: string;
}) {
  return request<LlmSettings>("/v1/settings/llm", { method: "PUT", body: JSON.stringify(body) });
}

export function testLlmSettings() {
  return request<LlmTestResult>("/v1/settings/llm/test", { method: "POST" });
}

export interface KbDocument {
  name: string;
  size_bytes: number;
  modified_at: string;
  chunks: number;
  indexed: boolean;
}

export interface KbStatus {
  corpus_version: string;
  semantic_available: boolean;
  rerank_available: boolean;
  chunks: number;
}

export interface KbDocumentList extends KbStatus {
  documents: KbDocument[];
}

export interface KbRebuildResult extends KbStatus {
  name?: string;
}

export type KbScope = "admin" | "employee";

function kbQuery(scope: KbScope): string {
  return scope === "employee" ? "?scope=employee" : "";
}

export function listKbDocuments(scope: KbScope = "admin") {
  return request<KbDocumentList>(`/v1/kb/documents${kbQuery(scope)}`);
}

export function uploadKbDocument(body: { name: string; content: string }, scope: KbScope = "admin") {
  return request<AuditSubmitResult>(`/v1/kb/documents${kbQuery(scope)}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function deleteKbDocument(name: string, scope: KbScope = "admin") {
  return request<KbRebuildResult>(
    `/v1/kb/documents/${encodeURIComponent(name)}${kbQuery(scope)}`,
    { method: "DELETE" },
  );
}

export function reindexKb(scope: KbScope = "admin") {
  return request<KbRebuildResult>(`/v1/kb/reindex${kbQuery(scope)}`, { method: "POST" });
}

export type AuditVerdict = "allowed" | "unrelated" | "rejected";
export type AuditAction = "allow" | "reject" | "archive";
export type AuditTaskStatus =
  | "pending"
  | "reading"
  | "retrieving"
  | "analyzing"
  | "verifying"
  | "baseline"
  | "summarizing"
  | "ingesting"
  | "pending_review"
  | "needs_review"
  | "ingested"
  | "rejected_final"
  | "archived"
  | "failed";

export interface AuditTask {
  audit_id: string;
  name: string;
  scope: KbScope;
  status: AuditTaskStatus;
  stage: string;
  progress: number;
  verdict: AuditVerdict | null;
  risk_score: number;
  budget_exceeded: boolean;
  summary: string;
  review_hint: string;
  token_usage: number;
  reviewed_by: string | null;
  review_action: AuditAction | null;
  created_at: string;
  finished_at: string | null;
}

export interface AuditFinding {
  dimension: string;
  severity: string;
  quote: string;
  reason: string;
  confidence: number;
  agent: string;
  verified_status: string;
  rationale: string;
}

export interface AuditBaselineCheck {
  rule_id: string;
  passed: boolean;
  detail: string;
}

export interface AuditEvidence {
  source: string;
  snippet: string;
  score: number;
}

export interface AuditTaskDetail extends AuditTask {
  baseline_version: number | null;
  dimension_scores: Record<string, number>;
  baseline_checks: AuditBaselineCheck[];
  evidence: AuditEvidence[];
  queries: string[];
  review_comment: string | null;
  reviewed_at: string | null;
  review_log: Array<{ action: string; comment: string; by: string; at: string }>;
  findings: AuditFinding[];
}

export interface AuditTaskList {
  items: AuditTask[];
  total: number;
}

export interface AuditSubmitResult {
  audit_id: string;
  status: AuditTaskStatus;
}

export interface AuditSensitivePattern {
  name: string;
  regex: string;
  severity: string;
}

export interface AuditBaseline {
  version: number;
  doc_classes: string[];
  required_elements: string[];
  blacklist_keywords: string[];
  blocked_topics: string[];
  sensitive_patterns: AuditSensitivePattern[];
}

export interface AuditBudget {
  used_today: number;
  doc_token_budget: number;
  daily_token_budget: number;
}

export interface AuditBudgetInput {
  doc_token_budget: number;
  daily_token_budget: number;
}

export function listAuditTasks(scope: KbScope = "admin", status?: string, limit = 50) {
  const params = new URLSearchParams({ scope, limit: String(limit) });
  if (status) params.set("status", status);
  return request<AuditTaskList>(`/v1/audit/tasks?${params.toString()}`);
}

export function getAuditTask(auditId: string) {
  return request<AuditTaskDetail>(`/v1/audit/tasks/${encodeURIComponent(auditId)}`);
}

export function getAuditSource(auditId: string) {
  return request<{ audit_id: string; name: string; content: string }>(
    `/v1/audit/tasks/${encodeURIComponent(auditId)}/source`,
  );
}

export function reviewAuditTask(auditId: string, action: AuditAction, comment = "") {
  return request<AuditTask>(`/v1/audit/tasks/${encodeURIComponent(auditId)}/review`, {
    method: "POST",
    body: JSON.stringify({ action, comment }),
  });
}

export function retryAuditTask(auditId: string) {
  return request<AuditTask>(`/v1/audit/tasks/${encodeURIComponent(auditId)}/retry`, {
    method: "POST",
  });
}

export function getAuditBaseline() {
  return request<AuditBaseline>("/v1/audit/baseline");
}

export function saveAuditBaseline(body: AuditBaseline) {
  return request<AuditBaseline>("/v1/audit/baseline", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function getAuditBudget() {
  return request<AuditBudget>("/v1/audit/budget");
}

export function saveAuditBudget(body: AuditBudgetInput) {
  return request<AuditBudget>("/v1/audit/budget", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function auditReportUrl(auditId: string, format: "md" | "json" = "md"): string {
  return `${BASE}/v1/audit/tasks/${encodeURIComponent(auditId)}/report?format=${format}`;
}

export interface RagQuota {
  enabled: boolean;
  daily_limit: number;
  used_today: number;
  remaining: number;
}

export interface RagTokens {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated: boolean;
}

export interface RagAnswerResponse {
  answer: string;
  citations: string[];
  tokens: RagTokens;
  quota: RagQuota;
}

export interface RagHistoryItem {
  id: string;
  question: string;
  answer: string;
  citations: string[];
  prompt_tokens: number;
  completion_tokens: number;
  estimated: boolean;
  created_at: string;
}

export interface RagSettings {
  enabled: boolean;
  daily_token_limit: number;
  updated_at: string | null;
}

export interface RagQuotaRow {
  user_id: string;
  username: string;
  daily_token_limit: number | null;
  effective_limit: number;
  used_today: number;
  remaining: number;
}

export interface RagQuotaList {
  daily_limit: number;
  items: RagQuotaRow[];
}

export interface RagUsageDay {
  date: string;
  requests: number;
  tokens: number;
}

export interface RagUsage {
  total_requests: number;
  total_tokens: number;
  days: RagUsageDay[];
}

export function askEmployeeQuestion(question: string) {
  return request<RagAnswerResponse>("/v1/rag/ask", {
    method: "POST",
    body: JSON.stringify({ question }),
  });
}

export function getRagQuota() {
  return request<RagQuota>("/v1/rag/quota");
}

export function getRagHistory(limit = 20) {
  return request<RagHistoryItem[]>(`/v1/rag/history?limit=${limit}`);
}

export function getEmployeeRagSettings() {
  return request<RagSettings>("/v1/rag/admin/settings");
}

export function saveEmployeeRagSettings(body: { enabled: boolean; daily_token_limit: number }) {
  return request<RagSettings>("/v1/rag/admin/settings", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function listRagQuotas() {
  return request<RagQuotaList>("/v1/rag/admin/quotas");
}

export function setRagQuota(username: string, daily_token_limit: number | null) {
  return request<{ username: string; daily_token_limit: number | null }>("/v1/rag/admin/quotas", {
    method: "PUT",
    body: JSON.stringify({ username, daily_token_limit }),
  });
}

export function getRagUsage(days = 7) {
  return request<RagUsage>(`/v1/rag/admin/usage?days=${days}`);
}

export function listTemplates() {
  return request<{ items: TemplateItem[] }>("/v1/templates");
}

export function getTemplate(id: string) {
  return request<TemplateDetail>(`/v1/templates/${encodeURIComponent(id)}`);
}

export function createTemplate(body: { name: string; payload: ScheduleProblemPayload }) {
  return request<TemplateDetail>("/v1/templates", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function updateTemplate(
  id: string,
  body: { name?: string; payload?: ScheduleProblemPayload },
) {
  return request<TemplateDetail>(`/v1/templates/${encodeURIComponent(id)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function deleteTemplate(id: string) {
  return request<void>(`/v1/templates/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function validateTemplate(payload: ScheduleProblemPayload) {
  return request<ValidationReport>("/v1/templates/validate", {
    method: "POST",
    body: JSON.stringify({ payload }),
  });
}

export function assistantNext(body: {
  messages: { role: "user" | "assistant"; content: string }[];
  draft: ScheduleProblemPayload | null;
  base_template?: string;
}) {
  return request<AssistantResponse>("/v1/templates/assistant/next", {
    method: "POST",
    body: JSON.stringify(body),
  });
}
