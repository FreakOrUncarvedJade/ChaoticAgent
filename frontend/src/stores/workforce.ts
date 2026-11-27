import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/workforce";

export const useWorkforceStore = defineStore("workforce", () => {
  const profile = ref<api.WorkforceProfile | null>(null);
  const loaded = ref(false);
  const loading = ref(false);

  const role = ref<"admin" | "manager" | "employee">("employee");
  const teams = ref<{ id: string; name: string }[]>([]);

  async function load(): Promise<boolean> {
    loading.value = true;
    try {
      const data = await api.fetchProfile();
      profile.value = data;
      role.value = data.role;
      teams.value = data.teams;
      loaded.value = true;
      return true;
    } catch {
      profile.value = null;
      role.value = "employee";
      teams.value = [];
      loaded.value = false;
      return false;
    } finally {
      loading.value = false;
    }
  }

  function reset(): void {
    profile.value = null;
    role.value = "employee";
    teams.value = [];
    loaded.value = false;
  }

  return { profile, loaded, role, teams, loading, load, reset };
});
