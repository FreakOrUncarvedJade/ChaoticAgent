<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import * as api from "../api/workforce";
import { useWorkforceStore } from "../stores/workforce";
import AvailabilityPanel from "./workforce/AvailabilityPanel.vue";
import EmployeesPanel from "./workforce/EmployeesPanel.vue";
import LeaveRequestsPanel from "./workforce/LeaveRequestsPanel.vue";
import { resolveInitialTeam } from "./workforce/operationsLogic";
import PublicationsPanel from "./workforce/PublicationsPanel.vue";
import SwapRequestsPanel from "./workforce/SwapRequestsPanel.vue";
import TeamsPanel from "./workforce/TeamsPanel.vue";

type Tab = "teams" | "employees" | "availability" | "publications" | "leaves" | "swaps";

const store = useWorkforceStore();
const route = useRoute();
const tab = ref<Tab>("teams");
const teams = ref<api.Team[]>([]);
const activeTeamId = ref("");
const employees = ref<api.Employee[]>([]);
const selectedEmployeeId = ref("");
const error = ref("");
const teamNotice = ref("");
let employeeRequestToken = 0;

const isAdmin = computed(() => store.role === "admin");
const activeTeam = computed(
  () => teams.value.find((team) => team.id === activeTeamId.value) ?? null,
);

function message(e: unknown): string {
  return e instanceof Error ? e.message : "加载失败";
}

async function loadEmployees(): Promise<void> {
  const token = ++employeeRequestToken;
  if (!activeTeamId.value) {
    employees.value = [];
    selectedEmployeeId.value = "";
    return;
  }
  try {
    const data = await api.listEmployees(activeTeamId.value);
    if (token !== employeeRequestToken) return;
    employees.value = data.items;
    if (!employees.value.some((employee) => employee.id === selectedEmployeeId.value)) {
      selectedEmployeeId.value = employees.value[0]?.id ?? "";
    }
  } catch (e) {
    if (token === employeeRequestToken) {
      employees.value = [];
      selectedEmployeeId.value = "";
    }
    throw e;
  }
}

async function loadTeams(): Promise<void> {
  if (!store.loaded) await store.load();
  teams.value = (await api.listTeams()).items;
  if (!teams.value.some((team) => team.id === activeTeamId.value)) {
    activeTeamId.value = teams.value[0]?.id ?? "";
    employees.value = [];
    selectedEmployeeId.value = "";
  }
  await loadEmployees();
}

async function refreshTeams(): Promise<void> {
  error.value = "";
  teamNotice.value = "";
  try {
    await loadTeams();
    // 新建团队后同步 profile 内的团队列表，工作台的团队下拉才不会停留在旧数据。
    await store.load();
  } catch (e) {
    error.value = message(e);
  }
}

async function refreshEmployees(): Promise<void> {
  error.value = "";
  try {
    await loadEmployees();
  } catch (e) {
    error.value = message(e);
  }
}

async function onTeamChange(event: Event): Promise<void> {
  teamNotice.value = "";
  activeTeamId.value = (event.target as HTMLSelectElement).value;
  employees.value = [];
  selectedEmployeeId.value = "";
  await refreshEmployees();
}

const VALID_TABS: Tab[] = [
  "teams",
  "employees",
  "availability",
  "publications",
  "leaves",
  "swaps",
];

async function init(): Promise<void> {
  await refreshTeams();
  const team = typeof route.query.team === "string" ? route.query.team : "";
  const resolved = resolveInitialTeam(teams.value, team);
  teamNotice.value = resolved.notice;
  if (resolved.teamId && resolved.teamId !== activeTeamId.value) {
    activeTeamId.value = resolved.teamId;
    await refreshEmployees();
  }
  const requested = typeof route.query.tab === "string" ? route.query.tab : "";
  if (VALID_TABS.includes(requested as Tab)) tab.value = requested as Tab;
}

onMounted(init);
</script>

<template>
  <section class="workforce">
    <header class="head">
      <div>
        <h2>团队排班</h2>
        <p class="hint">维护团队、员工档案与员工上下班偏好；开通账号后员工可在「我的排班」查看班表。</p>
      </div>
    </header>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="teamNotice" class="hint" role="status">{{ teamNotice }}</p>

    <div class="tabs">
      <button type="button" class="btn" :class="{ active: tab === 'teams' }" @click="tab = 'teams'">
        团队
      </button>
      <button
        type="button"
        class="btn"
        :class="{ active: tab === 'employees' }"
        @click="tab = 'employees'"
      >
        员工
      </button>
      <button
        type="button"
        class="btn"
        :class="{ active: tab === 'availability' }"
        @click="tab = 'availability'"
      >
        偏好
      </button>
      <button
        type="button"
        class="btn"
        :class="{ active: tab === 'publications' }"
        @click="tab = 'publications'"
      >
        班表发布
      </button>
      <button
        type="button"
        class="btn"
        :class="{ active: tab === 'leaves' }"
        @click="tab = 'leaves'"
      >
        请假
      </button>
      <button
        type="button"
        class="btn"
        :class="{ active: tab === 'swaps' }"
        @click="tab = 'swaps'"
      >
        换班
      </button>
    </div>

    <div v-if="tab !== 'teams' && teams.length" class="team-bar card">
      <label class="field team-select">
        当前团队
        <select class="input" :value="activeTeamId" @change="onTeamChange">
          <option v-for="team in teams" :key="team.id" :value="team.id">
            {{ team.name }}（{{ team.employee_count }} 人）
          </option>
        </select>
      </label>
      <p class="hint">当前团队：{{ activeTeam?.name ?? "—" }}</p>
    </div>

    <TeamsPanel
      v-if="tab === 'teams'"
      :teams="teams"
      :is-admin="isAdmin"
      @changed="refreshTeams"
    />
    <EmployeesPanel
      v-else-if="tab === 'employees'"
      :team-id="activeTeamId"
      :employees="employees"
      @changed="refreshEmployees"
    />
    <AvailabilityPanel
      v-else-if="tab === 'availability'"
      :employees="employees"
      :employee-id="selectedEmployeeId"
      @employee="selectedEmployeeId = $event"
    />
    <PublicationsPanel v-if="tab === 'publications'" :team-id="activeTeamId" />
    <LeaveRequestsPanel v-else-if="tab === 'leaves'" :team-id="activeTeamId" />
    <SwapRequestsPanel v-else-if="tab === 'swaps'" :team-id="activeTeamId" />
  </section>
</template>

<style scoped>
.workforce { display: flex; flex-direction: column; gap: 14px; }
.head h2 { margin: 0 0 4px; font-size: 18px; }
.tabs { display: flex; gap: 8px; }
.tabs .active { border-color: var(--primary); color: var(--primary); background: var(--primary-weak); }
.team-bar { display: flex; align-items: flex-end; gap: 16px; padding: 12px 20px; }
.team-bar .hint { margin: 0 0 10px; }
.team-select { max-width: 320px; }
@media print {
  .head, .tabs, .team-bar { display: none !important; }
  .workforce { gap: 0; }
}
</style>
