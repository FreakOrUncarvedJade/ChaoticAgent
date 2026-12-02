<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { dialogState, settleDialog } from "../services/dialog";

const inputEl = ref<HTMLInputElement | null>(null);

watch(
  () => dialogState.open,
  async (open) => {
    if (open && dialogState.mode === "prompt") {
      await nextTick();
      inputEl.value?.focus();
      inputEl.value?.select();
    }
  }
);

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") settleDialog(false);
  if (event.key === "Enter") settleDialog(true);
}
</script>

<template>
  <teleport to="body">
    <div v-if="dialogState.open" class="dlg-mask" @click.self="settleDialog(false)" @keydown="onKeydown">
      <div class="dlg-panel" role="dialog" aria-modal="true">
        <div class="dlg-title">{{ dialogState.title }}</div>
        <div class="dlg-message">{{ dialogState.message }}</div>
        <input
          v-if="dialogState.mode === 'prompt'"
          ref="inputEl"
          v-model="dialogState.value"
          class="dlg-input"
          :placeholder="dialogState.placeholder"
          @keydown="onKeydown"
        />
        <div class="dlg-actions">
          <button type="button" class="dlg-btn" @click="settleDialog(false)">
            {{ dialogState.cancelText }}
          </button>
          <button
            type="button"
            class="dlg-btn primary"
            :class="{ danger: dialogState.danger }"
            @click="settleDialog(true)"
          >
            {{ dialogState.confirmText }}
          </button>
        </div>
      </div>
    </div>
  </teleport>
</template>

<style scoped>
.dlg-mask {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 300;
}
.dlg-panel {
  width: 400px;
  max-width: 90vw;
  background: #fff;
  border-radius: 12px;
  box-shadow: 0 20px 45px rgba(15, 23, 42, 0.18);
  padding: 22px 24px;
}
.dlg-title {
  font-size: 15px;
  font-weight: 600;
  margin-bottom: 10px;
}
.dlg-message {
  font-size: 13px;
  color: #475569;
  line-height: 1.7;
  white-space: pre-line;
}
.dlg-input {
  width: 100%;
  margin-top: 14px;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font-size: 13px;
  outline: none;
}
.dlg-input:focus {
  border-color: #2563eb;
}
.dlg-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 20px;
}
.dlg-btn {
  padding: 7px 16px;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  background: #fff;
  color: #334155;
  font-size: 13px;
  cursor: pointer;
}
.dlg-btn.primary {
  background: #2563eb;
  border-color: #2563eb;
  color: #fff;
}
.dlg-btn.primary.danger {
  background: #dc2626;
  border-color: #dc2626;
}
</style>
