import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/client";
import type { ScheduleProblemPayload, TemplateDetail, TemplateItem, ValidationReport } from "../types";

export const useTemplatesStore = defineStore("templates", () => {
  const items = ref<TemplateItem[]>([]);
  const loading = ref(false);

  async function load(): Promise<TemplateItem[]> {
    loading.value = true;
    try {
      const resp = await api.listTemplates();
      items.value = resp.items;
      return items.value;
    } finally {
      loading.value = false;
    }
  }

  function detail(id: string): Promise<TemplateDetail> {
    return api.getTemplate(id);
  }

  async function create(name: string, payload: ScheduleProblemPayload): Promise<TemplateDetail> {
    const created = await api.createTemplate({ name, payload });
    await load();
    return created;
  }

  async function update(
    id: string,
    body: { name?: string; payload?: ScheduleProblemPayload },
  ): Promise<TemplateDetail> {
    const updated = await api.updateTemplate(id, body);
    await load();
    return updated;
  }

  async function remove(id: string): Promise<void> {
    await api.deleteTemplate(id);
    await load();
  }

  function validate(payload: ScheduleProblemPayload): Promise<ValidationReport> {
    return api.validateTemplate(payload);
  }

  return { items, loading, load, detail, create, update, remove, validate };
});
