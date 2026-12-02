<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import * as api from "../api/workforce";
import { useWorkforceStore } from "../stores/workforce";
import { askConfirm, askPrompt } from "../services/dialog";
import { leaveImpactText, leaveStatusText, validateLeaveForm } from "./workforce/leaveLogic";
import {
  canCancel,
  canTargetDecide,
  swapKindText,
  swapStatusText,
  swapViolationText,
} from "./workforce/swapLogic";

const store = useWorkforceStore();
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

const teammates = ref<api.Teammate[]>([]);
const swapItems = ref<api.SwapRequestItem[]>([]);
const swapListError = ref("");
const swapOpen = ref(false);
const swapSource = ref<{ date: string; shift_id: string } | null>(null);
const swapKind = ref<"swap" | "giveaway">("swap");
const swapTargetId = ref("");
const swapTargetKey = ref("");
const swapReason = ref("");
const swapErrors = ref<string[]>([]);
const swapNotice = ref("");
const swapSubmitting = ref(false);
const swapActingId = ref("");

const myEmployeeId = computed(() => store.profile?.employee_id ?? null);
const selectedTeammate = computed(
  () => teammates.value.find((item) => item.employee_id === swapTargetId.value) ?? null,
);
const targetShiftOptions = computed(() =>
  (selectedTeammate.value?.assignments ?? []).filter(
    (item) =>
      !swapSource.value ||
      item.date !== swapSource.value.date ||
      item.shift_id !== swapSource.value.shift_id,
  ),
);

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

async function loadSwaps(): Promise<void> {
  swapListError.value = "";
  try {
    swapItems.value = (await api.mySwapRequests()).items;
  } catch (e) {
    swapItems.value = [];
    swapListError.value = e instanceof Error ? e.message : "换班记录加载失败";
  }
}

async function loadTeammates(): Promise<void> {
  try {
    teammates.value = (await api.listTeammates()).items;
  } catch {
    teammates.value = [];
  }
}

function openSwap(item: { date: string; shift_id: string }): void {
  swapOpen.value = true;
  swapSource.value = { date: item.date, shift_id: item.shift_id };
  swapKind.value = "swap";
  swapTargetId.value = teammates.value[0]?.employee_id ?? "";
  swapTargetKey.value = "";
  swapReason.value = "";
  swapErrors.value = [];
  swapNotice.value = "";
}

function closeSwap(): void {
  swapOpen.value = false;
  swapSource.value = null;
  swapErrors.value = [];
}

function onSwapKindChange(): void {
  if (swapKind.value === "giveaway") swapTargetKey.value = "";
  swapErrors.value = [];
}

function onSwapTargetChange(): void {
  swapTargetKey.value = "";
}

async function submitSwap(): Promise<void> {
  swapErrors.value = [];
  swapNotice.value = "";
  const publication = schedule.value?.publication;
  if (!publication || !swapSource.value) {
    swapErrors.value = ["请从我的班表中选择要调整的班次"];
    return;
  }
  if (!swapTargetId.value) {
    swapErrors.value = ["请选择同事"];
    return;
  }
  if (swapKind.value === "swap" && !swapTargetKey.value) {
    swapErrors.value = ["请选择对方要交换的班次"];
    return;
  }
  const payload: Parameters<typeof api.submitSwapRequest>[0] = {
    publication_id: publication.id,
    kind: swapKind.value,
    target_employee_id: swapTargetId.value,
    date: swapSource.value.date,
    shift_id: swapSource.value.shift_id,
    reason: swapReason.value.trim(),
  };
  if (swapKind.value === "swap" && swapTargetKey.value) {
    const [targetDate, targetShift] = swapTargetKey.value.split("|");
    payload.target_date = targetDate;
    payload.target_shift_id = targetShift;
  }
  swapSubmitting.value = true;
  try {
    await api.submitSwapRequest(payload);
    swapNotice.value = "已提交，等待对方确认";
    swapOpen.value = false;
    swapSource.value = null;
    await loadSwaps();
  } catch (e) {
    swapErrors.value =
      e instanceof api.WorkforceApiError && e.violations.length
        ? e.violations.map((item) => item.message)
        : [e instanceof Error ? e.message : "提交失败"];
  } finally {
    swapSubmitting.value = false;
  }
}

async function acceptSwap(item: api.SwapRequestItem): Promise<void> {
  if (swapActingId.value) return;
  swapActingId.value = item.id;
  swapListError.value = "";
  try {
    await api.decideSwapTarget(item.id, "accept");
    await loadSwaps();
    swapNotice.value = "已同意，等待主管审批";
  } catch (e) {
    swapListError.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    swapActingId.value = "";
  }
}

async function rejectSwap(item: api.SwapRequestItem): Promise<void> {
  if (swapActingId.value) return;
  const note = await askPrompt("拒绝说明（可选）", "", { title: "拒绝换班", placeholder: "可留空" });
  if (note === null) return;
  swapActingId.value = item.id;
  swapListError.value = "";
  try {
    await api.decideSwapTarget(item.id, "reject", note);
    await loadSwaps();
    swapNotice.value = "已拒绝";
  } catch (e) {
    swapListError.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    swapActingId.value = "";
  }
}

