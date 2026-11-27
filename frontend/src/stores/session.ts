import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import * as api from "../api/client";
import type { Assignment, PendingGate, ScheduleProblemPayload, SessionDetail } from "../types";
import {
  applyMove as moveOverrides,
  cellKey,
  mergeLocks,
  overlayAssignments,
  type Overrides,
} from "../utils/schedule";

const FINAL_STATUSES = new Set(["succeeded", "failed", "cancelled", "timeout"]);

export interface SessionEvent {
  stage: string;
  status: string | null;
  progress: number;
  message: string | null;
}

export const useSessionStore = defineStore("session", () => {
  const sid = ref<string | null>(null);
  const detail = ref<SessionDetail | null>(null);
  const problem = ref<NonNullable<PendingGate["problem"]> | null>(null);
  const progress = ref(0);
  const message = ref<string | null>(null);
  const locks = ref<Assignment[]>([]);
  const overrides = ref<Overrides>({});
  const reviewId = ref<string | null>(null);
  const events = ref<SessionEvent[]>([]);
  const error = ref<string | null>(null);
  const streamError = ref<string | null>(null);
  const starting = ref(false);
  const submitting = ref(false);
  let unsubscribe: (() => void) | null = null;

  const sessionId = computed(() => sid.value);
  const stage = computed(() => detail.value?.stage ?? "");
  const status = computed(() => detail.value?.status ?? null);
  const jobError = computed(() => detail.value?.error ?? null);
  const pendingGate = computed<PendingGate | null>(() => detail.value?.pending_gate ?? null);
  const assignments = computed<Assignment[]>(() => detail.value?.solution?.assignments ?? []);
  // 服务端结果叠加本地拖拽覆盖层，供排班表与甘特图展示。
  const effectiveAssignments = computed<Assignment[]>(() =>
    overlayAssignments(assignments.value, overrides.value),
  );
  const employeeIds = computed<string[]>(() => {
    if (problem.value) return problem.value.employees.map((employee) => employee.id);
    return [...new Set(assignments.value.map((a) => a.employee_id))];
  });
  const dates = computed<string[]>(() => {
    if (problem.value) {
      const start = new Date(`${problem.value.horizon.start}T00:00:00`);
      return Array.from({ length: problem.value.horizon.days }, (_, i) => {
        const date = new Date(start);
        date.setDate(date.getDate() + i);
        const month = String(date.getMonth() + 1).padStart(2, "0");
        const day = String(date.getDate()).padStart(2, "0");
        return `${date.getFullYear()}-${month}-${day}`;
      });
    }
    return [...new Set(assignments.value.map((a) => a.date))].sort();
  });

  const solutionKey = computed(() => {
    const solution = detail.value?.solution;
    if (!solution) return "";
    const cells = solution.assignments.map((a) => `${cellKey(a)}=${a.shift_id}`).join(",");
    return `${solution.status}|${solution.objective}|${cells}`;
  });

  // gate 的内容签名：同一 gate 重试复用 review_id，换 gate 时重新生成，避免重复审核任务。
  const gateKey = computed(() => {
    const gate = pendingGate.value;
    if (!gate) return "";
    if (gate.gate === "constraints") {
      return `constraints|${stage.value}|${JSON.stringify(gate.problem?.constraints ?? [])}`;
    }
    return `result|${stage.value}|${solutionKey.value}|${gate.explanation?.summary ?? ""}`;
  });

  watch(
    gateKey,
    (key) => {
      reviewId.value = key ? crypto.randomUUID() : null;
      overrides.value = {};
    },
    { immediate: true },
  );

  // 每次拿到新的求解结果（或结果被清空）都丢弃上一轮本地拖拽覆盖。
  watch(solutionKey, () => {
    overrides.value = {};
  });

  function toMessage(e: unknown): string {
    return e instanceof Error ? e.message : String(e);
  }

  async function refresh(): Promise<void> {
    if (!sid.value) return;
    try {
      detail.value = await api.getSession(sid.value);
      if (detail.value.pending_gate?.problem) problem.value = detail.value.pending_gate.problem;
      if (!detail.value.pending_gate) submitting.value = false;
      error.value = null;
    } catch (e) {
      error.value = toMessage(e);
    }
  }

  function subscribe(): void {
    if (!sid.value) return;
    const target = sid.value;
    let lastStage = "";
    let lastStatus: string | null = null;
    unsubscribe = api.subscribeEvents(
      target,
      (event) => {
        if (sid.value !== target) return;
        streamError.value = null;
        progress.value = event.progress;
        message.value = event.message;
        events.value.push(event);
        if (events.value.length > 200) events.value.shift();
        const statusChanged = event.status !== lastStatus;
        const stageChanged = event.stage !== lastStage;
        lastStage = event.stage;
        lastStatus = event.status;
        if (statusChanged) submitting.value = false;
        if (statusChanged || stageChanged || event.status === "waiting_human") void refresh();
        if (event.status && FINAL_STATUSES.has(event.status)) {
          // 后端在终态结束 SSE 流，EventSource 会自动重连；必须主动关闭，避免无休止轮询。
          stop();
          void refresh();
        }
      },
      () => {
        // 连接中断（后端重启、代理断开）时 EventSource 会自行重连，先置灰复位并提示。
        streamError.value = "状态推送已断开，正在尝试重连…";
        submitting.value = false;
      },
      () => {
        // 重连成功后立即撤掉断开提示，避免横幅常驻。
        streamError.value = null;
      },
    );
  }

  async function start(
    requirementText: string,
    opts: {
      template?: string;
      template_id?: string;
      problem?: ScheduleProblemPayload;
      problem_confirmed?: boolean;
      team_id?: string;
    } = { template: "call_center" },
  ): Promise<void> {
    stop();
    sid.value = null;
    detail.value = null;
    problem.value = null;
    locks.value = [];
    overrides.value = {};
    reviewId.value = null;
    events.value = [];
    progress.value = 0;
    message.value = null;
    error.value = null;
    streamError.value = null;
    starting.value = true;
    try {
      const resp = await api.startSession({ requirement_text: requirementText, ...opts });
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
    if (!reviewId.value) reviewId.value = crypto.randomUUID();
    try {
      await api.submitReview(sid.value, {
        review_id: reviewId.value,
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

  async function review(decision: "approve" | "reject", comment?: string): Promise<void> {
    const gate = pendingGate.value;
    if (!gate) return;
    await submitReview(gate.gate, { decision, comment });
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
    const key = cellKey(value);
    if (locks.value.some((a) => cellKey(a) === key)) {
      locks.value = locks.value.filter((a) => cellKey(a) !== key);
    } else {
      locks.value = mergeLocks(locks.value, [value]);
    }
  }

  /** 拖拽移动：写入本地覆盖，并把源格与目标格一起锁定，供“驳回”时作为 locks 提交。 */
  function applyMove(from: Assignment, to: Assignment): void {
    if (cellKey(from) === cellKey(to)) return;
    overrides.value = moveOverrides(overrides.value, from, to);
    locks.value = mergeLocks(locks.value, [
      { ...from },
      { employee_id: to.employee_id, date: to.date, shift_id: from.shift_id },
    ]);
  }

  function stop(): void {
    unsubscribe?.();
    unsubscribe = null;
    streamError.value = null;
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
    overrides,
    reviewId,
    events,
    error,
    streamError,
    starting,
    submitting,
    jobError,
    pendingGate,
    assignments,
    effectiveAssignments,
    employeeIds,
    dates,
    start,
    refresh,
    submitReview,
    review,
    cancel,
    toggleLock,
    applyMove,
    stop,
  };
});
