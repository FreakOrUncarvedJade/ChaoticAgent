<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";
import CitationList from "./CitationList.vue";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const input = ref("");

async function onSubmit(): Promise<void> {
  if (!props.requireTeam()) return;
  const text = input.value;
  input.value = "";
  await store.send(props.teamId, text);
}
</script>

<template>
  <section class="chat">
    <div class="messages">
      <p v-if="!store.messages.length" class="hint">试试问：「今天有什么要处理的？」或「客诉怎么升级？」</p>
      <p v-for="(message, index) in store.messages" :key="index" :class="message.role">{{ message.content }}</p>
    </div>
    <ul v-if="store.toolCalls.length" class="trace">
      <li v-for="call in store.toolCalls" :key="call.name">{{ call.name }}：{{ call.summary }}</li>
    </ul>
    <CitationList :citations="store.citations" :valid="store.citationsValid" />
    <p v-if="store.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
    <p v-if="store.error" class="error">{{ store.error }}</p>
    <form class="composer" @submit.prevent="onSubmit">
      <textarea v-model="input" :disabled="store.loading" rows="2" placeholder="输入问题" />
      <button type="submit" :disabled="store.loading || !input.trim()">{{ store.loading ? "思考中…" : "发送" }}</button>
    </form>
  </section>
</template>

<style scoped>
.chat { display: flex; flex-direction: column; gap: 10px; }
.messages { display: flex; flex-direction: column; gap: 6px; min-height: 120px; }
.messages .user { align-self: flex-end; background: var(--surface-alt); padding: 6px 10px; border-radius: 8px; margin: 0; }
.messages .assistant { color: var(--text); margin: 0; white-space: pre-wrap; }
.hint { color: var(--muted); }
.trace { margin: 0; padding-left: 18px; color: var(--muted); font-size: 12px; }
.composer { display: flex; gap: 8px; }
.composer textarea { flex: 1; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.composer button { padding: 6px 14px; border: 1px solid var(--primary); border-radius: 6px; background: var(--primary); color: #fff; cursor: pointer; }
.composer button:disabled { opacity: 0.6; cursor: not-allowed; }
.error { color: #b91c1c; }
.degraded { color: #b45309; }
</style>
