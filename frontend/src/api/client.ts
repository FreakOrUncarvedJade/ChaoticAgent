import type { Assignment, SessionDetail } from "../types";

const BASE = import.meta.env.VITE_API_BASE ?? "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ message: resp.statusText }));
    throw new Error(body.message ?? `请求失败 ${resp.status}`);
  }
  return (await resp.json()) as T;
}

export function startSession(body: {
  requirement_text: string;
  scenario_id?: string;
  template?: string;
}) {
  return request<{ session_id: string; job_id: string }>("/v1/sessions", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function getSession(id: string) {
  return request<SessionDetail>(`/v1/sessions/${id}`);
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

export interface AuditDiff {
  from: number;
  to: number;
  changed_keys: string[];
  changes: Record<string, { from: unknown; to: unknown }>;
}

export function getAuditDiff(id: string, a: number, b: number) {
  return request<AuditDiff>(`/v1/sessions/${id}/audit/${a}/diff/${b}`);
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
