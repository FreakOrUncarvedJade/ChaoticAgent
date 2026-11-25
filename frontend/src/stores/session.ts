import { defineStore } from "pinia";
import { computed, ref } from "vue";
import * as api from "../api/client";
import type { Assignment, PendingGate, SessionDetail } from "../types";

const FINAL_STATUSES = new Set(["succeeded", "failed", "cancelled", "timeout"]);

export const useSessionStore = defineStore("session", () => {
  const sid = ref<string | null>(null);
  const detail = ref<SessionDetail | null>(null);
  const problem = ref<NonNullable<PendingGate["problem"]> | null>(null);
  const progress = ref(0);
  const message = ref<string | null>(null);
  const locks = ref<Assignment[]>([]);
  const error = ref<string | null>(null);
  const starting = ref(false);
  const submitting = ref(false);
  let unsubscribe: (() => void) | null = null;

  const sessionId = computed(() => sid.value);
  const stage = computed(() => detail.value?.stage ?? "");
  const status = computed(() => detail.value?.status ?? null);
  const pendingGate = computed<PendingGate | null>(() => detail.value?.pending_gate ?? null);
  const assignments = computed<Assignment[]>(() => detail.value?.solution?.assignments ?? []);

  function toMessage(e: unknown): string {
    return e instanceof Error ? e.message : String(e);
  }

  async function refresh(): Promise<void> {
    if (!sid.value) return;
    try {
      detail.value = await api.getSession(sid.value);
      if (detail.value.pending_gate?.problem) problem.value = detail.value.pending_gate.problem;
    } catch (e) {
      error.value = toMessage(e);
    }
  }

  function subscribe(): void {
    if (!sid.value) return;
    const target = sid.value;
    let lastStage = "";
    let lastStatus: string | null = null;
    unsubscribe = api.subscribeEvents(target, (event) => {
      if (sid.value !== target) return;
      progress.value = event.progress;
      message.value = event.message;
      const statusChanged = event.status !== lastStatus;
      const stageChanged = event.stage !== lastStage;
      lastStage = event.stage;
      lastStatus = event.status;
      if (statusChanged) submitting.value = false;
      if (statusChanged || stageChanged || event.status === "waiting_human") void refresh();
      if (event.status && FINAL_STATUSES.has(event.status)) void refresh();
    });
  }

  async function start(requirementText: string, template: string): Promise<void> {
    stop();
    sid.value = null;
    detail.value = null;
    problem.value = null;
    locks.value = [];
    progress.value = 0;
    message.value = null;
    error.value = null;
    starting.value = true;
    try {
      const resp = await api.startSession({ requirement_text: requirementText, template });
      sid.value = resp.session_id;
      await refresh();
      subscribe();
    } catch (e) {
      error.value = toMessage(e);
    } finally {
      starting.value = false;
    }
  }

  async function submitReview(
    gate: string,
    payload: { decision: "approve" | "reject"; comment?: string },
  ): Promise<void> {
    if (!sid.value || submitting.value) return;
    submitting.value = true;
    error.value = null;
    try {
      await api.submitReview(sid.value, {
        review_id: crypto.randomUUID(),
        gate,
        decision: payload.decision,
        comment: payload.comment,
        locks: payload.decision === "reject" && locks.value.length ? locks.value : undefined,
      });
      await refresh();
    } catch (e) {
      submitting.value = false;
      error.value = toMessage(e);
    }
  }

  async function cancel(): Promise<void> {
    if (!sid.value) return;
    try {
      await api.cancelSession(sid.value);
      await refresh();
    } catch (e) {
      error.value = toMessage(e);
    }
  }

  function toggleLock(value: Assignment): void {
    const index = locks.value.findIndex(
      (a) => a.employee_id === value.employee_id && a.date === value.date,
    );
    if (index >= 0) locks.value.splice(index, 1);
    else locks.value.push(value);
  }

  function stop(): void {
    unsubscribe?.();
    unsubscribe = null;
  }

  return {
    sessionId,
    stage,
    status,
    detail,
    problem,
    progress,
    message,
    locks,
    error,
    starting,
    submitting,
    pendingGate,
    assignments,
    start,
    refresh,
    submitReview,
    cancel,
    toggleLock,
    stop,
  };
});
