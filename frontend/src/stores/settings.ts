import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/client";
import { useToastStore } from "./toast";

export const useSettingsStore = defineStore("settings", () => {
  const llm = ref<api.LlmSettings | null>(null);
  const loading = ref(false);
  const saving = ref(false);

  async function load(): Promise<api.LlmSettings> {
    loading.value = true;
    try {
      llm.value = await api.getLlmSettings();
      return llm.value;
    } finally {
      loading.value = false;
    }
  }

  async function save(body: {
    provider: api.LlmSettings["provider"];
    base_url: string;
    model: string;
    api_key?: string;
  }): Promise<void> {
    saving.value = true;
    try {
      llm.value = await api.saveLlmSettings(body);
      useToastStore().push("success", "配置已保存");
    } finally {
      saving.value = false;
    }
  }

  async function test(): Promise<api.LlmTestResult> {
    return api.testLlmSettings();
  }

  return { llm, loading, saving, load, save, test };
});
