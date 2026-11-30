<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import type { AuditAction, AuditBaseline, AuditBudget, AuditTask, AuditTaskDetail } from "../api/client";
import {
  auditReportUrl,
  getAuditBaseline,
  getAuditBudget,
  getAuditSource,
  getAuditTask,
  listAuditTasks,
  retryAuditTask,
  reviewAuditTask,
  saveAuditBaseline,
  saveAuditBudget,
} from "../api/client";
import { useToastStore } from "../stores/toast";

const props = withDefaults(defineProps<{ scope?: "admin" | "employee" }>(), { scope: "admin" });
const emit = defineEmits<{ (e: "ingested"): void }>();

const toast = useToastStore();
const tasks = ref<AuditTask[]>([]);
const budget = ref<AuditBudget | null>(null);
const detail = ref<AuditTaskDetail | null>(null);
const busy = ref(false);
const error = ref("");
const baseline = ref<AuditBaseline | null>(null);
const baselineOpen = ref(false);
const baselineDraft = ref("");
const source = ref<string | null>(null);
const budgetDraft = reactive({ doc_token_budget: 80000, daily_token_budget: 1000000 });
let timer: ReturnType<typeof setInterval> | null = null;

const IN_FLIGHT = new Set([
  "pending",
  "reading",
  "retrieving",
  "analyzing",
  "verifying",
  "baseline",
  "summarizing",
  "ingesting",
]);
const active = computed(() => tasks.value.filter((item) => IN_FLIGHT.has(item.status)));
const reviewable = computed(() =>
  tasks.value.filter((item) => item.status === "pending_review" || item.status === "needs_review"),
);
const canViewSource = computed(() =>
  detail.value ? ["pending_review", "needs_review", "failed"].includes(detail.value.status) : false,
);
const budgetPercent = computed(() => {
  if (!budget.value || budget.value.daily_token_budget <= 0) return 0;
  return Math.min(100, Math.round((budget.value.used_today / budget.value.daily_token_budget) * 100));
});

const VERDICT_LABEL: Record<string, string> = {
  allowed: "允许纳入",
  unrelated: "无关内容",
  rejected: "应当拒绝",
};
const STATUS_LABEL: Record<string, string> = {
  pending: "排队中",
  reading: "读取文档",
  retrieving: "检索证据",
  analyzing: "风险分析",
  verifying: "交叉校验",
  baseline: "基线比对",
  summarizing: "生成报告",
  ingesting: "正在入库",
  pending_review: "待复核",
  needs_review: "需复核",
  ingested: "已入库",
  rejected_final: "已驳回",
  archived: "已归档",
  failed: "失败",
};

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function verdictLabel(task: AuditTask): string {
  return task.verdict ? VERDICT_LABEL[task.verdict] ?? task.verdict : "待人工复核";
}

function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status;
}

function time(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "—";
}

async function refresh(): Promise<void> {
  try {
    const data = await listAuditTasks(props.scope);
    tasks.value = data.items;
    budget.value = await getAuditBudget();
    error.value = "";
  } catch (e) {
    error.value = message(e);
  }
}

async function openDetail(task: AuditTask): Promise<void> {
  try {
    detail.value = await getAuditTask(task.audit_id);
  } catch (e) {
    toast.push("error", message(e));
  }
}

function closeDetail(): void {
  detail.value = null;
  source.value = null;
}

async function showSource(): Promise<void> {
  if (!detail.value) return;
  try {
    source.value = (await getAuditSource(detail.value.audit_id)).content;
  } catch (e) {
    toast.push("error", message(e));
  }
}

async function toggleBaseline(): Promise<void> {
  baselineOpen.value = !baselineOpen.value;
  if (!baselineOpen.value) return;
  if (budget.value) {
    budgetDraft.doc_token_budget = budget.value.doc_token_budget;
    budgetDraft.daily_token_budget = budget.value.daily_token_budget;
  }
  if (baseline.value) return;
  try {
    baseline.value = await getAuditBaseline();
    baselineDraft.value = JSON.stringify(baseline.value, null, 2);
  } catch (e) {
    toast.push("error", message(e));
  }
}

