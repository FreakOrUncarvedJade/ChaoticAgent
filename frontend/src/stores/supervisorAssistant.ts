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

export const useSupervisorAssistantStore = defineStore("supervisorAssistant", () => {
  const messages = ref<AssistantMessage[]>([]);
  const loading = ref(false);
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

  async function send(teamId: string, text: string): Promise<void> {
    const content = text.trim();
    if (!teamId || !content || loading.value) return;
    const current = generation;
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

  async function loadBrief(teamId: string, date: string): Promise<void> {
    error.value = "";
    try {
      brief.value = await api.assistantBrief(teamId, date);
      degraded.value = brief.value.degraded;
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function draftHandover(teamId: string, date: string, shiftId: string | null, freeText: string): Promise<void> {
    error.value = "";
    try {
      handover.value = await api.assistantHandover(teamId, date, shiftId, freeText);
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function draftNotice(teamId: string): Promise<void> {
    error.value = "";
    try {
      notice.value = await api.assistantNotice(teamId);
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function saveNote(payload: Parameters<typeof api.saveAssistantNote>[0]): Promise<void> {
    await api.saveAssistantNote(payload);
    notes.value = (await api.listAssistantNotes(payload.team_id, payload.kind)).items;
  }

  async function loadNotes(teamId: string, kind?: "handover" | "brief"): Promise<void> {
    notes.value = (await api.listAssistantNotes(teamId, kind)).items;
  }

  function reset(): void {
    generation += 1;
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
    messages, loading, error, toolCalls, citations, citationsValid, degraded,
    brief, handover, notice, notes,
    send, loadBrief, draftHandover, draftNotice, saveNote, loadNotes, reset,
  };
});
