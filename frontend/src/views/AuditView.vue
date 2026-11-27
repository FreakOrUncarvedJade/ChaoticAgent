<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { type AuditDiff, getAuditDiff } from "../api/client";
import { useSessionStore } from "../stores/session";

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

function summarizeValue(key: string, value: unknown): unknown {
  if (key === "solution" && value && typeof value === "object") {
    const solution = value as { status?: string; objective?: number; assignments?: unknown[] };
    return { status: solution.status, objective: solution.objective, assignments: solution.assignments?.length ?? 0 };
  }
  if (key === "explanation" && value && typeof value === "object") {
    return { summary: (value as { summary?: string }).summary };
  }
  const text = JSON.stringify(value);
  return text && text.length > 1200 ? `${text.slice(0, 1200)}…（已截断）` : value;
}

const changesText = computed(() => {
  if (!diff.value) return "";
  const summary: Record<string, unknown> = {};
  for (const key of diff.value.changed_keys) {
    const change = diff.value.changes[key];
    summary[key] = {
      from: summarizeValue(key, change.from),
      to: summarizeValue(key, change.to),
    };
  }
  return JSON.stringify(summary, null, 2);
});
</script>

<template>
  <section class="audit-view">
    <p v-if="!versions.length" class="empty">暂无审计版本，完成一次审核通过后即可查看。</p>
    <template v-else>
      <h3>版本列表</h3>
      <table class="version-table">
        <thead>
          <tr><th>版本</th><th>类型</th><th>操作人</th><th>创建时间</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in versions" :key="item.version">
            <td>v{{ item.version }}</td>
            <td>{{ item.kind }}</td>
            <td>{{ item.actor }}</td>
            <td>{{ item.created_at }}</td>
          </tr>
        </tbody>
      </table>

      <div class="toolbar">
        <label>对比 A
          <select v-model.number="from">
            <option v-for="item in versions" :key="item.version" :value="item.version">v{{ item.version }}</option>
          </select>
        </label>
        <label>对比 B
          <select v-model.number="to">
            <option v-for="item in versions" :key="item.version" :value="item.version">v{{ item.version }}</option>
          </select>
        </label>
        <button type="button" :disabled="loading" @click="load">查看差异</button>
      </div>

      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="versions.length < 2" class="hint">仅有一个已发布版本，暂无可对比基线。</p>

      <template v-if="diff && versions.length > 1">
        <h3>变更字段（v{{ diff.from }} → v{{ diff.to }}）</h3>
        <p v-if="!diff.changed_keys.length" class="hint">两版完全一致。</p>
        <ul v-else class="changed-keys">
          <li v-for="key in diff.changed_keys" :key="key">{{ key }}</li>
        </ul>
        <pre v-if="diff.changed_keys.length" class="changes">{{ changesText }}</pre>
      </template>
    </template>
  </section>
</template>

<style scoped>
.audit-view { display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.audit-view h3 { margin: 8px 0 4px; font-size: 14px; }
.empty, .hint { color: var(--muted); }
.version-table { width: 100%; border-collapse: collapse; }
.version-table th, .version-table td { border: 1px solid var(--border); padding: 6px 10px; text-align: left; }
.version-table th { background: var(--surface-alt); }
.toolbar { display: flex; align-items: center; gap: 12px; }
select { margin-left: 4px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 6px; }
button { padding: 6px 16px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.error { color: #b91c1c; }
.changed-keys { display: flex; flex-wrap: wrap; gap: 6px; list-style: none; margin: 0; padding: 0; }
.changed-keys li { padding: 2px 8px; border-radius: 4px; background: #e0e7ff; color: #3730a3; }
.changes { max-height: 360px; overflow: auto; margin: 0; padding: 10px; background: #0f172a; color: #e2e8f0; border-radius: 6px; font-size: 11px; }
</style>
