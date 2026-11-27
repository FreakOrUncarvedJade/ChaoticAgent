import { ref } from "vue";
import { defineStore } from "pinia";
import type { ScheduleProblemPayload } from "../types";

export const useDraftHandoffStore = defineStore("draftHandoff", () => {
  const pending = ref<{ name: string; payload: ScheduleProblemPayload } | null>(null);

  function set(value: { name: string; payload: ScheduleProblemPayload }): void {
    pending.value = value;
  }

  function take(): { name: string; payload: ScheduleProblemPayload } | null {
    const value = pending.value;
    pending.value = null;
    return value;
  }

  return { pending, set, take };
});
