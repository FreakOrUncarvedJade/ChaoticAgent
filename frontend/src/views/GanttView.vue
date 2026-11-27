<script setup lang="ts">
import { computed, ref } from "vue";
import GanttChart from "../components/GanttChart.vue";
import { useSessionStore } from "../stores/session";

const store = useSessionStore();
const zoom = ref<20 | 40 | 80>(40);
const granularity = ref<"day" | "week">("day");

const shifts = computed(() => store.problem?.shifts ?? []);
const zoomLevels: Array<20 | 40 | 80> = [20, 40, 80];
const hasAssignments = computed(() => store.effectiveAssignments.length > 0);
</script>

<template>
  <section class="gantt-view">
    <div class="toolbar">
      <span>粒度</span>
      <button type="button" :class="{ active: granularity === 'day' }" @click="granularity = 'day'">天</button>
      <button type="button" :class="{ active: granularity === 'week' }" @click="granularity = 'week'">周</button>
      <span class="divider">缩放</span>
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

    <p v-if="!hasAssignments" class="empty">暂无可展示的排班结果，请先在「排班表」中完成求解。</p>
    <p v-else-if="!shifts.length" class="empty">已获取排班结果，但缺少班次定义（shifts），无法绘制甘特图。</p>

    <GanttChart
      v-else-if="store.employeeIds.length && store.dates.length"
      :employees="store.employeeIds"
      :dates="store.dates"
      :assignments="store.effectiveAssignments"
      :shifts="shifts"
      :zoom="zoom"
      :granularity="granularity"
    />
  </section>
</template>

<style scoped>
.gantt-view { display: flex; flex-direction: column; gap: 12px; }
.toolbar { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); }
.divider { margin-left: 12px; }
button { padding: 4px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; font-size: 12px; }
button.active { border-color: var(--primary); color: var(--primary); }
.empty { font-size: 13px; color: var(--muted); }
</style>
