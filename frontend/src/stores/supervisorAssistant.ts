import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/workforce";
import type {
  AssistantCitation,
  AssistantMessage,
  AssistantToolCall,
  BriefResponse,
  HandoverResponse,
  NoticeResponse,
  ShiftNote,
} from "../api/workforce";
import { trimMessages } from "../views/workforce/assistantLogic";

type SceneKey = "brief" | "handover" | "notice";

export const useSupervisorAssistantStore = defineStore("supervisorAssistant", () => {
  const messages = ref<AssistantMessage[]>([]);
  const loading = ref(false);
  const sceneLoading = ref(false);
  const error = ref("");
  const toolCalls = ref<AssistantToolCall[]>([]);
  const citations = ref<AssistantCitation[]>([]);
  const citationsValid = ref(true);
  const degraded = ref(false);
  const brief = ref<BriefResponse | null>(null);
  const handover = ref<HandoverResponse | null>(null);
  const notice = ref<NoticeResponse | null>(null);
  const notes = ref<ShiftNote[]>([]);
  let generation = 0;
  let sceneGeneration = 0;
  let sceneKey: SceneKey | null = null;
  let sceneSignature = "";

  async function send(teamId: string, text: string): Promise<void> {
    const content = text.trim();
    if (!teamId || !content || loading.value) return;
    const current = generation;
    toolCalls.value = [];
    citations.value = [];
    citationsValid.value = true;
    degraded.value = false;
    messages.value.push({ role: "user", content });
    loading.value = true;
    error.value = "";
    try {
      const resp = await api.assistantChat(teamId, trimMessages(messages.value));
      if (current !== generation) return;
      messages.value.push({ role: "assistant", content: resp.reply });
      toolCalls.value = resp.tool_calls;
      citations.value = resp.citations;
      citationsValid.value = resp.citations_valid;
      degraded.value = resp.degraded;
    } catch (e) {
      if (current !== generation) return;
      messages.value.pop();
      error.value = e instanceof Error ? e.message : String(e);
    } finally {
      if (current === generation) loading.value = false;
    }
  }

  // 场景动作共享一个 in-flight 闸门：同场景同参数的重复点击直接忽略，
  // 同场景换参数视为一次更新的请求（旧响应由代际号丢弃），切换场景时则等待当前请求结束。
  async function runScene<T>(
    key: SceneKey,
    signature: string,
    call: () => Promise<T>,
    apply: (result: T) => void,
  ): Promise<void> {
    if (sceneLoading.value && (sceneKey !== key || sceneSignature === signature)) return;
    const current = ++sceneGeneration;
    sceneKey = key;
    sceneSignature = signature;
    sceneLoading.value = true;
    error.value = "";
    try {
      const result = await call();
      if (current !== sceneGeneration) return;
      apply(result);
    } catch (e) {
      if (current !== sceneGeneration) return;
      error.value = e instanceof Error ? e.message : String(e);
    } finally {
      if (current === sceneGeneration) {
        sceneLoading.value = false;
        sceneKey = null;
        sceneSignature = "";
      }
    }
  }

  async function loadBrief(teamId: string, date: string): Promise<void> {
    if (!teamId) return;
    await runScene(
      "brief",
      `${teamId}|${date}`,
      () => api.assistantBrief(teamId, date),
      (result) => {
        brief.value = result;
        degraded.value = result.degraded;
      },
    );
  }

  async function draftHandover(teamId: string, date: string, shiftId: string | null, freeText: string): Promise<void> {
    if (!teamId) return;
    await runScene(
      "handover",
      `${teamId}|${date}|${shiftId ?? ""}|${freeText}`,
      () => api.assistantHandover(teamId, date, shiftId, freeText),
      (result) => {
        handover.value = result;
      },
    );
  }

  async function draftNotice(teamId: string): Promise<void> {
    if (!teamId) return;
    await runScene(
      "notice",
      teamId,
      () => api.assistantNotice(teamId),
      (result) => {
        notice.value = result;
      },
    );
  }

  async function saveNote(payload: Parameters<typeof api.saveAssistantNote>[0]): Promise<void> {
    if (!payload.team_id) return;
    await api.saveAssistantNote(payload);
    try {
      notes.value = (await api.listAssistantNotes(payload.team_id, payload.kind)).items;
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function loadNotes(teamId: string, kind?: "handover" | "brief"): Promise<void> {
    if (!teamId) return;
    notes.value = (await api.listAssistantNotes(teamId, kind)).items;
  }

  function reset(): void {
    generation += 1;
    sceneGeneration += 1;
    sceneKey = null;
    sceneSignature = "";
    sceneLoading.value = false;
    messages.value = [];
    toolCalls.value = [];
    citations.value = [];
    citationsValid.value = true;
    degraded.value = false;
    brief.value = null;
    handover.value = null;
    notice.value = null;
    notes.value = [];
    error.value = "";
    loading.value = false;
  }

  return {
    messages, loading, sceneLoading, error, toolCalls, citations, citationsValid, degraded,
    brief, handover, notice, notes,
    send, loadBrief, draftHandover, draftNotice, saveNote, loadNotes, reset,
  };
});
