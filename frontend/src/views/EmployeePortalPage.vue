<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import * as api from "../api/workforce";

const schedule = ref<api.MySchedule | null>(null);
const reason = ref("");
const message = ref("");
const error = ref("");
const submitting = ref(false);

const STATUS_LABELS: Record<string, string> = {
  pending: "待确认",
  confirmed: "已确认",
  declined: "已拒绝",
};

const confirmationLabel = computed(() => {
  const status = schedule.value?.confirmation?.status;
  if (!status) return "";
  return STATUS_LABELS[status] ?? status;
});

async function load() {
  try {
    schedule.value = await api.mySchedule();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "加载失败";
  }
}

async function respond(action: "confirm" | "decline") {
  if (!schedule.value?.publication || submitting.value) return;
  message.value = "";
  error.value = "";
  submitting.value = true;
  try {
    await api.respondConfirmation(schedule.value.publication.id, action, reason.value);
    message.value = action === "confirm" ? "已确认" : "已提交，主管会跟进";
    reason.value = "";
    await load();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "提交失败";
  } finally {
    submitting.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="card">
    <h1>我的班表</h1>
    <p v-if="error" class="form-error">{{ error }}</p>
    <p v-if="message" class="hint">{{ message }}</p>
    <p v-if="!schedule?.publication" class="hint">暂无已发布班表</p>
    <template v-else>
      <p class="hint">
        版本 {{ schedule.publication.version }} · {{ schedule.publication.period_start }} 起
        {{ schedule.publication.days }} 天
      </p>
      <ul class="list">
        <li v-for="item in schedule.assignments" :key="item.id">
          {{ item.date }} · {{ item.start_time }}–{{ item.end_time }}
        </li>
      </ul>
      <p v-if="!schedule.assignments.length" class="hint">本版本没有分配给你的班次</p>
      <div v-if="schedule.confirmation?.status === 'pending'" class="actions">
        <button class="btn btn-primary" :disabled="submitting" @click="respond('confirm')">
          确认班表
        </button>
        <input v-model="reason" class="input" placeholder="拒绝原因（至少 4 个字）" />
        <button class="btn" :disabled="submitting" @click="respond('decline')">
          有冲突，提交修改
        </button>
      </div>
      <p v-else-if="schedule.confirmation" class="hint">当前状态：{{ confirmationLabel }}</p>
    </template>
  </section>
</template>

<style scoped>
h1 { margin: 0 0 12px; font-size: 18px; }
.list { padding-left: 18px; line-height: 1.9; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
</style>
