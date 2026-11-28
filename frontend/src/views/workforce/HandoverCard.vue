<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const day = ref(new Date().toISOString().slice(0, 10));
const shiftId = ref("");
const freeText = ref("");

async function onDraft(): Promise<void> {
  if (!props.requireTeam()) return;
  await store.draftHandover(props.teamId, day.value, shiftId.value || null, freeText.value);
}

async function onSave(): Promise<void> {
  if (!store.handover) return;
  if (!window.confirm("保存后将以最终版记入交接班记录，确认保存？")) return;
  store.error = "";
  try {
    await store.saveNote({
      team_id: props.teamId,
      kind: "handover",
      note_date: day.value,
      shift_id: shiftId.value || null,
      content: store.handover.content as unknown as Record<string, unknown>,
      status: "final",
    });
  } catch (e) {
    store.error = e instanceof Error ? e.message : String(e);
  }
}
</script>

<template>
  <section class="card">
    <div class="row">
      <input v-model="day" type="date" />
      <input v-model="shiftId" placeholder="班次（可选）" />
      <button type="button" :disabled="store.sceneLoading" @click="onDraft">
        {{ store.sceneLoading ? "生成中…" : "生成草稿" }}
      </button>
      <button type="button" :disabled="!store.handover" @click="onSave">保存记录</button>
    </div>
    <textarea v-model="freeText" rows="4" placeholder="今天发生了什么、有哪些待办与注意事项" />
    <p v-if="store.handover?.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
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
.degraded { color: #b45309; margin: 0; }
.error { color: #b91c1c; margin: 0; }
</style>
