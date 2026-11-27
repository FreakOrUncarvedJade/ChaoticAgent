import { defineStore } from "pinia";
import { computed, ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";

const STORAGE_KEY = "ssa_theme";

export const useThemeStore = defineStore("theme", () => {
  const stored = localStorage.getItem(STORAGE_KEY);
  const mode = ref<ThemeMode>(stored === "light" || stored === "dark" ? stored : "system");

  const label = computed(() =>
    mode.value === "light" ? "浅色" : mode.value === "dark" ? "深色" : "跟随系统",
  );

  function apply(): void {
    const dark =
      mode.value === "dark" ||
      (mode.value === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }

  function setMode(next: ThemeMode): void {
    mode.value = next;
    localStorage.setItem(STORAGE_KEY, next);
    apply();
  }

  function cycle(): void {
    setMode(mode.value === "light" ? "dark" : mode.value === "dark" ? "system" : "light");
  }

  apply();
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (mode.value === "system") apply();
  });

  return { mode, label, apply, setMode, cycle };
});
