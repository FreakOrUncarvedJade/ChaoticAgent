<script setup lang="ts">
import { computed, ref, watch } from "vue";
import * as api from "../../api/workforce";
import { formatCost } from "./costCoverageLogic";
import { candidateLabel, gapEmptyText, gapRows } from "./gapLogic";
import { askConfirm } from "../../services/dialog";

const props = defineProps<{ publicationId: string }>();
const emit = defineEmits<{
  filled: [{ publication_id: string; version: number }];
}>();

const gaps = ref<api.GapList | null>(null);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const active = ref<{ date: string; shift_id: string } | null>(null);
const candidates = ref<api.GapCandidate[]>([]);
const excluded = ref<api.GapExcluded[]>([]);
const candidatesLoading = ref(false);
const candidatesError = ref("");
const filingId = ref("");
let gapsToken = 0;
let candidatesToken = 0;

const rows = computed(() => (gaps.value ? gapRows(gaps.value.items) : []));
const emptyText = computed(() =>
  gaps.value ? gapEmptyText(gaps.value.basis, gaps.value.items) : "",
);

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

async function load(): Promise<void> {
  const token = ++gapsToken;
  gaps.value = null;
  error.value = "";
  notice.value = "";
  active.value = null;
  if (!props.publicationId) return;
  loading.value = true;
  try {
    const data = await api.getPublicationGaps(props.publicationId);
    if (token === gapsToken) gaps.value = data;
  } catch (e) {
    if (token === gapsToken) error.value = message(e);
  } finally {
    if (token === gapsToken) loading.value = false;
  }
}

async function openCandidates(row: api.GapItem): Promise<void> {
  const token = ++candidatesToken;
  active.value = { date: row.date, shift_id: row.shift_id };
  candidates.value = [];
  excluded.value = [];
  candidatesError.value = "";
  candidatesLoading.value = true;
  try {
    const data = await api.getGapCandidates(props.publicationId, row.date, row.shift_id);
    if (token !== candidatesToken) return;
    candidates.value = data.items;
    excluded.value = data.excluded;
  } catch (e) {
    if (token === candidatesToken) candidatesError.value = message(e);
  } finally {
    if (token === candidatesToken) candidatesLoading.value = false;
  }
}

function closeCandidates(): void {
  candidatesToken += 1;
  active.value = null;
  candidates.value = [];
  excluded.value = [];
  candidatesLoading.value = false;
  candidatesError.value = "";
}

async function fill(candidate: api.GapCandidate): Promise<void> {
  if (!active.value || filingId.value) return;
  const target = active.value;
  if (!(await askConfirm(`让 ${candidateLabel(candidate)} 补上 ${target.date} 的 ${target.shift_id} 班次？`, { title: "补班确认" }))) {
    return;
  }
  filingId.value = candidate.employee_id;
  error.value = "";
  try {
    const result = await api.fillGap(props.publicationId, {
      date: target.date,
      shift_id: target.shift_id,
      employee_id: candidate.employee_id,
    });
    notice.value = `已补位，班表更新为 v${result.version}`;
    closeCandidates();
    await load();
    emit("filled", { publication_id: result.publication_id, version: result.version });
  } catch (e) {
    if (e instanceof api.WorkforceApiError && e.violations.length) {
      error.value = e.violations.map((item) => item.message).join("；");
    } else {
      error.value = message(e);
    }
  } finally {
    filingId.value = "";
  }
}

watch(
  () => props.publicationId,
  () => {
    void load();
  },
  { immediate: true },
);
</script>

<template>
  <section class="gaps">
    <div class="head">
      <h3>缺口与补位</h3>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "加载中…" : "刷新" }}
      </button>
    </div>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint" role="status">{{ notice }}</p>
    <p v-if="!loading && emptyText" class="hint">{{ emptyText }}</p>

    <div v-if="rows.length" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>日期</th>
            <th>班次</th>
            <th>时间</th>
            <th>技能要求</th>
            <th>需求</th>
            <th>已排</th>
            <th>缺口</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="`${row.date}-${row.shift_id}`">
            <td>{{ row.date }}</td>
            <td>{{ row.shift_id }}</td>
            <td>{{ row.start_time }}–{{ row.end_time }}</td>
            <td>{{ row.required_skills.length ? row.required_skills.join("、") : "—" }}</td>
            <td>{{ row.demand }}</td>
            <td>{{ row.assigned }}</td>
            <td class="short">{{ row.gap }}</td>
            <td>
              <button type="button" class="btn" @click="openCandidates(row)">补位</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="active" class="drawer">
      <div class="head">
        <h4>{{ active.date }} · {{ active.shift_id }} 候选</h4>
        <button type="button" class="btn" @click="closeCandidates">关闭</button>
      </div>
      <p v-if="candidatesLoading" class="hint">加载中…</p>
      <p v-if="candidatesError" class="form-error">{{ candidatesError }}</p>
      <table v-if="candidates.length" class="candidates">
        <thead>
          <tr>
            <th>员工</th>
            <th>本周已排</th>
            <th>补后工时</th>
            <th>成本变化</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="candidate in candidates" :key="candidate.employee_id">
            <td>{{ candidateLabel(candidate) }}</td>
            <td>{{ candidate.weekly_hours }}h</td>
            <td>{{ candidate.hours_after }}h</td>
            <td>{{ formatCost(candidate.cost_delta) }}</td>
            <td>
              <button
                type="button"
                class="btn primary"
                :disabled="!!filingId"
                @click="fill(candidate)"
              >
                补位
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else-if="!candidatesLoading && !candidatesError" class="hint">
        没有符合条件的候选人。
      </p>
      <details v-if="excluded.length" class="excluded">
        <summary>不符合条件 {{ excluded.length }} 人</summary>
        <ul>
          <li v-for="item in excluded" :key="item.employee_id">
            {{ item.employee_name || item.employee_no }} — {{ item.reason }}
          </li>
        </ul>
      </details>
    </div>
  </section>
</template>

<style scoped>
.gaps { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h3 { margin: 0; font-size: 15px; }
.head h4 { margin: 0; font-size: 14px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th,
td { padding: 6px 10px; border-bottom: 1px solid var(--border); text-align: left; }
th { color: var(--muted); font-weight: 600; }
.short { color: #b91c1c; }
.drawer { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px dashed var(--border); border-radius: 8px; }
.excluded { font-size: 12px; color: var(--muted); }
.excluded ul { margin: 6px 0 0; padding-left: 18px; line-height: 1.7; }
@media print {
  .gaps { display: none !important; }
}
</style>
