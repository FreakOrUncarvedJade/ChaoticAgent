<script setup lang="ts">
import { ref, watch } from "vue";
import * as api from "../../api/workforce";
import { swapKindText, swapStatusText, swapViolationText } from "./swapLogic";
import { askConfirm, askPrompt } from "../../services/dialog";

const props = defineProps<{ teamId: string }>();

const items = ref<api.SwapRequestItem[]>([]);
const statusFilter = ref("");
const loading = ref(false);
const error = ref("");
const notice = ref("");
const decidingId = ref("");
let requestToken = 0;

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

function violationsText(item: api.SwapRequestItem): string {
  return swapViolationText(item.validation);
}

async function load(): Promise<void> {
  const token = ++requestToken;
  items.value = [];
  error.value = "";
  notice.value = "";
  if (!props.teamId) return;
  loading.value = true;
  try {
    const data = await api.listSwapRequests(props.teamId, statusFilter.value || undefined);
    if (token === requestToken) items.value = data.items;
  } catch (e) {
    if (token === requestToken) error.value = message(e);
  } finally {
    if (token === requestToken) loading.value = false;
  }
}

async function approve(item: api.SwapRequestItem): Promise<void> {
  if (decidingId.value) return;
  const summary = `${item.requester.employee_name || item.requester.employee_no} 的 ${item.date} ${item.shift_id} 班次`;
  if (!(await askConfirm(`批准该换班？\n${summary}`, { title: "批准换班" }))) return;
  error.value = "";
  decidingId.value = item.id;
  try {
    const result = await api.decideSwapRequest(item.id, "approve");
    await load();
    notice.value = `已批准，班表更新为 v${result.version ?? "?"}`;
  } catch (e) {
    error.value = message(e);
  } finally {
    decidingId.value = "";
  }
}

async function reject(item: api.SwapRequestItem): Promise<void> {
  if (decidingId.value) return;
  const note = await askPrompt("拒绝理由（至少 2 个字）", "", { title: "拒绝换班", placeholder: "填写拒绝理由" });
  if (note === null) return;
  if (note.trim().length < 2) {
    error.value = "拒绝理由至少 2 个字";
    return;
  }
  error.value = "";
  decidingId.value = item.id;
  try {
    await api.decideSwapRequest(item.id, "reject", note);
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
      <h2>换班审批</h2>
      <div class="actions">
        <select v-model="statusFilter" @change="load">
          <option value="">全部</option>
          <option value="pending_manager">待审批</option>
          <option value="approved">已生效</option>
          <option value="rejected">已拒绝</option>
          <option value="cancelled">已撤回</option>
        </select>
        <button type="button" class="btn" :disabled="loading" @click="load">
          {{ loading ? "加载中…" : "刷新" }}
        </button>
      </div>
    </div>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint" role="status">{{ notice }}</p>
    <p v-if="!loading && !items.length && !error" class="hint">暂无换班申请。</p>

    <table v-if="items.length" class="swaps">
      <thead>
        <tr>
          <th>类型</th>
          <th>双方</th>
          <th>班次</th>
          <th>原因</th>
          <th>状态</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.id">
          <td>{{ swapKindText(item.kind) }}</td>
          <td>
            {{ item.requester.employee_name || item.requester.employee_no }}
            →
            {{ item.target.employee_name || item.target.employee_no }}
          </td>
          <td class="shifts">
            <div>{{ item.date }} · {{ item.shift_id }}</div>
            <div v-if="item.kind === 'swap'" class="note">
              ↔ {{ item.target_date }} · {{ item.target_shift_id }}
            </div>
          </td>
          <td>{{ item.reason }}</td>
          <td>
            {{ swapStatusText(item.status) }}
            <div v-if="item.approver_note" class="note">（{{ item.approver_note }}）</div>
            <div v-if="item.status === 'pending_manager' && violationsText(item)" class="violation">
              当前不合规：{{ violationsText(item) }}
            </div>
          </td>
          <td class="actions">
            <template v-if="item.status === 'pending_manager'">
              <button
                type="button"
                class="btn primary"
                :disabled="!!decidingId || !!violationsText(item)"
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
.swaps { width: 100%; border-collapse: collapse; font-size: 13px; }
th,
td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
th { color: var(--muted); font-weight: 600; }
.shifts { white-space: nowrap; }
.note { color: var(--muted); font-size: 12px; }
.violation { color: #b91c1c; font-size: 12px; margin-top: 4px; }
</style>
