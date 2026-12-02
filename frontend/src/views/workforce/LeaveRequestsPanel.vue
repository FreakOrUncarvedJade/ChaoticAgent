<script setup lang="ts">
import { ref, watch } from "vue";
import * as api from "../../api/workforce";
import { canDecide, leaveImpactText, leaveStatusText } from "./leaveLogic";
import { askConfirm, askPrompt } from "../../services/dialog";

const props = defineProps<{ teamId: string }>();

const items = ref<api.LeaveRequestItem[]>([]);
const statusFilter = ref("");
const loading = ref(false);
const error = ref("");
const notice = ref("");
const decidingId = ref("");
let requestToken = 0;

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

async function load(): Promise<void> {
  const token = ++requestToken;
  items.value = [];
  error.value = "";
  notice.value = "";
  if (!props.teamId) return;
  loading.value = true;
  try {
    const data = await api.listLeaveRequests(props.teamId, statusFilter.value || undefined);
    if (token === requestToken) items.value = data.items;
  } catch (e) {
    if (token === requestToken) error.value = message(e);
  } finally {
    if (token === requestToken) loading.value = false;
  }
}

async function approve(request: api.LeaveRequestItem): Promise<void> {
  if (decidingId.value) return;
  if (!(await askConfirm(`批准 ${request.employee_name} ${request.start_date} 至 ${request.end_date} 的请假？`, { title: "批准请假" }))) {
    return;
  }
  error.value = "";
  decidingId.value = request.id;
  try {
    const result = await api.decideLeaveRequest(request.id, "approve");
    const text = result.revisions.length
      ? `已批准，班表更新为 ${result.revisions.map((item) => `v${item.version}`).join("、")}`
      : "已批准，不影响已发布班表";
    await load();
    notice.value = text;
  } catch (e) {
    error.value = message(e);
  } finally {
    decidingId.value = "";
  }
}

async function reject(request: api.LeaveRequestItem): Promise<void> {
  if (decidingId.value) return;
  const note = await askPrompt("拒绝理由（至少 2 个字）", "", { title: "拒绝请假", placeholder: "填写拒绝理由" });
  if (note === null) return;
  if (note.trim().length < 2) {
    error.value = "拒绝理由至少 2 个字";
    return;
  }
  error.value = "";
  decidingId.value = request.id;
  try {
    await api.decideLeaveRequest(request.id, "reject", note);
    await load();
    notice.value = "已拒绝";
  } catch (e) {
    error.value = message(e);
  } finally {
    decidingId.value = "";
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
  <section class="panel card">
    <div class="head">
      <h2>请假审批</h2>
      <div class="actions">
        <select v-model="statusFilter" @change="load">
          <option value="">全部</option>
          <option value="pending">待审批</option>
          <option value="approved">已批准</option>
          <option value="rejected">未通过</option>
        </select>
        <button type="button" class="btn" :disabled="loading" @click="load">
          {{ loading ? "加载中…" : "刷新" }}
        </button>
      </div>
    </div>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint" role="status">{{ notice }}</p>
    <p v-if="!loading && !items.length && !error" class="hint">暂无请假申请。</p>

    <table v-if="items.length" class="leaves">
      <thead>
        <tr>
          <th>员工</th>
          <th>日期</th>
          <th>原因</th>
          <th>影响</th>
          <th>状态</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.id">
          <td>{{ item.employee_name || item.employee_no || item.employee_id }}</td>
          <td>{{ item.start_date }} ~ {{ item.end_date }}</td>
          <td>{{ item.reason }}</td>
          <td>{{ leaveImpactText(item.impact) }}</td>
          <td>
            {{ leaveStatusText(item.status) }}
            <span v-if="item.decision_note" class="note">（{{ item.decision_note }}）</span>
          </td>
          <td class="actions">
            <template v-if="canDecide(item.status)">
              <button
                type="button"
                class="btn primary"
                :disabled="!!decidingId"
                @click="approve(item)"
              >
                批准
              </button>
              <button type="button" class="btn" :disabled="!!decidingId" @click="reject(item)">
                拒绝
              </button>
            </template>
            <span v-else class="hint">已处理</span>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
.panel { display: flex; flex-direction: column; gap: 12px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h2 { margin: 0; font-size: 16px; }
.actions { display: flex; align-items: center; gap: 8px; }
.leaves { width: 100%; border-collapse: collapse; font-size: 13px; }
th,
td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
th { color: var(--muted); font-weight: 600; }
.note { color: var(--muted); font-size: 12px; }
</style>
