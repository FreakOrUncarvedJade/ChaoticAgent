<script setup lang="ts">
import { reactive, ref } from "vue";
import * as api from "../../api/workforce";
import { toEmployeePayload, validateEmployeeForm } from "./employeeForm";
import { askConfirm } from "../../services/dialog";

const props = defineProps<{ teamId: string; employees: api.Employee[] }>();
const emit = defineEmits<{ changed: [] }>();

const form = reactive({
  employee_no: "",
  display_name: "",
  skills: "",
  attributes: "",
  hourly_cost: 20,
  max_weekly_hours: 40,
});
const error = ref("");
const notice = ref("");
const inviteResult = ref("");
const creating = ref(false);
const invitingId = ref("");
const resettingId = ref("");

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

function resetForm(): void {
  form.employee_no = "";
  form.display_name = "";
  form.skills = "";
  form.attributes = "";
  form.hourly_cost = 20;
  form.max_weekly_hours = 40;
}

async function create(): Promise<void> {
  error.value = "";
  notice.value = "";
  inviteResult.value = "";
  if (!props.teamId) {
    error.value = "请先选择团队";
    return;
  }
  const issue = validateEmployeeForm(form);
  if (issue) {
    error.value = issue;
    return;
  }
  const payload = toEmployeePayload(form, props.teamId);
  creating.value = true;
  try {
    await api.createEmployee(payload);
    notice.value = `已新增员工 ${payload.display_name}`;
    resetForm();
    emit("changed");
  } catch (e) {
    error.value = message(e);
  } finally {
    creating.value = false;
  }
}

async function invite(id: string): Promise<void> {
  if (invitingId.value) return;
  error.value = "";
  notice.value = "";
  inviteResult.value = "";
  invitingId.value = id;
  try {
    const data = await api.inviteEmployee(id);
    inviteResult.value = `账号 ${data.username}，临时密码 ${data.temporary_password}（只显示一次，请立即转交员工）`;
    emit("changed");
  } catch (e) {
    error.value = message(e);
  } finally {
    invitingId.value = "";
  }
}

async function resetCalendar(id: string): Promise<void> {
  if (!(await askConfirm("重置后旧日历链接立即失效，确认重置？", { danger: true, title: "重置日历链接" }))) return;
  error.value = "";
  inviteResult.value = "";
  resettingId.value = id;
  try {
    const data = await api.resetCalendarToken(id);
    inviteResult.value = `新日历链接：${window.location.origin}${data.url}`;
  } catch (e) {
    error.value = message(e);
  } finally {
    resettingId.value = "";
  }
}
</script>

<template>
  <div class="employees-panel">
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint notice">{{ notice }}</p>
    <p v-if="inviteResult" class="hint invite">{{ inviteResult }}</p>

    <p v-if="!teamId" class="hint">请先选择团队。</p>
    <p v-else-if="!employees.length" class="hint">该团队暂无员工，请在下方新增。</p>

    <table v-if="employees.length" class="table">
      <thead>
        <tr>
          <th>工号</th>
          <th>姓名</th>
          <th>技能</th>
          <th>时薪</th>
          <th>周工时上限</th>
          <th>账号</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in employees" :key="row.id">
          <td>{{ row.employee_no }}</td>
          <td>{{ row.display_name }}</td>
          <td>{{ row.skills.length ? row.skills.join(" / ") : "—" }}</td>
          <td>{{ row.hourly_cost }}</td>
          <td>{{ row.max_weekly_hours }}</td>
          <td>{{ row.user_id ? "已开通" : "未开通" }}</td>
          <td>
            <button
              v-if="!row.user_id"
              type="button"
              class="btn btn-sm"
              :disabled="Boolean(invitingId)"
              @click="invite(row.id)"
            >
              {{ invitingId === row.id ? "开通中…" : "开通账号" }}
            </button>
            <button
              v-if="row.user_id"
              type="button"
              class="btn btn-sm"
              :disabled="Boolean(resettingId)"
              @click="resetCalendar(row.id)"
            >
              {{ resettingId === row.id ? "重置中…" : "重置日历" }}
            </button>
          </td>
        </tr>
      </tbody>
    </table>

    <form class="create-form" @submit.prevent="create">
      <h3>新增员工</h3>
      <div class="grid">
        <label class="field">
          工号
          <input v-model="form.employee_no" class="input" maxlength="40" placeholder="例如 E001" required />
        </label>
        <label class="field">
          姓名
          <input v-model="form.display_name" class="input" maxlength="80" placeholder="例如 张三" required />
        </label>
        <label class="field">
          技能（逗号分隔）
          <input v-model="form.skills" class="input" placeholder="例如 cashier, barista" />
        </label>
        <label class="field">
          维度属性（如 门店=A）
          <input v-model="form.attributes" class="input" placeholder="例如 门店=A, 等级=3" />
        </label>
        <label class="field">
          时薪
          <input v-model.number="form.hourly_cost" class="input" type="number" min="0" step="0.5" />
        </label>
        <label class="field">
          周工时上限
          <input v-model.number="form.max_weekly_hours" class="input" type="number" min="0" step="1" />
        </label>
      </div>
      <p class="hint">工号仅支持字母、数字与 _ . -；账号需开通后员工方可登录。</p>
      <button class="btn btn-primary" type="submit" :disabled="creating || !teamId">
        {{ creating ? "新增中…" : "新增员工" }}
      </button>
    </form>
  </div>
</template>

<style scoped>
.employees-panel { display: flex; flex-direction: column; gap: 14px; }
.table { width: 100%; border-collapse: collapse; font-size: 14px; }
.table th, .table td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
.table th { color: var(--muted); font-weight: 600; background: var(--surface-alt); }
.create-form { display: flex; flex-direction: column; gap: 12px; margin-top: 8px; }
.create-form h3 { margin: 0; font-size: 15px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.btn-sm { padding: 4px 10px; font-size: 12px; border-radius: 6px; }
.notice { color: var(--success); margin: 0; }
.invite { margin: 0; color: var(--primary); }
</style>
