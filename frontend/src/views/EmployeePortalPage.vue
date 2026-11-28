<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import * as api from "../api/workforce";
import { leaveImpactText, leaveStatusText, validateLeaveForm } from "./workforce/leaveLogic";

const schedule = ref<api.MySchedule | null>(null);
const reason = ref("");
const message = ref("");
const error = ref("");
const loading = ref(false);
const submitting = ref(false);
const calendarUrl = ref("");
const calendarError = ref("");
const leaveStart = ref("");
const leaveEnd = ref("");
const leaveReason = ref("");
const leaveErrors = ref<string[]>([]);
const leaveNotice = ref("");
const leaveSubmitting = ref(false);
const leaveItems = ref<api.LeaveRequestItem[]>([]);
const leaveListError = ref("");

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
  loading.value = true;
  message.value = "";
  error.value = "";
  try {
    schedule.value = await api.mySchedule();
  } catch (err) {
    schedule.value = null;
    error.value = err instanceof Error ? err.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

async function respond(action: "confirm" | "decline") {
  if (!schedule.value?.publication || submitting.value) return;
  const trimmedReason = reason.value.trim();
  message.value = "";
  error.value = "";
  if (action === "decline" && trimmedReason.length < 4) {
    error.value = "拒绝原因至少 4 个字";
    return;
  }
  submitting.value = true;
  try {
    await api.respondConfirmation(schedule.value.publication.id, action, trimmedReason);
    reason.value = "";
    await load();
    if (!error.value) {
      message.value = action === "confirm" ? "已确认" : "已提交，主管会跟进";
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : "提交失败";
  } finally {
    submitting.value = false;
  }
}

async function loadCalendar(): Promise<void> {
  calendarError.value = "";
  try {
    const data = await api.myCalendarUrl();
    calendarUrl.value = `${window.location.origin}${data.url}`;
  } catch (e) {
    calendarError.value = e instanceof Error ? e.message : "日历订阅不可用";
  }
}

async function copyCalendar(): Promise<void> {
  await navigator.clipboard.writeText(calendarUrl.value);
}

function localToday(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

async function loadLeaves(): Promise<void> {
  leaveListError.value = "";
  try {
    leaveItems.value = (await api.myLeaveRequests()).items;
  } catch (e) {
    leaveItems.value = [];
    leaveListError.value = e instanceof Error ? e.message : "请假记录加载失败";
  }
}

async function submitLeave(): Promise<void> {
  leaveErrors.value = validateLeaveForm(
    { start: leaveStart.value, end: leaveEnd.value, reason: leaveReason.value },
    localToday(),
  );
  leaveNotice.value = "";
  if (leaveErrors.value.length) return;
  leaveSubmitting.value = true;
  try {
    const created = await api.submitLeaveRequest({
      start_date: leaveStart.value,
      end_date: leaveEnd.value,
      reason: leaveReason.value.trim(),
    });
    leaveNotice.value = `已提交，${leaveImpactText(created.impact)}`;
    leaveStart.value = "";
    leaveEnd.value = "";
    leaveReason.value = "";
    await loadLeaves();
  } catch (e) {
    leaveErrors.value = [e instanceof Error ? e.message : "提交失败"];
  } finally {
    leaveSubmitting.value = false;
  }
}

onMounted(() => {
  void load();
  void loadCalendar();
  void loadLeaves();
});
</script>

<template>
  <section class="card">
    <h1>我的班表</h1>
    <p v-if="loading" class="hint">加载中…</p>
    <p v-else-if="error" class="form-error">{{ error }}</p>
    <div v-if="error && !loading" class="actions">
      <button class="btn" @click="load()">重试</button>
    </div>
    <p v-if="message && !loading" class="hint">{{ message }}</p>
    <template v-if="!loading && !error">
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
          <input
            v-model="reason"
            class="input"
            :disabled="submitting"
            placeholder="拒绝原因（至少 4 个字）"
          />
          <button class="btn" :disabled="submitting" @click="respond('decline')">
            有冲突，提交修改
          </button>
        </div>
        <p v-else-if="schedule.confirmation" class="hint">当前状态：{{ confirmationLabel }}</p>
      </template>
    </template>
    <div class="calendar card">
      <h3>订阅日历</h3>
      <p v-if="calendarError" class="form-error">{{ calendarError }}</p>
      <template v-else-if="calendarUrl">
        <input class="input" :value="calendarUrl" readonly />
        <div class="actions">
          <button type="button" class="btn" @click="copyCalendar">复制订阅链接</button>
        </div>
        <p class="hint">
          订阅包含所有未结束的已发布班表，新版本自动更新；链接等同密码，泄露后请联系主管重置
        </p>
      </template>
    </div>
    <div class="leave card">
      <h3>请假</h3>
      <div class="leave-form">
        <label class="field">
          开始日期
          <input v-model="leaveStart" class="input" type="date" />
        </label>
        <label class="field">
          结束日期
          <input v-model="leaveEnd" class="input" type="date" />
        </label>
        <label class="field">
          原因
          <input
            v-model="leaveReason"
            class="input"
            maxlength="300"
            placeholder="例如：家中有事"
          />
        </label>
        <button class="btn btn-primary" :disabled="leaveSubmitting" @click="submitLeave">
          提交请假
        </button>
      </div>
      <ul v-if="leaveErrors.length" class="form-error">
        <li v-for="item in leaveErrors" :key="item">{{ item }}</li>
      </ul>
      <p v-if="leaveNotice" class="hint" role="status">{{ leaveNotice }}</p>
      <p v-if="leaveListError" class="form-error">{{ leaveListError }}</p>
      <ul v-if="leaveItems.length" class="list">
        <li v-for="item in leaveItems" :key="item.id">
          {{ item.start_date }} ~ {{ item.end_date }} · {{ leaveStatusText(item.status) }}
          <span v-if="item.decision_note" class="hint">（{{ item.decision_note }}）</span>
        </li>
      </ul>
      <p v-else class="hint">暂无请假申请</p>
    </div>
  </section>
</template>

<style scoped>
h1 { margin: 0 0 12px; font-size: 18px; }
.list { padding-left: 18px; line-height: 1.9; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.leave-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.leave-form .field { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
</style>
