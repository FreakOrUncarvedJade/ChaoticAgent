<script setup lang="ts">
import type { FailureImpact } from "../types";

defineProps<{ impacts: FailureImpact[]; messages: string[] }>();
</script>

<template>
  <section v-if="impacts.length || messages.length" class="impact-panel">
    <h3>失败影响分析</h3>

    <ul v-if="messages.length" class="messages">
      <li v-for="(item, index) in messages" :key="index">{{ item }}</li>
    </ul>

    <article v-for="impact in impacts" :key="impact.index" class="impact">
      <header>
        <strong>{{ impact.label }}</strong>
        <span class="badge">{{ impact.level === "hard" ? "硬约束" : "软约束" }}</span>
      </header>
      <p class="suggestion">建议：{{ impact.suggestion }}</p>
      <p class="scope">
        影响员工：{{ impact.employee_ids.length ? impact.employee_ids.join("、") : "全体" }}
      </p>
      <p v-if="impact.dates.length" class="scope">
        影响日期：{{ impact.dates.join("、") }}
      </p>
    </article>
  </section>
</template>

<style scoped>
.impact-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--danger, #dc2626);
  border-radius: 8px;
}
.impact-panel h3 { margin: 0; font-size: 15px; }
.messages { margin: 0; padding-left: 18px; font-size: 12px; color: var(--danger, #b91c1c); }
.impact { display: flex; flex-direction: column; gap: 4px; padding: 8px; border-radius: 6px; background: var(--surface, #f8fafc); }
.impact header { display: flex; align-items: center; gap: 8px; }
.badge { padding: 1px 8px; border-radius: 999px; font-size: 11px; background: var(--primary-weak); color: var(--primary); }
.suggestion { margin: 0; font-size: 13px; }
.scope { margin: 0; font-size: 12px; color: var(--muted); word-break: break-all; }
</style>