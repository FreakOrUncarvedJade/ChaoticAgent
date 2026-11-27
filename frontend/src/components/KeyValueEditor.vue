<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{
  modelValue: Record<string, string>;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
}>();

const emit = defineEmits<{ "update:modelValue": [value: Record<string, string>] }>();

const entries = computed(() => Object.entries(props.modelValue ?? {}));

function add(): void {
  const next = { ...props.modelValue };
  let index = entries.value.length + 1;
  while (Object.prototype.hasOwnProperty.call(next, `维度${index}`)) index += 1;
  next[`维度${index}`] = "";
  emit("update:modelValue", next);
}

function remove(key: string): void {
  const next = { ...props.modelValue };
  delete next[key];
  emit("update:modelValue", next);
}

function rename(oldKey: string, event: Event): void {
  const newKey = (event.target as HTMLInputElement).value.trim();
  if (!newKey || newKey === oldKey) return;
  const next: Record<string, string> = {};
  for (const [key, value] of Object.entries(props.modelValue)) {
    next[key === oldKey ? newKey : key] = value;
  }
  emit("update:modelValue", next);
}

function setValue(key: string, event: Event): void {
  emit("update:modelValue", {
    ...props.modelValue,
    [key]: (event.target as HTMLInputElement).value.trim(),
  });
}
</script>

<template>
  <div class="kv-editor">
    <div v-for="[key, value] in entries" :key="key" class="kv-row">
      <input
        class="input input-sm kv-key"
        :value="key"
        :placeholder="keyPlaceholder ?? '维度名'"
        @change="rename(key, $event)"
      />
      <input
        class="input input-sm kv-value"
        :value="value"
        :placeholder="valuePlaceholder ?? '值'"
        @input="setValue(key, $event)"
      />
      <button type="button" class="btn btn-sm danger-text" @click="remove(key)">删除</button>
    </div>
    <button type="button" class="btn btn-sm" @click="add">添加维度</button>
  </div>
</template>

<style scoped>
.kv-editor { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.kv-row { display: flex; align-items: center; gap: 6px; }
.kv-key { width: 110px; }
.kv-value { width: 110px; }
</style>
