<script setup lang="ts">
import { computed, ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";
import { localDateToday } from "./assistantLogic";
import { askConfirm } from "../../services/dialog";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const day = ref(localDateToday());
const generatedDay = ref<string | null>(null);
const generatedTeamId = ref<string | null>(null);

const teamChanged = computed(
  () => generatedTeamId.value !== null && generatedTeamId.value !== props.teamId,
);
const stale = computed(() => generatedDay.value !== null && day.value !== generatedDay.value);
const canSave = computed(
  () =>
    Boolean(store.brief) &&
    generatedDay.value !== null &&
    generatedTeamId.value === props.teamId &&
    !stale.value,
);

async function onGenerate(): Promise<void> {
  if (!props.requireTeam()) return;
  const targetDay = day.value;
  const targetTeam = props.teamId;
  const before = store.brief;
  await store.loadBrief(targetTeam, targetDay);
  if (store.brief !== before) {
    generatedDay.value = targetDay;
    generatedTeamId.value = targetTeam;
  }
}

async function onSave(): Promise<void> {
  if (!store.brief || !generatedDay.value || !generatedTeamId.value) return;
  if (!(await askConfirm("保存后将以最终版记入团队笔记，确认保存简报？", { title: "保存简报" }))) return;
  store.error = "";
  try {
    await store.saveNote({
      team_id: generatedTeamId.value,
      kind: "brief",
      note_date: generatedDay.value,
      content: store.brief.narrative as unknown as Record<string, unknown>,
      status: "final",
    });
  } catch (e) {
    store.error = e instanceof Error ? e.message : String(e);
  }
}
</script>

<template>
  <section class="card brief-card">
    <div class="row">
      <input v-model="day" type="date" />
      <button type="button" :disabled="store.sceneLoading" @click="onGenerate">
        {{ store.sceneLoading ? "生成中…" : "生成简报" }}
      </button>
      <button type="button" :disabled="!canSave" @click="onSave">保存简报</button>
    </div>
    <p v-if="stale || teamChanged" class="stale">表单已修改，请重新生成后再保存。</p>
    <p v-if="store.brief?.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
    <p v-if="store.brief?.citations_valid === false" class="degraded">
      部分引用未通过校验，已移除。
    </p>
    <div v-if="store.brief" class="grid">
      <div>
        <h3>事实</h3>
        <pre>{{ JSON.stringify(store.brief.facts, null, 2) }}</pre>
      </div>
      <div>
        <h3>{{ store.brief.narrative.title }}</h3>
        <p>{{ store.brief.narrative.summary }}</p>
        <h4>风险</h4>
        <ul><li v-for="item in store.brief.narrative.risks" :key="item">{{ item }}</li></ul>
        <h4>建议</h4>
        <ul><li v-for="item in store.brief.narrative.actions" :key="item">{{ item }}</li></ul>
      </div>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.card h3 { margin: 0 0 6px; font-size: 15px; }
.card h4 { margin: 8px 0 4px; font-size: 13px; }
.card ul { margin: 0; padding-left: 18px; }
pre { background: var(--surface-alt); padding: 8px; border-radius: 6px; overflow: auto; font-size: 12px; }
.stale { color: #b45309; margin: 0; }
.degraded { color: #b45309; margin: 0; }
.error { color: #b91c1c; margin: 0; }
</style>
