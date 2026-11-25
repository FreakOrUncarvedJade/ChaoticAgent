<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";
import ReviewBar from "../components/ReviewBar.vue";
import ScheduleGrid from "../components/ScheduleGrid.vue";
import { useSessionStore } from "../stores/session";
import type { Assignment } from "../types";

const store = useSessionStore();
const requirement = ref("");
const template = ref("call_center");

function formatDate(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

const employees = computed(() => {
  if (store.problem) return store.problem.employees.map((e) => e.id);
  return [...new Set(store.assignments.map((a) => a.employee_id))];
});

const dates = computed(() => {
  if (store.problem) {
    const start = new Date(`${store.problem.horizon.start}T00:00:00`);
    return Array.from({ length: store.problem.horizon.days }, (_, i) => {
      const date = new Date(start);
      date.setDate(date.getDate() + i);
      return formatDate(date);
    });
  }
  return [...new Set(store.assignments.map((a) => a.date))].sort();
});

const gate = computed(() => store.pendingGate);

async function onStart() {
  if (!requirement.value.trim() || store.starting) return;
  await store.start(requirement.value.trim(), template.value);
}

async function onSubmit(payload: { decision: "approve" | "reject"; comment?: string }) {
  if (!gate.value) return;
  await store.submitReview(gate.value.gate, payload);
}

function onToggleLock(value: Assignment) {
  store.toggleLock(value);
}

onBeforeUnmount(() => store.stop());
</script>

<template>
  <section class="schedule-view">
    <form class="start-form" @submit.prevent="onStart">
      <label>
        排班需求
        <textarea
          v-model="requirement"
          rows="3"
          placeholder="例如：客服中心下周每天需要早中晚三班，每人每周不超过 5 天，尽量均衡……"
        />
      </label>
      <label>
        模板
        <select v-model="template">
          <option value="call_center">呼叫中心</option>
          <option value="hospital">医院</option>
          <option value="chain_store">连锁门店</option>
        </select>
      </label>
      <div class="actions">
        <button type="submit" :disabled="store.starting || !requirement.trim()">开始排班</button>
        <button type="button" :disabled="!store.sessionId" @click="store.cancel()">取消</button>
      </div>
    </form>

    <p v-if="store.error" class="error">{{ store.error }}</p>
    <p v-if="store.streamError" class="warn">{{ store.streamError }}</p>
    <p v-if="store.jobError" class="error">
      任务失败（{{ store.jobError.code }}）：{{ store.jobError.message }}
    </p>

    <div v-if="store.sessionId" class="status">
      <span>会话：{{ store.sessionId }}</span>
      <span>阶段：{{ store.stage || "—" }}</span>
      <span>状态：{{ store.status ?? "—" }}</span>
      <span>进度：{{ store.progress }}%</span>
      <span v-if="store.message">{{ store.message }}</span>
    </div>

    <ScheduleGrid
      v-if="employees.length && dates.length"
      :employees="employees"
      :dates="dates"
      :assignments="store.assignments"
      :locked="store.locks"
      @toggle-lock="onToggleLock"
    />

    <ReviewBar v-if="gate" :gate="gate" :submitting="store.submitting" @submit="onSubmit" />
  </section>
</template>

<style scoped>
.schedule-view { display: flex; flex-direction: column; gap: 12px; }
.start-form { display: flex; flex-direction: column; gap: 8px; padding: 16px; border: 1px solid #e5e7eb; border-radius: 8px; background: #fff; font-size: 13px; }
.start-form label { display: flex; flex-direction: column; gap: 4px; }
.start-form textarea, .start-form select { padding: 6px 8px; border: 1px solid #d1d5db; border-radius: 6px; font: inherit; }
.actions { display: flex; gap: 8px; }
button { padding: 6px 16px; border: 1px solid #d1d5db; border-radius: 6px; background: #fff; cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.status { display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; color: #475569; }
.error { color: #b91c1c; }
.warn { color: #b45309; }
</style>