async function saveBaseline(): Promise<void> {
  busy.value = true;
  try {
    baseline.value = await saveAuditBaseline(JSON.parse(baselineDraft.value) as AuditBaseline);
    baselineDraft.value = JSON.stringify(baseline.value, null, 2);
    toast.push("success", "审计基线已保存");
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    busy.value = false;
  }
}

async function saveBudget(): Promise<void> {
  busy.value = true;
  try {
    budget.value = await saveAuditBudget({ ...budgetDraft });
    toast.push("success", "审计预算已保存");
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    busy.value = false;
  }
}

async function act(task: AuditTask, action: AuditAction): Promise<void> {
  const label = action === "allow" ? "放行" : action === "reject" ? "驳回" : "归档";
  if (!window.confirm(`确认${label}「${task.name}」？`)) return;
  const comment = window.prompt("复核备注（可留空）", "") ?? "";
  busy.value = true;
  try {
    await reviewAuditTask(task.audit_id, action, comment);
    toast.push("success", `已${label} ${task.name}`);
    if (action === "allow") emit("ingested");
    await refresh();
  } catch (e) {
    const text = message(e);
    error.value = text;
    toast.push("error", text);
  } finally {
    busy.value = false;
  }
}

async function retry(task: AuditTask): Promise<void> {
  busy.value = true;
  try {
    await retryAuditTask(task.audit_id);
    toast.push("success", `已重新提交 ${task.name}`);
    await refresh();
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    busy.value = false;
  }
}

function downloadReport(task: AuditTask): void {
  window.open(auditReportUrl(task.audit_id, "md"), "_blank");
}

onMounted(async () => {
  await refresh();
  // 仅在有进行中任务时轮询，避免空转。
  timer = setInterval(() => {
    if (active.value.length > 0) void refresh();
  }, 2000);
});

onUnmounted(() => {
  if (timer) clearInterval(timer);
});

defineExpose({ refresh });
</script>

