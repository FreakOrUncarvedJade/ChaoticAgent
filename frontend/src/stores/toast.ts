import { defineStore } from "pinia";
import { ref } from "vue";

export type ToastType = "success" | "error" | "info";

export interface ToastItem {
  id: number;
  type: ToastType;
  message: string;
}

export const useToastStore = defineStore("toast", () => {
  const items = ref<ToastItem[]>([]);
  let seq = 0;

  function dismiss(id: number): void {
    items.value = items.value.filter((item) => item.id !== id);
  }

  function push(type: ToastType, message: string): void {
    const id = ++seq;
    items.value.push({ id, type, message });
    window.setTimeout(() => dismiss(id), 3000);
  }

  return { items, push, dismiss };
});
