<script setup lang="ts">
import { computed, ref, watch } from "vue";
import * as api from "../../api/workforce";
import { analyticsHints, costDeltaText, formatCost, gapText } from "./costCoverageLogic";

const props = defineProps<{ publicationId: string }>();

const analyticsData = ref<api.PublicationAnalytics | null>(null);
const loading = ref(false);
const error = ref("");
let requestToken = 0;

const hints = computed(() =>
  analyticsData.value
    ? analyticsHints(analyticsData.value.cost, analyticsData.value.coverage)
    : [],
);
// 与后端一致：未配置时薪的员工也列在成本表里（工时并列），但成本不计入合计。
const costRows = computed(() => analyticsData.value?.cost.by_employee ?? []);
const fairnessRows = computed(() => analyticsData.value?.fairness.by_employee ?? []);

function message(e: unknown): string {
  return e instanceof Error ? e.message : "加载失败";
}

async function load(): Promise<void> {
  const token = ++requestToken;
  analyticsData.value = null;
  error.value = "";
  if (!props.publicationId) return;
  loading.value = true;
  try {
    const data = await api.getPublicationAnalytics(props.publicationId);
    if (token === requestToken) analyticsData.value = data;
  } catch (e) {
    if (token === requestToken) error.value = message(e);
  } finally {
    if (token === requestToken) loading.value = false;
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
  <section class="cost-coverage">
    <div class="head">
      <h3>成本与覆盖</h3>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "加载中…" : "刷新" }}
      </button>
    </div>

    <p v-if="error" class="form-error" role="alert">
      {{ error }}
      <button type="button" class="btn" @click="load">重试</button>
    </p>

    <template v-else-if="analyticsData">
      <div class="summary">
        <div>
          <span class="label">本期人力成本</span>
          <strong>{{ formatCost(analyticsData.cost.total) }}</strong>
          <span class="sub">{{ analyticsData.cost.hours }}h</span>
        </div>
        <div>
          <span class="label">版本对比</span>
          <strong>{{ costDeltaText(analyticsData.previous) }}</strong>
        </div>
        <div>
          <span class="label">覆盖缺口</span>
          <strong>{{ gapText(analyticsData.coverage.items) }}</strong>
        </div>
        <div>
          <span class="label">工时基尼</span>
          <strong>{{ analyticsData.fairness.gini_hours.toFixed(3) }}</strong>
          <span class="sub">夜班 {{ analyticsData.fairness.gini_night.toFixed(3) }}</span>
        </div>
      </div>

      <ul v-if="hints.length" class="hints">
        <li v-for="hint in hints" :key="hint">{{ hint }}</li>
      </ul>

      <div v-if="analyticsData.coverage.items.length" class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>日期</th>
              <th>班次</th>
              <th>需求</th>
              <th>已排</th>
              <th>差值</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in analyticsData.coverage.items"
              :key="`${row.date}-${row.shift_id}`"
            >
              <td>{{ row.date }}</td>
              <td>{{ row.shift_id }}</td>
              <td>{{ row.demand }}</td>
              <td>{{ row.assigned }}</td>
              <td>
                <span v-if="row.gap > 0" class="gap-short">{{ row.gap }}（缺口）</span>
                <span v-else-if="row.gap < 0" class="gap-over">{{ -row.gap }}（超员）</span>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="costRows.length" class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>员工</th>
              <th>工时</th>
              <th>时薪</th>
              <th>成本</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in costRows" :key="row.employee_id">
              <td>{{ row.employee_name || row.employee_no || row.employee_id }}</td>
              <td>{{ row.hours }}h</td>
              <td v-if="row.hourly_cost > 0">{{ formatCost(row.hourly_cost) }}</td>
              <td v-else class="unconfigured">未配置</td>
              <td v-if="row.hourly_cost > 0">{{ formatCost(row.cost) }}</td>
              <td v-else class="unconfigured">未计入</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="fairnessRows.length" class="fairness">
        <h4>工时公平性（含未排班员工）</h4>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>员工</th>
                <th>总工时</th>
                <th>班次数</th>
                <th>夜班</th>
                <th>周末班</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in fairnessRows" :key="row.employee_id">
                <td>{{ row.employee_name || row.employee_no || row.employee_id }}</td>
                <td>{{ row.hours }}h</td>
                <td>{{ row.shifts }}</td>
                <td>{{ row.night_shifts }}</td>
                <td>{{ row.weekend_shifts }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>

    <p v-else-if="!loading" class="hint">暂无成本数据。</p>
  </section>
</template>

<style scoped>
.cost-coverage { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h3 { margin: 0; font-size: 15px; }
.summary { display: flex; flex-wrap: wrap; gap: 18px; }
.summary .label { display: block; color: var(--muted); font-size: 12px; }
.summary .sub { margin-left: 6px; color: var(--muted); font-size: 12px; }
.hints { margin: 0; padding-left: 20px; font-size: 12px; color: #b45309; line-height: 1.7; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th,
td { padding: 6px 10px; border-bottom: 1px solid var(--border); text-align: left; }
th { color: var(--muted); font-weight: 600; }
.gap-short { color: #b91c1c; }
.gap-over { color: var(--muted); }
.unconfigured { color: var(--muted); }
.fairness { display: flex; flex-direction: column; gap: 6px; }
.fairness h4 { margin: 0; font-size: 13px; }
@media print {
  .cost-coverage { display: none !important; }
}
</style>
