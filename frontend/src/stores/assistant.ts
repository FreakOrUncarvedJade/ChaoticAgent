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

  const blockingGaps = computed(() => gaps.value.filter((gap) => gap.blocking));

  async function send(content: string): Promise<void> {
    const text = content.trim();
    if (!text || loading.value) return;
    messages.value.push({ role: "user", content: text });
    loading.value = true;
    error.value = "";
    try {
      const resp = await api.assistantNext({
        messages: messages.value,
        draft: draft.value,
      });
      messages.value.push({ role: "assistant", content: resp.reply });
      questions.value = resp.questions;
      draft.value = resp.draft;
      gaps.value = resp.gaps;
      assumptions.value = resp.assumptions;
      ready.value = resp.ready;
      validation.value = resp.validation;
    } catch (e) {
      error.value = toMessage(e);
    } finally {
      loading.value = false;
    }
  }

  function reset(): void {
    messages.value = [];
    questions.value = [];
    draft.value = null;
    gaps.value = [];
    assumptions.value = [];
    ready.value = false;
    validation.value = null;
    error.value = "";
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
    send,
    reset,
  };
});
