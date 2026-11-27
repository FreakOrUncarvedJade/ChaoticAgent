import { computed, ref } from "vue";
import { defineStore } from "pinia";
import * as api from "../api/client";
import type {
  AssistantMessage,
  AssistantQuestion,
  AssistantResponse,
  ScheduleProblemPayload,
} from "../types";

function toMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

const MAX_MESSAGES = 20;
const RECENT_MESSAGES = 18;

// 后端 messages 上限 20 条：保留第一条用户描述 + 最近 18 条，保持原有先后顺序。
function outboundMessages(all: AssistantMessage[]): AssistantMessage[] {
  if (all.length <= MAX_MESSAGES) return all;
  const firstUserIndex = all.findIndex((message) => message.role === "user");
  const recentStart = all.length - RECENT_MESSAGES;
  if (firstUserIndex >= 0 && firstUserIndex < recentStart) {
    return [all[firstUserIndex], ...all.slice(recentStart)];
  }
  return all.slice(-MAX_MESSAGES);
}

export const useAssistantStore = defineStore("assistant", () => {
  const messages = ref<AssistantMessage[]>([]);
  const questions = ref<AssistantQuestion[]>([]);
  const draft = ref<ScheduleProblemPayload | null>(null);
  const gaps = ref<AssistantResponse["gaps"]>([]);
  const assumptions = ref<string[]>([]);
  const ready = ref(false);
  const validation = ref<AssistantResponse["validation"]>(null);
  const loading = ref(false);
  const error = ref("");
  const confirmedSessionId = ref<string | null>(null);
  // 每次 reset 递增，用于丢弃 reset 之前发出、reset 之后才返回的响应。
  const generation = ref(0);

  const blockingGaps = computed(() => gaps.value.filter((gap) => gap.blocking));
  const canConfirm = computed(
    () => Boolean(draft.value) && ready.value && validation.value?.ok === true && !loading.value,
  );

  async function send(content: string): Promise<void> {
    const text = content.trim();
    if (!text || loading.value) return;
    const current = generation.value;
    messages.value.push({ role: "user", content: text });
    loading.value = true;
    error.value = "";
    try {
      const resp = await api.assistantNext({
        messages: outboundMessages(messages.value),
        draft: draft.value,
      });
      if (current !== generation.value) return;
      messages.value.push({ role: "assistant", content: resp.reply });
      questions.value = resp.questions;
      draft.value = resp.draft;
      gaps.value = resp.gaps;
      assumptions.value = resp.assumptions;
      ready.value = resp.ready;
      validation.value = resp.validation;
    } catch (e) {
      if (current !== generation.value) return;
      // 失败时撤回刚追加的用户消息，重试不会重复。
      messages.value.pop();
      error.value = toMessage(e);
    } finally {
      if (current === generation.value) loading.value = false;
    }
  }

  function markConfirmed(sessionId: string): void {
    confirmedSessionId.value = sessionId || null;
  }

  async function revise(comment: string): Promise<void> {
    const current = draft.value;
    const text = comment.trim();
    if (!current || !text) return;
    generation.value += 1;
    messages.value = [];
    questions.value = [];
    gaps.value = [];
    assumptions.value = [];
    ready.value = false;
    validation.value = null;
    loading.value = false;
    error.value = "";
    confirmedSessionId.value = null;
    draft.value = current;
    await send(`排班结果未通过审核，审核意见：${text}\n请据此修改模板。`);
  }

  function reset(): void {
    generation.value += 1;
    messages.value = [];
    questions.value = [];
    draft.value = null;
    gaps.value = [];
    assumptions.value = [];
    ready.value = false;
    validation.value = null;
    loading.value = false;
    error.value = "";
    confirmedSessionId.value = null;
  }

  return {
    messages,
    questions,
    draft,
    gaps,
    blockingGaps,
    assumptions,
    ready,
    validation,
    loading,
    error,
    confirmedSessionId,
    canConfirm,
    send,
    revise,
    markConfirmed,
    reset,
  };
});
