<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { publishSession } from "../api/client";
import { askConfirm } from "../services/dialog";
import AiTemplatePanel from "../components/AiTemplatePanel.vue";
import FailureImpactPanel from "../components/FailureImpactPanel.vue";
import ReviewBar from "../components/ReviewBar.vue";
import ScorecardPanel from "../components/ScorecardPanel.vue";
import ScheduleEditPanel from "../components/ScheduleEditPanel.vue";
import ScheduleGrid from "../components/ScheduleGrid.vue";
import { useAssistantStore } from "../stores/assistant";
import { useSessionStore } from "../stores/session";
import { useTemplatesStore } from "../stores/templates";
import { useToastStore } from "../stores/toast";
import { useWorkforceStore } from "../stores/workforce";
import type { Assignment, FailureImpact } from "../types";

const store = useSessionStore();
const templates = useTemplatesStore();
const toast = useToastStore();
const assist = useAssistantStore();
const wf = useWorkforceStore();
const requirement = ref("");
const selected = ref("builtin:call_center");
const teamId = ref("");
const publishing = ref(false);

// 管理员 / 主管排的是某个团队的班表，必须显式选择团队（员工端不在此页发起排班）。
const needsTeam = computed(() => wf.role === "admin" || wf.role === "manager");
const currentTeamName = computed(() => {
  const id = store.detail?.team_id;
  if (!id) return "";
  return wf.teams.find((team) => team.id === id)?.name ?? id;
});

watch(selected, () => {
  if (selected.value !== "ai") assist.reset();
});

const employees = computed(() => store.employeeIds);
const dates = computed(() => store.dates);
const failureImpacts = computed<FailureImpact[]>(() => {
  const raw = store.jobError?.details?.impacts;
  return Array.isArray(raw) ? (raw as FailureImpact[]) : [];
});
const failureMessages = computed<string[]>(() => {
  const raw = store.jobError?.details?.messages;
  return Array.isArray(raw) ? raw.map((item) => String(item)) : [];
});
const customTemplates = computed(() =>
  templates.items.filter((item) => item.source === "custom" && !item.invalid),
);

const gate = computed(() => store.pendingGate);
const editSessionId = computed(() => store.sessionId ?? "");
const editReady = computed(
  () => gate.value?.gate === "result" && Boolean(store.sessionId) && store.effectiveAssignments.length > 0,
);
const aiConfirmed = computed(
  () => Boolean(assist.confirmedSessionId && assist.confirmedSessionId === store.sessionId),
);
const rejectLabel = computed(() =>
  gate.value?.gate === "result" && aiConfirmed.value ? "驳回并修改" : "驳回",
);

async function onStart() {
  if (!requirement.value.trim() || store.starting) return;
  if (needsTeam.value && !teamId.value) {
    toast.push("error", "请先选择团队");
    return;
  }
  const team = needsTeam.value ? { team_id: teamId.value } : {};
  const [kind, value] = selected.value.split(":", 2);
  await store.start(
    requirement.value.trim(),
    kind === "custom" ? { template_id: value, ...team } : { template: value, ...team },
  );
}

async function onSubmit(payload: { decision: "approve" | "reject"; comment?: string }) {
  if (!gate.value) return;
  if (
    payload.decision === "reject" &&
    gate.value.gate === "result" &&
    aiConfirmed.value &&
    assist.draft
  ) {
    await store.cancel();
    await assist.revise(payload.comment ?? "");
    if (assist.error) {
      toast.push("error", assist.error);
    } else {
      toast.push("success", "已根据审核意见发起修改对话");
    }
    return;
  }
  await store.submitReview(gate.value.gate, payload);
}

async function onPublish(): Promise<void> {
  if (!store.sessionId || publishing.value) return;
  if (!(await askConfirm("发布后将通知员工，确认发布？", { title: "发布班表" }))) return;
  publishing.value = true;
  try {
    await publishSession(store.sessionId);
    toast.push("success", "班表已发布，员工可在「我的班表」确认");
  } catch (e) {
    toast.push("error", e instanceof Error ? e.message : "发布失败");
  } finally {
    publishing.value = false;
  }
}

function onToggleLock(value: Assignment) {
  store.toggleLock(value);
}

function onMove(value: { from: Assignment; to: Assignment }) {
  store.applyMove(value.from, value.to);
}

onBeforeUnmount(() => {
  store.stop();
  // 离开工作台（含 SPA 登出）时清空对话与草稿，避免同一标签页换用户后看到上一位用户的会话。
  assist.reset();
});

onMounted(() => {
  void templates.load().catch(() => {
    toast.push("error", "自定义模板加载失败，本次仅可使用内置模板");
  });
  // 路由守卫可能已缓存过旧的 profile（例如刚在别的标签页建了团队），进入工作台时自愈一次。
  if (needsTeam.value) void wf.load().catch(() => {});
});
</script>

