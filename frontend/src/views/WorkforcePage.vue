<script setup lang="ts">
import { useWorkforceStore } from "../stores/workforce";

const wf = useWorkforceStore();
</script>

<template>
  <section class="card">
    <h2>团队排班</h2>
    <p class="hint">
      当前管理 {{ wf.teams.length }} 个团队，团队与员工管理功能将在后续版本提供。
    </p>
  </section>
</template>

<style scoped>
h2 { margin: 0 0 12px; font-size: 18px; }
</style>
