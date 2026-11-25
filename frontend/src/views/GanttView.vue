<script setup lang="ts">
import { computed, ref } from "vue";
import GanttChart from "../components/GanttChart.vue";
import { useSessionStore } from "../stores/session";

const store = useSessionStore();
const zoom = ref<20 | 40 | 80>(40);

const shifts = computed(() => store.problem?.shifts ?? []);
const zoomLevels: Array<20 | 40 | 80> = [20, 40, 80];
</script>

<template>
  <section class="gantt-view">
    <div class="toolbar">
      <span>缩放</span>
      <button
        v-for="level in zoomLevels"
        :key="level"
        type="button"
        :class="{ active: zoom === level }"
        @click="zoom = level"
      >
        {{ level }}px/h
      </button>
    </div>

    <p v-if="!store.assignments.length" class="empty">暂无可展示的排班结果，请先在「排班表」中完成求解。</p>

    <GanttChart
      v-else-if="store.employeeIds.length && store.dates.length"
      :employees="store.employeeIds"
      :dates="store.dates"
      :assignments="store.assignments"
      :shifts="shifts"
      :zoom="zoom"
    />
  </section>
</template>

<style scoped>
.gantt-view { display: flex; flex-direction: column; gap: 12px; }
.toolbar { display: flex; align-items: center; gap: 8px; font-size: 13px; color: #475569; }
button { padding: 4px 10px; border: 1px solid #d1d5db; border-radius: 6px; background: #fff; cursor: pointer; font-size: 12px; }
button.active { border-color: #2563eb; color: #2563eb; }
.empty { font-size: 13px; color: #64748b; }
</style>
