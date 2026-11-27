<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { useAssistantStore } from "../stores/assistant";
import { useSessionStore } from "../stores/session";
import { useTemplatesStore } from "../stores/templates";
import { useToastStore } from "../stores/toast";
import { useDraftHandoffStore } from "../stores/draftHandoff";
import TemplateDraftPreview from "./TemplateDraftPreview.vue";

const assistant = useAssistantStore();
const session = useSessionStore();
const templates = useTemplatesStore();
const toast = useToastStore();
const handoff = useDraftHandoffStore();
const router = useRouter();
const input = ref("");
const saveName = ref("");

const canConfirm = computed(
  () => Boolean(assistant.draft) && assistant.ready && assistant.validation?.ok === true,
);
const defaultName = computed(() => {
  const now = new Date();
  const mmdd = `${String(now.getMonth() + 1).padStart(2, "0")}${String(now.getDate()).padStart(2, "0")}`;
  return `AI生成-${assistant.draft?.template || "custom"}-${mmdd}`;
});

async function onSend(): Promise<void> {
  const text = input.value;
  input.value = "";
  await assistant.send(text);
}

async function onAnswer(questionId: string, value: string): Promise<void> {
  if (!value) return;
  await assistant.send(`${questionId}: ${value}`);
}

async function onConfirm(): Promise<void> {
  if (!assistant.draft || !canConfirm.value) return;
  const lastUser = [...assistant.messages].reverse().find((m) => m.role === "user");
  await session.start(lastUser?.content || "AI 生成模板", {
    problem: assistant.draft,
    problem_confirmed: true,
  });
}

async function onSave(): Promise<void> {
  if (!assistant.draft) return;
  try {
    await templates.create(saveName.value.trim() || defaultName.value, assistant.draft);
    toast.push("success", "模板已保存");
  } catch (e) {
    toast.push("error", String((e as Error).message || e));
  }
}

function onManual(): void {
  if (!assistant.draft) return;
  handoff.set({ name: saveName.value.trim() || defaultName.value, payload: assistant.draft });
  void router.push("/templates");
}
</script>

<template>
  <div class="assistant">
    <div class="messages">
      <p v-if="!assistant.messages.length" class="hint">
        描述业务即可，例如“咖啡店 8 人，早班 9-17 点、晚班 13-21 点，每班 2 人”。
      </p>
      <p v-for="(message, index) in assistant.messages" :key="index" :class="message.role">
        {{ message.content }}
      </p>
    </div>
    <div v-for="question in assistant.questions" :key="question.id" class="question">
      <span>{{ question.prompt }}</span>
      <button v-for="option in question.options" :key="option" type="button" @click="onAnswer(question.id, option)">
        {{ option }}
      </button>
      <input
        v-if="question.allow_free_text"
        :placeholder="`输入${question.id}`"
        @keyup.enter="onAnswer(question.id, ($event.target as HTMLInputElement).value)"
      />
    </div>
    <TemplateDraftPreview
      :draft="assistant.draft"
      :gaps="assistant.gaps"
      :validation="assistant.validation"
      :assumptions="assistant.assumptions"
    />
    <form class="composer" @submit.prevent="onSend">
      <input v-model="input" :disabled="assistant.loading" placeholder="继续描述或修改，例如：夜班改成 2 人" />
      <button type="submit" :disabled="assistant.loading || !input.trim()">
        {{ assistant.loading ? "思考中…" : "发送" }}
      </button>
    </form>
    <p v-if="assistant.error" class="error">{{ assistant.error }}</p>
    <div class="confirm">
      <input v-model="saveName" :placeholder="defaultName" />
      <button type="button" :disabled="!assistant.draft" @click="onSave">保存为模板</button>
      <button type="button" :disabled="!assistant.draft" @click="onManual">转手动编辑</button>
      <button type="button" class="primary" :disabled="!canConfirm || session.starting" @click="onConfirm">
        确认并排班
      </button>
    </div>
  </div>
</template>

<style scoped>
.assistant { display: flex; flex-direction: column; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); font-size: 13px; }
.messages { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow: auto; }
.messages .user { align-self: flex-end; background: var(--surface-alt); padding: 6px 10px; border-radius: 8px; }
.messages .assistant { background: transparent; color: var(--muted); }
.hint { color: var(--muted); }
.question { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.question button, .composer button, .confirm button { padding: 5px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
.composer { display: flex; gap: 8px; }
.composer input, .confirm input, .question input { flex: 1; min-width: 120px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.confirm { display: flex; flex-wrap: wrap; gap: 8px; }
.confirm .primary { border-color: var(--primary); background: var(--primary); color: var(--primary-contrast); font-weight: 600; }
button:disabled { opacity: 0.5; cursor: not-allowed; }
.error { color: #b91c1c; }
</style>