async function cancelSwap(item: api.SwapRequestItem): Promise<void> {
  if (swapActingId.value) return;
  if (!(await askConfirm("撤回这条换班申请？", { title: "撤回申请" }))) return;
  swapActingId.value = item.id;
  swapListError.value = "";
  try {
    await api.cancelSwapRequest(item.id);
    await loadSwaps();
    swapNotice.value = "已撤回";
  } catch (e) {
    swapListError.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    swapActingId.value = "";
  }
}

function counterpartName(item: api.SwapRequestItem): string {
  const other =
    item.requester.employee_id === myEmployeeId.value ? item.target : item.requester;
  return other.employee_name || other.employee_no || other.employee_id;
}

onMounted(() => {
  void load();
  void loadCalendar();
  void loadLeaves();
  void loadSwaps();
  void loadTeammates();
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
          <li v-for="item in schedule.assignments" :key="item.id" class="shift-row">
            <span>{{ item.date }} · {{ item.start_time }}–{{ item.end_time }}</span>
            <button type="button" class="btn small" @click="openSwap(item)">
              换班/转让
            </button>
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
    <div class="swap card">
      <h3>换班 / 转让</h3>
      <p v-if="!schedule?.publication" class="hint">暂无已发布班表，无法发起换班</p>
      <template v-else-if="swapOpen && swapSource">
        <p class="hint">
          调整我的班次：{{ swapSource.date }} · {{ swapSource.shift_id }}
        </p>
        <div class="leave-form">
          <label class="field">
            类型
            <select v-model="swapKind" class="input" @change="onSwapKindChange">
              <option value="swap">换班</option>
              <option value="giveaway">转让</option>
            </select>
          </label>
          <label class="field">
            同事
            <select v-model="swapTargetId" class="input" @change="onSwapTargetChange">
              <option value="">请选择</option>
              <option v-for="mate in teammates" :key="mate.employee_id" :value="mate.employee_id">
                {{ mate.display_name }}（{{ mate.employee_no }}）
              </option>
            </select>
          </label>
          <label v-if="swapKind === 'swap'" class="field">
            对方班次
            <select v-model="swapTargetKey" class="input">
              <option value="">请选择</option>
              <option
                v-for="shift in targetShiftOptions"
                :key="`${shift.date}|${shift.shift_id}`"
                :value="`${shift.date}|${shift.shift_id}`"
              >
                {{ shift.date }} · {{ shift.shift_id }}（{{ shift.start_time }}–{{ shift.end_time }}）
              </option>
            </select>
          </label>
          <label class="field">
            原因
            <input
              v-model="swapReason"
              class="input"
              maxlength="300"
              placeholder="例如：那天有事"
            />
          </label>
          <button class="btn btn-primary" :disabled="swapSubmitting" @click="submitSwap">
            提交
          </button>
          <button class="btn" :disabled="swapSubmitting" @click="closeSwap">取消</button>
        </div>
        <p v-if="swapKind === 'swap' && selectedTeammate && !targetShiftOptions.length" class="hint">
          该同事在当前版本没有可交换的班次，可改用「转让」
        </p>
      </template>
      <p v-else class="hint">在「我的班表」选择班次后可发起换班或转让</p>
      <ul v-if="swapErrors.length" class="form-error">
        <li v-for="item in swapErrors" :key="item">{{ item }}</li>
      </ul>
      <p v-if="swapNotice" class="hint" role="status">{{ swapNotice }}</p>
      <p v-if="swapListError" class="form-error">{{ swapListError }}</p>
      <ul v-if="swapItems.length" class="list">
        <li v-for="item in swapItems" :key="item.id">
          {{ swapKindText(item.kind) }} · {{ item.date }} {{ item.shift_id }}
          <span v-if="item.kind === 'swap'">
            ↔ {{ item.target_date }} {{ item.target_shift_id }}
          </span>
          · 对方：{{ counterpartName(item) }} · {{ swapStatusText(item.status) }}
          <span v-if="item.target_note" class="hint">（{{ item.target_note }}）</span>
          <span v-if="item.approver_note" class="hint">（{{ item.approver_note }}）</span>
          <span v-if="swapViolationText(item.validation)" class="form-error">
            {{ swapViolationText(item.validation) }}
          </span>
          <span class="actions" v-if="canTargetDecide(item, myEmployeeId)">
            <button
              type="button"
              class="btn small primary"
              :disabled="!!swapActingId"
              @click="acceptSwap(item)"
            >
              接受
            </button>
            <button
              type="button"
              class="btn small"
              :disabled="!!swapActingId"
              @click="rejectSwap(item)"
            >
              拒绝
            </button>
          </span>
          <span class="actions" v-else-if="canCancel(item, myEmployeeId)">
            <button
              type="button"
              class="btn small"
              :disabled="!!swapActingId"
              @click="cancelSwap(item)"
            >
              撤回
            </button>
          </span>
        </li>
      </ul>
      <p v-else class="hint">暂无换班申请</p>
    </div>
  </section>
</template>

<style scoped>
h1 { margin: 0 0 12px; font-size: 18px; }
.list { padding-left: 18px; line-height: 1.9; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.leave-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.leave-form .field { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
.shift-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.btn.small { padding: 2px 8px; font-size: 12px; }
</style>