<template>
  <section class="schedule-view">
    <form class="start-form" @submit.prevent="onStart">
      <label v-if="selected !== 'ai'">
        排班需求
        <textarea
          v-model="requirement"
          rows="3"
          placeholder="例如：客服中心下周每天需要早中晚三班，每人每周不超过 5 天，尽量均衡……"
        />
      </label>
      <label v-if="needsTeam">
        团队
        <select v-model="teamId">
          <option value="" disabled>请选择团队</option>
          <option v-for="team in wf.teams" :key="team.id" :value="team.id">
            {{ team.name }}
          </option>
        </select>
        <span v-if="!wf.teams.length" class="hint">暂无团队，请先在「团队排班」创建</span>
      </label>
      <label>
        模板
        <select v-model="selected">
          <optgroup label="内置模板">
            <option value="builtin:call_center">呼叫中心</option>
            <option value="builtin:hospital">医院</option>
            <option value="builtin:chain_store">连锁门店</option>
          </optgroup>
          <optgroup label="AI">
            <option value="ai">AI 对话生成</option>
          </optgroup>
          <optgroup label="自定义模板">
            <option v-if="!customTemplates.length" disabled value="">暂无自定义模板</option>
            <option v-for="item in customTemplates" :key="item.id" :value="`custom:${item.id}`">
              {{ item.name }}
            </option>
          </optgroup>
        </select>
        <router-link to="/templates" class="manage-link">管理模板 →</router-link>
      </label>
      <div class="actions">
        <button
          v-if="selected !== 'ai'"
          type="submit"
          class="btn-start"
          :disabled="store.starting || !requirement.trim() || (needsTeam && !teamId)"
        >
          {{ store.starting ? "排班中…" : "开始排班" }}
        </button>
        <button type="button" class="btn-cancel" :disabled="!store.sessionId" @click="store.cancel()">
          取消
        </button>
      </div>
    </form>

    <AiTemplatePanel v-if="selected === 'ai'" :team-id="teamId" :require-team="needsTeam" />

    <p v-if="store.error" class="error">{{ store.error }}</p>
    <p v-if="store.streamError" class="warn">{{ store.streamError }}</p>
    <p v-if="store.jobError" class="error">
      任务失败（{{ store.jobError.code }}）：{{ store.jobError.message }}
    </p>
    <FailureImpactPanel :impacts="failureImpacts" :messages="failureMessages" />

    <div v-if="store.sessionId" class="status">
      <span>会话：{{ store.sessionId }}</span>
      <span v-if="store.detail?.team_id">团队：{{ currentTeamName }}</span>
      <span>阶段：{{ store.stage || "—" }}</span>
      <span>状态：{{ store.status ?? "—" }}</span>
      <span>进度：{{ store.progress }}%</span>
      <span v-if="store.message">{{ store.message }}</span>
    </div>

    <div v-if="store.detail?.team_id && store.detail.stage === 'published'" class="publish-bar">
      <button class="btn btn-primary" :disabled="publishing" @click="onPublish">发布班表</button>
    </div>

    <ScheduleGrid
      v-if="employees.length && dates.length"
      :employees="employees"
      :dates="dates"
      :assignments="store.effectiveAssignments"
      :locked="store.locks"
      @toggle-lock="onToggleLock"
      @move="onMove"
    />

    <ScorecardPanel
      v-if="store.sessionId && store.effectiveAssignments.length"
      :session-id="store.sessionId"
    />

    <ScheduleEditPanel
      v-if="editReady"
      :session-id="editSessionId"
      @applied="store.refresh()"
    />

    <ReviewBar
      v-if="gate"
      :gate="gate"
      :submitting="store.submitting"
      :reject-label="rejectLabel"
      @submit="onSubmit"
    />
  </section>
</template>

<style scoped>
.schedule-view { display: flex; flex-direction: column; gap: 12px; }
.start-form { display: flex; flex-direction: column; gap: 8px; padding: 16px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); font-size: 13px; }
.start-form label { display: flex; flex-direction: column; gap: 4px; }
.start-form textarea, .start-form select { padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.actions { display: flex; gap: 10px; margin-top: 4px; }
button { padding: 6px 16px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.actions button { padding: 10px 26px; border-radius: 8px; font-size: 14px; font-weight: 600; letter-spacing: 0.5px; transition: filter 0.15s, background 0.15s; }
.btn-start { border-color: var(--primary); background: var(--primary); color: var(--primary-contrast); box-shadow: 0 4px 12px rgba(37, 99, 235, 0.25); }
.btn-start:hover:not(:disabled) { filter: brightness(1.08); }
.btn-cancel { border-color: var(--danger); background: transparent; color: var(--danger); }
.btn-cancel:hover:not(:disabled) { background: var(--danger); color: var(--primary-contrast); }
.manage-link { font-size: 12px; color: var(--primary); text-decoration: none; align-self: flex-start; }
.hint { font-size: 12px; color: var(--muted); }
.manage-link:hover { text-decoration: underline; }
.status { display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; color: var(--muted); }
.publish-bar { display: flex; justify-content: flex-end; }
.error { color: #b91c1c; }
.warn { color: #b45309; }
</style>
