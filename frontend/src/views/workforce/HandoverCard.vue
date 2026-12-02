<script setup lang="ts">
import { computed, ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";
import { localDateToday } from "./assistantLogic";
import { askConfirm } from "../../services/dialog";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const day = ref(localDateToday());
const shiftId = ref("");
const freeText = ref("");
const generatedDay = ref<string | null>(null);
const generatedShift = ref("");
const generatedTeamId = ref<string | null>(null);

const teamChanged = computed(
  () => generatedTeamId.value !== null && generatedTeamId.value !== props.teamId,
);
const stale = computed(
  () =>
    generatedDay.value !== null &&
    (day.value !== generatedDay.value || shiftId.value !== generatedShift.value),
);
const canSave = computed(
  () =>
    Boolean(store.handover) &&
    generatedDay.value !== null &&
    generatedTeamId.value === props.teamId &&
    !stale.value,
);

async function onDraft(): Promise<void> {
  if (!props.requireTeam()) return;
  const targetDay = day.value;
  const targetShift = shiftId.value;
  const targetTeam = props.teamId;
  const before = store.handover;
  await store.draftHandover(targetTeam, targetDay, targetShift || null, freeText.value);
  if (store.handover !== before) {
    generatedDay.value = targetDay;
    generatedShift.value = targetShift;
    generatedTeamId.value = targetTeam;
  }
}

async function onSave(): Promise<void> {
  if (!store.handover || !generatedDay.value || !generatedTeamId.value) return;
  if (!(await askConfirm("保存后将以最终版记入交接班记录，确认保存？", { title: "保存交接班" }))) return;
  store.error = "";
  try {
    await store.saveNote({
      team_id: generatedTeamId.value,
      kind: "handover",
      note_date: generatedDay.value,
      shift_id: generatedShift.value || null,
      content: store.handover.content as unknown as Record<string, unknown>,
      status: "final",
    });
  } catch (e) {
    store.error = e instanceof Error ? e.message : String(e);
  }
}
</script>

<template>
  <section class="card handover-card">
    <div class="row">
      <input v-model="day" type="date" />
      <input v-model="shiftId" placeholder="班次（可选）" />
      <button type="button" :disabled="store.sceneLoading" @click="onDraft">
        {{ store.sceneLoading ? "生成中…" : "生成草稿" }}
      </button>
      <button type="button" :disabled="!canSave" @click="onSave">保存记录</button>
    </div>
    <textarea v-model="freeText" rows="4" placeholder="今天发生了什么、有哪些待办与注意事项" />
    <p v-if="stale || teamChanged" class="stale">表单已修改，请重新生成后再保存。</p>
    <p v-if="store.handover?.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
    <p v-if="store.handover?.citations_valid === false" class="degraded">
      部分引用未通过校验，已移除。
    </p>
    <div v-if="store.handover" class="preview">
      <div>
        <h3>事实</h3>
        <pre>{{ JSON.stringify(store.handover.facts, null, 2) }}</pre>
      </div>
      <div>
        <h3>{{ store.handover.content.summary }}</h3>
        <h4>关键事件</h4>
        <ul><li v-for="item in store.handover.content.key_events" :key="item">{{ item }}</li></ul>
        <h4>待办</h4>
        <ul><li v-for="item in store.handover.content.pending_items" :key="item">{{ item }}</li></ul>
        <h4>下一班注意</h4>
        <ul><li v-for="item in store.handover.content.next_shift_notes" :key="item">{{ item }}</li></ul>
      </div>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
textarea { width: 100%; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.preview { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.card h3 { margin: 0 0 6px; font-size: 15px; }
.card h4 { margin: 8px 0 4px; font-size: 13px; }
.card ul { margin: 0; padding-left: 18px; }
pre { background: var(--surface-alt); padding: 8px; border-radius: 6px; overflow: auto; font-size: 12px; }
.stale { color: #b45309; margin: 0; }
.degraded { color: #b45309; margin: 0; }
.error { color: #b91c1c; margin: 0; }
</style>
