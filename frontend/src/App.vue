<script setup lang="ts">
import { ref } from "vue";
import GanttView from "./views/GanttView.vue";
import ScheduleView from "./views/ScheduleView.vue";

const tab = ref<"schedule" | "gantt">("schedule");
</script>

<template>
  <main class="app">
    <h1>智能排班 Agent</h1>
    <nav class="tabs">
      <button type="button" :class="{ active: tab === 'schedule' }" @click="tab = 'schedule'">排班表</button>
      <button type="button" :class="{ active: tab === 'gantt' }" @click="tab = 'gantt'">甘特图</button>
    </nav>
    <ScheduleView v-show="tab === 'schedule'" />
    <GanttView v-show="tab === 'gantt'" />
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
