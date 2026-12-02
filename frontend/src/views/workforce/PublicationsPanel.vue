<script setup lang="ts">
import { computed, ref, watch } from "vue";
import * as api from "../../api/workforce";
import { buildPrintGrid } from "./publicationGrid";
import { canRemind } from "./operationsLogic";
import { askConfirm } from "../../services/dialog";
import CostCoveragePanel from "./CostCoveragePanel.vue";
import GapPanel from "./GapPanel.vue";

const props = defineProps<{ teamId: string }>();

const publications = ref<api.Publication[]>([]);
const selectedId = ref("");
const detail = ref<api.PublicationDetail | null>(null);
const loading = ref(false);
const error = ref("");
let requestToken = 0;
let detailToken = 0;

const statusLabels: Record<string, string> = {
  pending: "待确认",
  confirmed: "已确认",
  declined: "已拒绝",
};

const selected = computed(
  () => publications.value.find((item) => item.id === selectedId.value) ?? null,
);

// 上一版有班次、新版没有的员工只有确认行、没有 assignment，需要单独提示。
const unassigned = computed(() => {
  if (!detail.value) return [];
  const assigned = new Set(detail.value.assignments.map((item) => item.employee_id));
  return detail.value.confirmations.filter((item) => !assigned.has(item.employee_id));
});

function message(e: unknown): string {
  return e instanceof Error ? e.message : "加载失败";
}

const counts = computed(() => {
  const base = { pending: 0, confirmed: 0, declined: 0 };
  for (const row of detail.value?.confirmations ?? []) {
    if (row.status in base) base[row.status] += 1;
  }
  return base;
});
const remindable = computed(() => canRemind(detail.value, counts.value));
const reminding = ref(false);
const reminderMessage = ref("");
const skippedNoAccount = ref(0);

function resetReminderState(): void {
  reminderMessage.value = "";
  skippedNoAccount.value = 0;
  reminding.value = false;
}

async function remind(): Promise<void> {
  const current = detail.value;
  if (!current || !remindable.value || reminding.value) {
    return;
  }
  if (!(await askConfirm(`给 ${counts.value.pending} 位未确认员工发送站内提醒？`, { title: "批量催办" }))) return;
  const token = detailToken;
  reminding.value = true;
  error.value = "";
  reminderMessage.value = "";
  skippedNoAccount.value = 0;
  try {
    const data = await api.sendReminders(current.id);
    if (token !== detailToken) return;
    reminderMessage.value = data.message;
    skippedNoAccount.value = data.skipped_no_account;
  } catch (e) {
    if (token === detailToken) error.value = message(e);
  } finally {
    if (token === detailToken) reminding.value = false;
  }
}

async function copyReminder(): Promise<void> {
  await navigator.clipboard.writeText(reminderMessage.value);
}

const grid = computed(() => (detail.value ? buildPrintGrid(detail.value) : null));

