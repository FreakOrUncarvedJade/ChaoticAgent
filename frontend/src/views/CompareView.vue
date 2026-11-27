<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { type AuditDiff, getAuditDiff } from "../api/client";
import { useSessionStore } from "../stores/session";
import type { SolveResult } from "../types";

const store = useSessionStore();
const from = ref<number | null>(null);
const to = ref<number | null>(null);
const diff = ref<AuditDiff | null>(null);
const error = ref<string | null>(null);
const loading = ref(false);

const versions = computed(() => store.detail?.audit_versions ?? []);
const versionKey = computed(() => versions.value.map((item) => item.version).join(","));

let requestSeq = 0;
let autoKey = "";

watch(
  versionKey,
  (key) => {
    const list = versions.value;
    if (!list.length || key === autoKey) return;
    autoKey = key;
    if (to.value == null || !list.some((item) => item.version === to.value)) {
      to.value = list[list.length - 1].version;
    }
    if (from.value == null || !list.some((item) => item.version === from.value)) {
      from.value = list.length > 1 ? list[list.length - 2].version : list[0].version;
    }
    void load();
  },
  { immediate: true },
);

async function load(): Promise<void> {
  if (!store.sessionId || from.value == null || to.value == null) return;
  const seq = ++requestSeq;
  loading.value = true;
  error.value = null;
  try {
    const result = await getAuditDiff(store.sessionId, from.value, to.value);
    if (seq !== requestSeq) return;
    diff.value = result;
  } catch (e) {
    if (seq !== requestSeq) return;
    diff.value = null;
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}

const solutionA = computed(() => (diff.value?.changes.solution?.from as SolveResult | undefined) ?? null);
const solutionB = computed(() => (diff.value?.changes.solution?.to as SolveResult | undefined) ?? null);
const scheduleUnchanged = computed(() => !!diff.value && !diff.value.changes.solution);

function metric(solution: SolveResult | null, key: string): string {
  const value = solution?.metrics?.[key];
  return typeof value === "number" ? value.toFixed(2) : "—";
}

const metricRows = computed(() => [
  { label: "成本", a: metric(solutionA.value, "cost"), b: metric(solutionB.value, "cost") },
  { label: "夜班方差", a: metric(solutionA.value, "night_variance"), b: metric(solutionB.value, "night_variance") },
  { label: "硬约束违反", a: metric(solutionA.value, "hard_violations"), b: metric(solutionB.value, "hard_violations") },
  {
    label: "班次总数",
    a: solutionA.value ? String(solutionA.value.assignments.length) : "—",
    b: solutionB.value ? String(solutionB.value.assignments.length) : "—",
  },
]);

function shiftCounts(solution: SolveResult | null): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const assignment of solution?.assignments ?? []) {
    counts[assignment.shift_id] = (counts[assignment.shift_id] ?? 0) + 1;
  }
  return counts;
}

const shiftRows = computed(() => {
  const a = shiftCounts(solutionA.value);
  const b = shiftCounts(solutionB.value);
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].sort().map((shift) => ({
    shift,
    a: a[shift] ?? 0,
    b: b[shift] ?? 0,
    delta: (b[shift] ?? 0) - (a[shift] ?? 0),
  }));
});
</script>

<template>
  <section class="compare-view">
    <p v-if="!versions.length" class="empty">暂无已发布版本，完成一次审核通过后即可对比。</p>
    <template v-else>
      <div class="toolbar">
        <label>版本 A
          <select v-model.number="from">
            <option v-for="item in versions" :key="item.version" :value="item.version">v{{ item.version }}</option>
          </select>
        </label>
        <label>版本 B
          <select v-model.number="to">
            <option v-for="item in versions" :key="item.version" :value="item.version">v{{ item.version }}</option>
          </select>
        </label>
        <button type="button" :disabled="loading" @click="load">对比</button>
      </div>

      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="versions.length < 2" class="hint">仅有一个已发布版本，暂无对比基线。</p>
      <p v-else-if="scheduleUnchanged" class="hint">两版排班结果相同，指标无差异。</p>

      <table v-if="diff && versions.length > 1 && !scheduleUnchanged" class="compare-table">
        <thead>
          <tr><th>指标</th><th>v{{ diff.from }}</th><th>v{{ diff.to }}</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in metricRows" :key="row.label">
            <td>{{ row.label }}</td>
            <td>{{ row.a }}</td>
            <td>{{ row.b }}</td>
          </tr>
        </tbody>
      </table>

      <table v-if="diff && versions.length > 1 && !scheduleUnchanged && shiftRows.length" class="compare-table">
        <thead>
          <tr><th>班次</th><th>v{{ diff.from }}</th><th>v{{ diff.to }}</th><th>变化</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in shiftRows" :key="row.shift">
            <td>{{ row.shift }}</td>
            <td>{{ row.a }}</td>
            <td>{{ row.b }}</td>
            <td :class="{ up: row.delta > 0, down: row.delta < 0 }">{{ row.delta > 0 ? `+${row.delta}` : row.delta }}</td>
          </tr>
        </tbody>
      </table>
    </template>
  </section>
</template>

<style scoped>
.compare-view { display: flex; flex-direction: column; gap: 12px; font-size: 13px; }
.empty, .hint { color: var(--muted); }
.toolbar { display: flex; align-items: center; gap: 12px; }
select { margin-left: 4px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 6px; }
button { padding: 6px 16px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.error { color: #b91c1c; }
.compare-table { width: 100%; border-collapse: collapse; }
.compare-table th, .compare-table td { border: 1px solid var(--border); padding: 6px 10px; text-align: left; }
.compare-table th { background: var(--surface-alt); }
.compare-table td.up { color: #b91c1c; }
.compare-table td.down { color: #15803d; }
</style>