<template>
  <section class="audit card">
    <header class="audit-head">
      <div>
        <h3>审计任务</h3>
        <p class="hint">上传的文档先经多 Agent 审计，通过后才会进入检索库。</p>
      </div>
      <div v-if="budget" class="budget">
        今日预算 {{ budget.used_today }} / {{ budget.daily_token_budget }}
        <span class="budget-bar"><i :style="{ width: `${budgetPercent}%` }" /></span>
      </div>
    </header>

    <p v-if="error" class="form-error">{{ error }}</p>

    <div v-if="active.length" class="audit-list">
      <article v-for="task in active" :key="task.audit_id" class="audit-item">
        <div class="row">
          <strong>{{ task.name }}</strong>
          <span class="badge badge-warn">{{ statusLabel(task.status) }}</span>
        </div>
        <div class="progress"><i :style="{ width: `${task.progress}%` }" /></div>
        <p class="hint">{{ statusLabel(task.stage) }} · {{ task.progress }}% · {{ time(task.created_at) }}</p>
      </article>
    </div>

    <div v-if="reviewable.length" class="audit-review">
      <article v-for="task in reviewable" :key="task.audit_id" class="audit-item">
        <div class="row">
          <strong>{{ task.name }}</strong>
          <span class="badge badge-warn">{{ verdictLabel(task) }} · 风险 {{ task.risk_score }}</span>
        </div>
        <p class="hint">{{ task.summary || task.review_hint || "等待人工判断" }}</p>
        <p class="hint">{{ time(task.created_at) }}</p>
        <div class="actions">
          <button type="button" class="btn btn-primary" :disabled="busy" @click="act(task, 'allow')">放行</button>
          <button type="button" class="btn btn-danger" :disabled="busy" @click="act(task, 'reject')">驳回</button>
          <button type="button" class="btn" :disabled="busy" @click="act(task, 'archive')">归档</button>
          <button type="button" class="btn" @click="openDetail(task)">详情</button>
        </div>
      </article>
    </div>

    <p v-if="!active.length && !reviewable.length" class="hint">暂无审计任务。</p>

    <div v-if="scope === 'admin'" class="baseline">
      <button type="button" class="btn" @click="toggleBaseline">审计基线</button>
      <template v-if="baselineOpen">
        <textarea v-model="baselineDraft" class="baseline-editor" rows="10" />
        <button type="button" class="btn btn-primary" :disabled="busy" @click="saveBaseline">保存基线</button>
        <div class="budget-edit">
          <label>单文档 token 预算 <input v-model.number="budgetDraft.doc_token_budget" class="input" type="number" min="1000" /></label>
          <label>每日 token 预算 <input v-model.number="budgetDraft.daily_token_budget" class="input" type="number" min="1000" /></label>
          <button type="button" class="btn" :disabled="busy" @click="saveBudget">保存预算</button>
        </div>
      </template>
    </div>

    <aside v-if="detail" class="drawer">
      <header class="row">
        <strong>{{ detail.name }} · {{ verdictLabel(detail) }}</strong>
        <button type="button" class="btn" @click="closeDetail">关闭</button>
      </header>
      <p class="hint">{{ detail.summary }}</p>
      <div class="scores">
        <span v-for="(score, key) in detail.dimension_scores" :key="key">{{ key }}：{{ score }}</span>
      </div>
      <table class="table">
        <thead>
          <tr><th>维度</th><th>等级</th><th>原文摘录</th><th>校验</th><th>理由</th></tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in detail.findings" :key="index">
            <td>{{ item.dimension }}</td>
            <td>{{ item.severity }}</td>
            <td>{{ item.quote }}</td>
            <td>{{ item.verified_status }}</td>
            <td>{{ item.reason }}</td>
          </tr>
        </tbody>
      </table>
      <h4>基线检查</h4>
      <ul>
        <li v-for="(check, index) in detail.baseline_checks" :key="index">
          {{ check.passed ? "通过" : "未通过" }} · {{ check.rule_id }} {{ check.detail }}
        </li>
      </ul>
      <h4>召回依据</h4>
      <ul>
        <li v-for="(item, index) in detail.evidence" :key="index">
          {{ item.source }} · {{ item.snippet }}
        </li>
      </ul>
      <div class="actions">
        <button v-if="canViewSource" type="button" class="btn" @click="showSource">查看原文</button>
        <button type="button" class="btn" @click="downloadReport(detail)">下载 Markdown 报告</button>
        <a class="btn" :href="auditReportUrl(detail.audit_id, 'json')" target="_blank">查看 JSON</a>
        <button
          v-if="detail.status === 'failed'"
          type="button"
          class="btn"
          :disabled="busy"
          @click="retry(detail)"
        >
          重试
        </button>
      </div>
      <pre v-if="source !== null" class="source">{{ source }}</pre>
    </aside>
  </section>
</template>

<style scoped>
.audit { display: flex; flex-direction: column; gap: 12px; }
.audit-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.audit-head h3 { margin: 0 0 4px; font-size: 15px; }
.audit-list,
.audit-review { display: flex; flex-direction: column; gap: 10px; }
.audit-item { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
.row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.progress,
.budget-bar { display: block; height: 6px; background: var(--surface-alt); border-radius: 999px; overflow: hidden; }
.progress i,
.budget-bar i { display: block; height: 100%; background: var(--primary); }
.budget { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--muted); }
.budget-bar { width: 120px; }
.badge { padding: 2px 8px; border-radius: 999px; font-size: 12px; }
.badge-warn { background: var(--surface-alt); color: var(--muted); }
.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.drawer { border-top: 1px solid var(--border); padding-top: 12px; display: flex; flex-direction: column; gap: 8px; }
.baseline { display: flex; flex-direction: column; gap: 8px; align-items: flex-start; }
.budget-edit { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; font-size: 12px; }
.budget-edit label { display: flex; align-items: center; gap: 6px; }
.baseline-editor {
  width: 100%;
  font-family: monospace;
  font-size: 12px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface-alt);
}
.source {
  max-height: 240px;
  overflow: auto;
  margin: 0;
  padding: 8px;
  border-radius: 6px;
  background: var(--surface-alt);
  white-space: pre-wrap;
  font-size: 12px;
}
.scores { display: flex; gap: 12px; font-size: 12px; color: var(--muted); }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th,
.table td { padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; }
</style>