async function exportCsv(): Promise<void> {
  const current = detail.value;
  if (!current) return;
  error.value = "";
  try {
    const blob = await api.downloadPublicationCsv(current.id);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `schedule-${current.id}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    error.value = message(e);
  }
}

function printPage(): void {
  window.print();
}

async function loadDetail(publicationId: string): Promise<void> {
  const token = ++detailToken;
  resetReminderState();
  if (!publicationId) {
    detail.value = null;
    return;
  }
  const data = await api.getPublication(publicationId);
  if (token === detailToken) detail.value = data;
}

async function load(): Promise<void> {
  const token = ++requestToken;
  error.value = "";
  if (!props.teamId) {
    publications.value = [];
    selectedId.value = "";
    detail.value = null;
    resetReminderState();
    return;
  }
  loading.value = true;
  try {
    const data = await api.listPublications(props.teamId);
    if (token !== requestToken) return;
    publications.value = data.items;
    if (!publications.value.some((item) => item.id === selectedId.value)) {
      selectedId.value = publications.value[0]?.id ?? "";
    }
    await loadDetail(selectedId.value);
  } catch (e) {
    if (token === requestToken) {
      publications.value = [];
      selectedId.value = "";
      detail.value = null;
      resetReminderState();
      error.value = message(e);
    }
  } finally {
    if (token === requestToken) loading.value = false;
  }
}

async function onSelect(event: Event): Promise<void> {
  selectedId.value = (event.target as HTMLSelectElement).value;
  error.value = "";
  try {
    await loadDetail(selectedId.value);
  } catch (e) {
    // 切版失败时清空详情，避免继续展示上一版本的统计与成本。
    detail.value = null;
    error.value = message(e);
  }
}

async function onGapFilled(result: { publication_id: string; version: number }): Promise<void> {
  await load();
  selectedId.value = result.publication_id;
  try {
    await loadDetail(selectedId.value);
  } catch (e) {
    detail.value = null;
    error.value = message(e);
  }
}

watch(
  () => props.teamId,
  () => {
    void load();
  },
  { immediate: true },
);
</script>

<template>
  <section class="publications card">
    <div class="head">
      <label class="field">
        发布记录
        <select class="input" :value="selectedId" :disabled="!publications.length" @change="onSelect">
          <option v-if="!publications.length" value="">暂无已发布班表</option>
          <option v-for="item in publications" :key="item.id" :value="item.id">
            v{{ item.version }} · {{ item.period_start }} · {{ item.days }} 天
            {{ item.status === "superseded" ? "（已替换）" : "" }}
          </option>
        </select>
      </label>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "刷新中…" : "刷新" }}
      </button>
    </div>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>

    <template v-if="detail">
      <p class="hint">
        周期 {{ detail.period_start }} 起 {{ detail.days }} 天，共
        {{ detail.assignments.length }} 个班次，状态：
        {{ detail.status === "superseded" ? "已替换" : "已发布" }}
      </p>
      <p class="hint">
        待确认 {{ counts.pending }} · 已确认 {{ counts.confirmed }} · 已拒绝 {{ counts.declined }}
      </p>
      <div class="actions">
        <button
          type="button"
          class="btn"
          :disabled="reminding || !remindable"
          @click="remind"
        >
          {{ reminding ? "发送中…" : `提醒未确认 (${counts.pending})` }}
        </button>
        <button type="button" class="btn" @click="exportCsv">导出 CSV</button>
        <button type="button" class="btn" @click="printPage">打印</button>
      </div>
      <p v-if="detail.status !== 'published'" class="hint">该版本已被替换，仅可查看，无法提醒。</p>
      <CostCoveragePanel :publication-id="detail.id" />
      <GapPanel
        v-if="detail.status === 'published'"
        :publication-id="detail.id"
        @filled="onGapFilled"
      />
      <div v-if="reminderMessage" class="reminder-box">
        <textarea class="input" rows="3" readonly :value="reminderMessage" />
        <button type="button" class="btn" @click="copyReminder">复制文案</button>
        <p v-if="skippedNoAccount" class="hint">
          另有 {{ skippedNoAccount }} 人未开通账号，未发送站内提醒。
        </p>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>员工</th>
              <th>日期</th>
              <th>班次</th>
              <th>时间</th>
              <th>确认状态</th>
              <th>备注</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in detail.assignments" :key="item.id">
              <td>{{ item.employee_name || item.employee_no || item.employee_id }}</td>
              <td>{{ item.date }}</td>
              <td>{{ item.shift_id }}</td>
              <td>{{ item.start_time }}–{{ item.end_time }}</td>
              <td>
                <span
                  v-for="row in detail.confirmations.filter(
                    (value) => value.employee_id === item.employee_id,
                  )"
                  :key="row.employee_id"
                  class="badge"
                  :class="row.status"
                >
                  {{ statusLabels[row.status] ?? row.status }}
                </span>
              </td>
              <td>
                {{
                  detail.confirmations.find((value) => value.employee_id === item.employee_id)
                    ?.reason || "—"
                }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="unassigned.length" class="removed">
        <p class="hint">本周期未排班（上一版有班次，需关注确认状态）</p>
        <ul>
          <li v-for="row in unassigned" :key="row.employee_id">
            {{ row.employee_name || row.employee_id }}
            <span class="badge" :class="row.status">{{ statusLabels[row.status] ?? row.status }}</span>
            <span v-if="row.reason">· {{ row.reason }}</span>
          </li>
        </ul>
      </div>
    </template>
    <p v-else-if="!loading && !error" class="hint">当前团队还没有发布过班表。</p>

    <div v-if="grid" class="print-area">
      <h3>{{ detail?.period_start }} 起 {{ detail?.days }} 天班表</h3>
      <table>
        <thead>
          <tr>
            <th>员工</th>
            <th v-for="date in grid.dates" :key="date">{{ date.slice(5) }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="employee in grid.employees" :key="employee.id">
            <td>{{ employee.name }}</td>
            <td v-for="date in grid.dates" :key="date">
              <span v-for="cell in grid.cells[employee.id]?.[date] ?? []" :key="cell">
                {{ cell }}<br />
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.publications { display: flex; flex-direction: column; gap: 12px; }
.head { display: flex; align-items: flex-end; gap: 12px; }
.head .field { flex: 1; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th,
td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
th { color: var(--muted); font-weight: 600; }
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: var(--surface-2, #f1f5f9);
}
.badge.confirmed { color: #15803d; background: #dcfce7; }
.badge.declined { color: #b91c1c; background: #fee2e2; }
.badge.pending { color: #b45309; background: #fef3c7; }
.removed ul { margin: 6px 0 0; padding-left: 20px; font-size: 13px; line-height: 1.8; }
.actions { display: flex; gap: 8px; }
.reminder-box { display: flex; flex-direction: column; gap: 6px; padding: 10px; border: 1px dashed var(--border); border-radius: 8px; }
.print-area { display: none; }
@media print {
  .head, .actions, .reminder-box, .table-wrap, .removed, .hint { display: none !important; }
  .print-area { display: block; }
  .print-area table { width: 100%; border-collapse: collapse; font-size: 11px; }
  .print-area th, .print-area td { border: 1px solid #999; padding: 4px; }
  @page { size: A4 landscape; margin: 10mm; }
}
</style>
