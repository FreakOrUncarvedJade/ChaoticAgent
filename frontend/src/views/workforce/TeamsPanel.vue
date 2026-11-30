<script setup lang="ts">
import { reactive, ref, watch } from "vue";
import * as api from "../../api/workforce";

const props = defineProps<{ teams: api.Team[]; isAdmin: boolean }>();
const emit = defineEmits<{ changed: [] }>();

const form = reactive({ name: "", description: "" });
const managerDraft = ref<Record<string, string>>({});
const autoDraft = ref<Record<string, { enabled: boolean; lead: number }>>({});
const error = ref("");
const notice = ref("");
const savingId = ref("");
const savingAutoId = ref("");
const creating = ref(false);

watch(
  () => props.teams,
  (teams) => {
    for (const team of teams) {
      if (managerDraft.value[team.id] === undefined) {
        managerDraft.value[team.id] = team.managers.join(", ");
      }
      if (autoDraft.value[team.id] === undefined) {
        autoDraft.value[team.id] = {
          enabled: team.auto_schedule_enabled,
          lead: team.schedule_lead_days,
        };
      }
    }
  },
  { immediate: true, deep: true },
);

function message(e: unknown): string {
  return e instanceof Error ? e.message : "操作失败";
}

async function create(): Promise<void> {
  error.value = "";
  notice.value = "";
  const name = form.name.trim();
  if (!name) {
    error.value = "团队名称不能为空";
    return;
  }
  creating.value = true;
  try {
    await api.createTeam({ name, description: form.description.trim() || undefined });
    form.name = "";
    form.description = "";
    notice.value = "团队已创建";
    emit("changed");
  } catch (e) {
    error.value = message(e);
  } finally {
    creating.value = false;
  }
}

async function saveAutoSchedule(team: api.Team): Promise<void> {
  error.value = "";
  notice.value = "";
  const draft = autoDraft.value[team.id];
  if (!draft) return;
  savingAutoId.value = team.id;
  try {
    await api.updateTeam(team.id, {
      auto_schedule_enabled: draft.enabled,
      schedule_lead_days: Math.max(0, Math.min(30, Number(draft.lead) || 0)),
    });
    notice.value = "自动排班设置已更新";
    emit("changed");
  } catch (e) {
    error.value = message(e);
  } finally {
    savingAutoId.value = "";
  }
}

async function saveManagers(team: api.Team): Promise<void> {
  error.value = "";
  notice.value = "";
  const userIds = (managerDraft.value[team.id] ?? "")
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  savingId.value = team.id;
  try {
    await api.setManagers(team.id, userIds);
    notice.value = "主管已更新";
    emit("changed");
  } catch (e) {
    error.value = message(e);
  } finally {
    savingId.value = "";
  }
}
</script>

<template>
  <div class="teams-panel">
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="hint notice">{{ notice }}</p>

    <p v-if="!teams.length" class="hint">暂无团队。{{ isAdmin ? "请先创建团队。" : "请联系管理员创建团队。" }}</p>

    <div v-else class="team-grid">
      <article v-for="team in teams" :key="team.id" class="team-card card">
        <header class="team-head">
          <strong>{{ team.name }}</strong>
          <span class="badge">{{ team.employee_count }} 名员工</span>
        </header>
        <p class="hint">{{ team.description || "暂无描述" }}</p>
        <p class="hint">时区：{{ team.timezone }}</p>
        <p class="hint">主管：{{ team.managers.length ? team.managers.join("、") : "未设置" }}</p>
        <div v-if="isAdmin && autoDraft[team.id]" class="auto-row">
          <label class="auto-toggle">
            <input v-model="autoDraft[team.id].enabled" type="checkbox" />
            自动排下一周期
          </label>
          <label class="auto-lead">
            提前
            <input
              v-model.number="autoDraft[team.id].lead"
              class="input"
              type="number"
              min="0"
              max="30"
            />
            天
          </label>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="savingAutoId === team.id"
            @click="saveAutoSchedule(team)"
          >
            {{ savingAutoId === team.id ? "保存中…" : "保存自动排班" }}
          </button>
        </div>
        <div v-if="isAdmin" class="manager-row">
          <input
            v-model="managerDraft[team.id]"
            class="input"
            placeholder="主管用户 ID，逗号分隔"
          />
          <button
            type="button"
            class="btn btn-sm"
            :disabled="savingId === team.id"
            @click="saveManagers(team)"
          >
            {{ savingId === team.id ? "保存中…" : "保存主管" }}
          </button>
        </div>
      </article>
    </div>

    <form v-if="isAdmin" class="create-form card" @submit.prevent="create">
      <h3>新建团队</h3>
      <div class="grid">
        <label class="field">
          团队名称
          <input v-model="form.name" class="input" maxlength="80" placeholder="例如 A 店" required />
        </label>
        <label class="field">
          描述（可选）
          <input v-model="form.description" class="input" maxlength="300" placeholder="例如 市中心门店" />
        </label>
      </div>
      <p class="hint">主管用户 ID 可在「账号」中查询；仅管理员可创建团队与设置主管。</p>
      <button class="btn btn-primary" type="submit" :disabled="creating">
        {{ creating ? "创建中…" : "创建团队" }}
      </button>
    </form>
  </div>
</template>

<style scoped>
.teams-panel { display: flex; flex-direction: column; gap: 14px; }
.team-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }
.team-card { display: flex; flex-direction: column; gap: 6px; }
.team-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.team-card .hint { margin: 0; }
.badge {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  background: var(--primary-weak);
  color: var(--primary);
}
.auto-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
.auto-toggle { display: flex; align-items: center; gap: 4px; font-size: 12px; }
.auto-lead { display: flex; align-items: center; gap: 4px; font-size: 12px; }
.auto-lead .input { width: 56px; }
.manager-row { display: flex; gap: 8px; margin-top: 6px; }
.manager-row .input { flex: 1; }
.create-form { display: flex; flex-direction: column; gap: 12px; }
.create-form h3 { margin: 0; font-size: 15px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.btn-sm { padding: 4px 10px; font-size: 12px; border-radius: 6px; }
.notice { color: var(--success); }
</style>
