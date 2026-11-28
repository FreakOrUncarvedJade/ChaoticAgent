<script setup lang="ts">
import { onMounted, ref } from "vue";
import * as api from "../../api/workforce";
import AssistantChatPanel from "./AssistantChatPanel.vue";
import DailyBriefCard from "./DailyBriefCard.vue";
import HandoverCard from "./HandoverCard.vue";
import NoticeCard from "./NoticeCard.vue";

type Tab = "chat" | "brief" | "handover" | "notice";
const tabs: { key: Tab; label: string }[] = [
  { key: "chat", label: "对话" },
  { key: "brief", label: "每日简报" },
  { key: "handover", label: "交接班" },
  { key: "notice", label: "催确认" },
];
const tab = ref<Tab>("chat");
const teams = ref<api.Team[]>([]);
const teamId = ref("");
const notice = ref("");

onMounted(async () => {
  teams.value = (await api.listTeams()).items;
  teamId.value = teams.value[0]?.id ?? "";
});

function requireTeam(): boolean {
  if (!teamId.value) {
    notice.value = "请先选择团队";
    return false;
  }
  notice.value = "";
  return true;
}
</script>

<template>
  <main class="assistant-page">
    <header class="head">
      <div>
        <h1>值班助手</h1>
        <p class="hint">对话、每日简报、交接班与催确认文案，均以团队数据为依据。</p>
      </div>
      <select v-model="teamId">
        <option value="" disabled>选择团队</option>
        <option v-for="team in teams" :key="team.id" :value="team.id">{{ team.name }}</option>
      </select>
    </header>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <nav class="tabs">
      <button
        v-for="item in tabs"
        :key="item.key"
        type="button"
        :class="{ active: tab === item.key }"
        @click="tab = item.key"
      >
        {{ item.label }}
      </button>
    </nav>
    <AssistantChatPanel v-show="tab === 'chat'" :team-id="teamId" :require-team="requireTeam" />
    <DailyBriefCard v-show="tab === 'brief'" :team-id="teamId" :require-team="requireTeam" />
    <HandoverCard v-show="tab === 'handover'" :team-id="teamId" :require-team="requireTeam" />
    <NoticeCard v-show="tab === 'notice'" :team-id="teamId" :require-team="requireTeam" />
  </main>
</template>

<style scoped>
.assistant-page { display: flex; flex-direction: column; gap: 12px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h1 { margin: 0 0 4px; font-size: 20px; }
.hint { margin: 0; color: var(--muted); font-size: 13px; }
.tabs { display: flex; gap: 8px; }
.tabs button { padding: 6px 14px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
.tabs button.active { border-color: var(--primary); color: var(--primary); }
.notice { color: #b45309; }
</style>
