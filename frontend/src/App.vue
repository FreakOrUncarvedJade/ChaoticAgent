<script setup lang="ts">
import ScheduleView from "./views/ScheduleView.vue";
</script>

<template>
  <main class="app">
    <h1>智能排班 Agent</h1>
    <ScheduleView />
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
</style>
