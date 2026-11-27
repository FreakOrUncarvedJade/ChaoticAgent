import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/workforce";

export const useWorkforceStore = defineStore("workforce", () => {
  const profile = ref<api.WorkforceProfile | null>(null);
  const loading = ref(false);

  const role = ref<"admin" | "manager" | "employee">("employee");
  const teams = ref<{ id: string; name: string }[]>([]);

  async function load(): Promise<void> {
    loading.value = true;
    try {
      const data = await api.fetchProfile();
      profile.value = data;
      role.value = data.role;
      teams.value = data.teams;
    } catch {
      profile.value = null;
      role.value = "employee";
      teams.value = [];
    } finally {
      loading.value = false;
    }
  }

  return { profile, role, teams, loading, load };
});
