<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const copyError = ref("");

async function onDraft(): Promise<void> {
  if (!props.requireTeam()) return;
  await store.draftNotice(props.teamId);
}

async function copy(): Promise<void> {
  if (!store.notice) return;
  copyError.value = "";
  try {
    await navigator.clipboard.writeText(store.notice.body);
  } catch {
    copyError.value = "复制失败，请手动选择正文复制。";
  }
}
</script>

<template>
  <section class="card notice-card">
    <button type="button" :disabled="store.sceneLoading" @click="onDraft">
      {{ store.sceneLoading ? "生成中…" : "生成催确认文案" }}
    </button>
    <div v-if="store.notice" class="preview">
      <p v-if="store.notice.degraded" class="degraded">AI 文案不可用，已展示固定模板。</p>
      <h3>{{ store.notice.title }}</h3>
      <p>{{ store.notice.body }}</p>
      <p class="muted">收件人：{{ store.notice.recipients.map((r) => r.display_name).join("、") || "无" }}</p>
      <button type="button" @click="copy">复制正文</button>
      <p v-if="copyError" class="error">{{ copyError }}</p>
      <p class="muted">一期只预览，不发送。</p>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.preview { display: flex; flex-direction: column; gap: 8px; border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.preview h3 { margin: 0; font-size: 15px; }
.preview p { margin: 0; }
.preview button { align-self: flex-start; }
.muted { color: var(--muted); }
.degraded { color: #b45309; margin: 0; }
.error { color: #b91c1c; }
</style>
