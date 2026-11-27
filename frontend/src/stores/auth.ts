import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/client";

export const useAuthStore = defineStore("auth", () => {
  const user = ref<api.UserInfo | null>(null);
  const loaded = ref(false);
  const loading = ref(false);

  async function fetchMe(): Promise<void> {
    try {
      user.value = await api.fetchMe();
    } catch {
      user.value = null;
    } finally {
      loaded.value = true;
    }
  }

  async function login(username: string, password: string): Promise<void> {
    loading.value = true;
    try {
      await api.login({ username, password });
      user.value = await api.fetchMe();
      loaded.value = true;
    } finally {
      loading.value = false;
    }
  }

  async function logout(): Promise<void> {
    try {
      await api.logout();
    } finally {
      user.value = null;
    }
  }

  async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
    await api.changePassword({ old_password: oldPassword, new_password: newPassword });
    user.value = await api.fetchMe();
  }

  function clear(): void {
    user.value = null;
  }

  return { user, loaded, loading, fetchMe, login, logout, changePassword, clear };
});
