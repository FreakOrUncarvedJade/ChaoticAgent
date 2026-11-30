<script setup lang="ts">
import { onMounted, ref } from "vue";
import type { AuditOverview } from "../api/client";
import { getAuditOverview } from "../api/client";

const overview = ref<AuditOverview | null>(null);
const loading = ref(false);
const error = ref("");

const GATE_LABELS: Record<string, string> = { constraints: "约束确认", result: "结果审核" };
const DECISION_LABELS: Record<string, string> = { approve: "通过", reject: "驳回" };
const RUN_STATUS_LABELS: Record<string, string> = { created: "已创建", failed: "失败" };

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function time(iso: string): string {
  return new Date(iso).toLocaleString();
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    overview.value = await getAuditOverview();
  } catch (e) {
    error.value = message(e);
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="audit-dashboard">
    <header class="page-head">
      <div>
        <h2>审计看板</h2>
        <p class="hint">跨会话汇总发布版本、审核结论与自动排班执行结果。</p>
      </div>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "加载中…" : "刷新" }}
      </button>
    </header>

    <p v-if="error" class="form-error">{{ error }}</p>

    <template v-if="overview">
      <div class="stats card">
        <div class="stat"><span class="label">发布版本</span><strong>{{ overview.summary.versions }}</strong></div>
        <div class="stat"><span class="label">审核事件</span><strong>{{ overview.summary.reviews }}</strong></div>
        <div class="stat"><span class="label">通过</span><strong>{{ overview.summary.approved }}</strong></div>
        <div class="stat"><span class="label">驳回</span><strong>{{ overview.summary.rejected }}</strong></div>
        <div class="stat"><span class="label">自动排班</span><strong>{{ overview.summary.auto_runs }}</strong></div>
        <div class="stat">
          <span class="label">自动失败</span>
          <strong :class="{ danger: overview.summary.auto_failed > 0 }">{{ overview.summary.auto_failed }}</strong>
        </div>
        <div class="stat"><span class="label">已发布周期</span><strong>{{ overview.summary.published_periods }}</strong></div>
      </div>

      <section class="card">
        <h3>最近发布版本</h3>
        <p v-if="!overview.versions.length" class="hint">暂无发布记录。</p>
        <table v-else class="table">
          <thead>
            <tr><th>会话</th><th>版本</th><th>类型</th><th>操作人</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in overview.versions" :key="`${row.session_id}-${row.version}`">
              <td class="mono">{{ row.session_id }}</td>
              <td>v{{ row.version }}</td>
              <td>{{ row.kind }}</td>
              <td>{{ row.actor }}</td>
              <td>{{ time(row.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card">
        <h3>最近审核事件</h3>
        <p v-if="!overview.reviews.length" class="hint">暂无审核记录。</p>
        <table v-else class="table">
          <thead>
            <tr><th>会话</th><th>门禁</th><th>结论</th><th>意见</th><th>操作人</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in overview.reviews" :key="`${row.session_id}-${row.created_at}-${row.gate}`">
              <td class="mono">{{ row.session_id }}</td>
              <td>{{ GATE_LABELS[row.gate] ?? row.gate }}</td>
              <td>
                <span class="badge" :class="row.decision === 'approve' ? 'badge-ok' : 'badge-danger'">
                  {{ DECISION_LABELS[row.decision] ?? row.decision }}
                </span>
              </td>
              <td>{{ row.comment || "—" }}</td>
              <td>{{ row.actor }}</td>
              <td>{{ time(row.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card">
        <h3>自动排班记录</h3>
        <p v-if="!overview.auto_runs.length" class="hint">暂无自动排班记录。</p>
        <table v-else class="table">
          <thead>
            <tr><th>团队</th><th>周期开始</th><th>天数</th><th>状态</th><th>消息</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in overview.auto_runs" :key="`${row.team_id}-${row.period_start}`">
              <td class="mono">{{ row.team_id }}</td>
              <td>{{ row.period_start }}</td>
              <td>{{ row.days }}</td>
              <td>
                <span class="badge" :class="row.status === 'failed' ? 'badge-danger' : 'badge-ok'">
                  {{ RUN_STATUS_LABELS[row.status] ?? row.status }}
                </span>
              </td>
              <td>{{ row.message || "—" }}</td>
              <td>{{ time(row.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
    <p v-else-if="loading" class="hint">加载中…</p>
  </section>
</template>

<style scoped>
.audit-dashboard { display: flex; flex-direction: column; gap: 16px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.page-head h2 { margin: 0 0 4px; font-size: 18px; }
.card h3 { margin: 0 0 8px; font-size: 15px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 12px; }
.stat { display: flex; flex-direction: column; gap: 4px; }
.label { color: var(--muted); font-size: 12px; }
.danger { color: var(--danger); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th,
.table td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
.table th { color: var(--muted); font-weight: 500; }
.badge { padding: 2px 8px; border-radius: 999px; font-size: 12px; }
.badge-ok { background: var(--primary-weak); color: var(--success); }
.badge-danger { background: var(--surface-alt); color: var(--danger); }
</style>