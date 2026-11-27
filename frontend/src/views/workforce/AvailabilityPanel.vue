<script setup lang="ts">
import { reactive, ref, watch } from "vue";
import * as api from "../../api/workforce";

const props = defineProps<{ employees: api.Employee[]; employeeId: string }>();
const emit = defineEmits<{ employee: [id: string] }>();

function isoDate(offsetDays = 0): string {
  const date = new Date();
  date.setDate(date.getDate() + offsetDays);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

const form = reactive({
  start_date: isoDate(0),
  end_date: isoDate(6),
  kind: "unavailable" as api.Availability["kind"],
  start_time: "",
  end_time: "",
  note: "",
});
const items = ref<api.Availability[]>([]);
const error = ref("");
const notice = ref("");
const loading = ref(false);
const saving = ref(false);
let loadToken = 0;

const KIND_LABELS: Record<string, string> = {
  unavailable: "不可用（请假）",
  preferred: "偏好（希望上班）",
};

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

function dateRange(row: api.Availability): string {
  return row.start_date === row.end_date ? row.start_date : `${row.start_date} ~ ${row.end_date}`;
}

function timeRange(row: api.Availability): string {
  return row.start_time && row.end_time ? `${row.start_time}-${row.end_time}` : "全天";
}

async function load(): Promise<void> {
  const token = ++loadToken;
  error.value = "";
  items.value = [];
  loading.value = false;
  if (!props.employeeId || !form.start_date || !form.end_date) return;
  if (form.end_date < form.start_date) return;
  loading.value = true;
  try {
    const data = await api.listAvailability(props.employeeId, form.start_date, form.end_date);
    if (token !== loadToken) return;
    items.value = data.items;
  } catch (e) {
    if (token !== loadToken) return;
    items.value = [];
    error.value = message(e);
  } finally {
    if (token === loadToken) loading.value = false;
  }
}

function onEmployeeChange(event: Event): void {
  emit("employee", (event.target as HTMLSelectElement).value);
}

async function create(): Promise<void> {
  error.value = "";
  notice.value = "";
  if (!props.employeeId) {
    error.value = "请先选择员工";
    return;
  }
  if (form.end_date < form.start_date) {
    error.value = "结束日期不能早于开始日期";
    return;
  }
  if ((form.start_time === "") !== (form.end_time === "")) {
    error.value = "开始与结束时间需同时填写";
    return;
  }
  if (form.start_time && form.end_time && form.start_time >= form.end_time) {
    error.value = "开始时间必须早于结束时间";
    return;
  }
  saving.value = true;
  try {
    await api.createAvailability({
      employee_id: props.employeeId,
      start_date: form.start_date,
      end_date: form.end_date,
      start_time: form.start_time || undefined,
      end_time: form.end_time || undefined,
      kind: form.kind,
      note: form.note.trim() || undefined,
    });
    form.start_time = "";
    form.end_time = "";
    form.note = "";
    notice.value = "已提交偏好记录";
    await load();
  } catch (e) {
    error.value = message(e);
  } finally {
    saving.value = false;
  }
}

watch(
  () => [props.employeeId, form.start_date, form.end_date] as const,
  () => {
    void load();
  },
  { immediate: true },
);
</script>

<template>
  <div class="availability-panel">
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint notice">{{ notice }}</p>

    <p v-if="!employees.length" class="hint">该团队暂无员工，请先在「员工」页签新增。</p>

    <template v-else>
      <div class="query card">
        <label class="field">
          员工
          <select class="input" :value="employeeId" @change="onEmployeeChange">
            <option disabled value="">请选择员工</option>
            <option v-for="employee in employees" :key="employee.id" :value="employee.id">
              {{ employee.employee_no }} {{ employee.display_name }}
            </option>
          </select>
        </label>
        <label class="field">
          开始日期
          <input v-model="form.start_date" class="input" type="date" />
        </label>
        <label class="field">
          结束日期
          <input v-model="form.end_date" class="input" type="date" />
        </label>
      </div>

      <form class="create-form card" @submit.prevent="create">
        <h3>登记不可用或偏好</h3>
        <div class="grid">
          <label class="field">
            类型
            <select v-model="form.kind" class="input">
              <option value="unavailable">不可用（请假）</option>
              <option value="preferred">偏好（希望上班）</option>
            </select>
          </label>
          <label class="field">
            开始时间（可选）
            <input v-model="form.start_time" class="input" type="time" step="1800" />
          </label>
          <label class="field">
            结束时间（可选）
            <input v-model="form.end_time" class="input" type="time" step="1800" />
          </label>
          <label class="field">
            备注（可选）
            <input v-model="form.note" class="input" maxlength="300" placeholder="例如 家中有事" />
          </label>
        </div>
        <p class="hint">时间留空表示全天；时间需对齐 30 分钟网格。</p>
        <button class="btn btn-primary" type="submit" :disabled="saving || !employeeId">
          {{ saving ? "提交中…" : "提交" }}
        </button>
      </form>

      <div class="list">
        <div class="section-head">
          <h3>已登记记录</h3>
          <span v-if="loading" class="hint">加载中…</span>
        </div>
        <p v-if="!loading && !items.length" class="hint">所选区间内暂无记录。</p>
        <table v-if="items.length" class="table">
          <thead>
            <tr>
              <th>日期</th>
              <th>时间</th>
              <th>类型</th>
              <th>备注</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in items" :key="row.id">
              <td>{{ dateRange(row) }}</td>
              <td>{{ timeRange(row) }}</td>
              <td>{{ KIND_LABELS[row.kind] ?? row.kind }}</td>
              <td>{{ row.note || "—" }}</td>
              <td>{{ row.status === "active" ? "生效中" : "已取消" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<style scoped>
.availability-panel { display: flex; flex-direction: column; gap: 14px; }
.query { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; padding: 14px 20px; }
.create-form { display: flex; flex-direction: column; gap: 12px; }
.create-form h3, .section-head h3 { margin: 0; font-size: 15px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.list { display: flex; flex-direction: column; gap: 8px; }
.section-head { display: flex; align-items: center; justify-content: space-between; }
.table { width: 100%; border-collapse: collapse; font-size: 14px; }
.table th, .table td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
.table th { color: var(--muted); font-weight: 600; background: var(--surface-alt); }
.notice { color: var(--success); margin: 0; }
</style>
