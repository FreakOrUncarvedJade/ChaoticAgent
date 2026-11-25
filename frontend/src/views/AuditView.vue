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

watch(
  versions,
  (list) => {
    if (!list.length) return;
    to.value = list[list.length - 1].version;
    from.value = list.length > 1 ? list[list.length - 2].version : list[0].version;
    void load();
  },
  { immediate: true },
);

async function load(): Promise<void> {
  if (!store.sessionId || from.value == null || to.value == null) return;
  loading.value = true;
  error.value = null;
  try {
    diff.value = await getAuditDiff(store.sessionId, from.value, to.value);
  } catch (e) {
    diff.value = null;
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    loading.value = false;
  }
}

const changesText = computed(() => (diff.value ? JSON.stringify(diff.value.changes, null, 2) : ""));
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

      <template v-if="diff">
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
.empty, .hint { color: #64748b; }
.version-table { width: 100%; border-collapse: collapse; }
.version-table th, .version-table td { border: 1px solid #e5e7eb; padding: 6px 10px; text-align: left; }
.version-table th { background: #f8fafc; }
.toolbar { display: flex; align-items: center; gap: 12px; }
select { margin-left: 4px; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 6px; }
button { padding: 6px 16px; border: 1px solid #d1d5db; border-radius: 6px; background: #fff; cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.error { color: #b91c1c; }
.changed-keys { display: flex; flex-wrap: wrap; gap: 6px; list-style: none; margin: 0; padding: 0; }
.changed-keys li { padding: 2px 8px; border-radius: 4px; background: #e0e7ff; color: #3730a3; }
.changes { max-height: 360px; overflow: auto; margin: 0; padding: 10px; background: #0f172a; color: #e2e8f0; border-radius: 6px; font-size: 11px; }
</style>
