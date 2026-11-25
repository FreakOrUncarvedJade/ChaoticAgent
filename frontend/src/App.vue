<script setup lang="ts">
import { ref } from "vue";
import AuditView from "./views/AuditView.vue";
import CompareView from "./views/CompareView.vue";
import ConstraintsView from "./views/ConstraintsView.vue";
import GanttView from "./views/GanttView.vue";
import ScheduleView from "./views/ScheduleView.vue";

type Tab = "schedule" | "gantt" | "constraints" | "compare" | "audit";

const tabs: Array<{ key: Tab; label: string }> = [
  { key: "schedule", label: "排班表" },
  { key: "gantt", label: "甘特图" },
  { key: "constraints", label: "约束" },
  { key: "compare", label: "对比" },
  { key: "audit", label: "审计" },
];

const tab = ref<Tab>("schedule");
</script>

<template>
  <main class="app">
    <h1>智能排班 Agent</h1>
    <nav class="tabs">
      <button
        v-for="item in tabs"
        :key="item.key"
        type="button"
        :class="{ active: tab === item.key }"
        @click="tab = item.key"
      >
        {{ item.label }}
      </button>
    </nav>
    <ScheduleView v-show="tab === 'schedule'" />
    <GanttView v-show="tab === 'gantt'" />
    <ConstraintsView v-show="tab === 'constraints'" />
    <CompareView v-show="tab === 'compare'" />
    <AuditView v-show="tab === 'audit'" />
  </main>
</template>

<style>
body {
  margin: 0;
  background: #f8fafc;
  color: #0f172a;
  font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}
.app {
  max-width: 1200px;
  margin: 0 auto;
  padding: 24px;
}
.tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 16px;
}
.tabs button {
  padding: 6px 16px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  background: #fff;
  cursor: pointer;
}
.tabs button.active {
  border-color: #2563eb;
  color: #2563eb;
}
</style>
