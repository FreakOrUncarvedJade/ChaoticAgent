<script setup lang="ts">
import { computed, ref } from "vue";
import {
  ApiError,
  confirmScheduleEdit,
  discardScheduleEdit,
  proposeScheduleEdit,
} from "../api/client";
import type { ScheduleEditChange, ScheduleEditProposal } from "../types";

const props = defineProps<{ sessionId: string }>();
const emit = defineEmits<{ (e: "applied"): void }>();

const instruction = ref("");
const proposal = ref<ScheduleEditProposal | null>(null);
const error = ref("");
const loading = ref(false);

const hasViolations = computed(() => (proposal.value?.violations.length ?? 0) > 0);
const canConfirm = computed(
  () => Boolean(proposal.value) && proposal.value!.changes.length > 0 && !hasViolations.value,
);

function toMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function describe(change: ScheduleEditChange): string {
  const source = `${change.employee_id} 在 ${change.date} 的 ${change.from_shift_id}`;
  if (change.op === "remove") return `删除 ${source}`;
  const targetEmployee = change.to_employee_id ?? change.employee_id;
  const targetDate = change.to_date ?? change.date;
  const targetShift = change.to_shift_id ?? change.from_shift_id;
  const target = `${targetEmployee} 在 ${targetDate} 的 ${targetShift}`;
  return change.op === "swap" ? `交换 ${source} 与 ${target}` : `把 ${source} 改为 ${target}`;
}

async function onPropose(): Promise<void> {
  const text = instruction.value.trim();
  if (!text || loading.value) return;
  loading.value = true;
  error.value = "";
  proposal.value = null;
  try {
    proposal.value = await proposeScheduleEdit(props.sessionId, text);
  } catch (e) {
    error.value = toMessage(e);
  } finally {
    loading.value = false;
  }
}

async function onConfirm(): Promise<void> {
  if (!proposal.value || loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    await confirmScheduleEdit(props.sessionId, proposal.value.draft_id);
    proposal.value = null;
    instruction.value = "";
    emit("applied");
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : toMessage(e);
  } finally {
    loading.value = false;
  }
}

async function onDiscard(): Promise<void> {
  if (!proposal.value) return;
  const draftId = proposal.value.draft_id;
  proposal.value = null;
  error.value = "";
  try {
    await discardScheduleEdit(props.sessionId, draftId);
  } catch (e) {
    error.value = toMessage(e);
  }
}
</script>

<template>
  <section class="edit-panel">
    <div class="head">
      <h3>自然语言改班</h3>
      <span class="hint">用一句话描述要调整的排班，例如「把张三周一的早班改给李四」</span>
    </div>

    <form class="composer" @submit.prevent="onPropose">
      <textarea
        v-model="instruction"
        rows="2"
        maxlength="500"
        placeholder="请输入改班指令"
        :disabled="loading"
      />
      <button type="submit" class="btn-ask" :disabled="loading || !instruction.trim()">
        {{ loading && !proposal ? "生成中…" : "让 AI 改班" }}
      </button>
    </form>

    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="proposal" class="proposal">
      <p class="reply">{{ proposal.reply }}</p>

      <ul v-if="proposal.changes.length" class="changes">
        <li v-for="(change, index) in proposal.changes" :key="index">{{ describe(change) }}</li>
      </ul>
      <p v-else class="hint">没有生成可执行的改动。</p>

      <ul v-if="proposal.errors.length" class="errors">
        <li v-for="(item, index) in proposal.errors" :key="index">{{ item.message }}</li>
      </ul>

      <div v-if="hasViolations" class="blocking">
        <strong>该方案违反硬约束，无法应用：</strong>
        <ul>
          <li v-for="(item, index) in proposal.violations" :key="index">{{ item.message }}</li>
        </ul>
      </div>

      <div class="actions">
        <button
          type="button"
          class="btn-apply"
          :disabled="!canConfirm || loading"
          @click="onConfirm"
        >
          {{ loading ? "应用中…" : "确认应用" }}
        </button>
        <button type="button" class="btn-discard" :disabled="loading" @click="onDiscard">
          放弃
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.edit-panel { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.head { display: flex; flex-direction: column; gap: 2px; }
.head h3 { margin: 0; font-size: 15px; }
.composer { display: flex; flex-direction: column; gap: 8px; }
.composer textarea { padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; resize: vertical; }
.btn-ask { align-self: flex-start; padding: 6px 16px; border: 1px solid var(--primary); border-radius: 6px; background: var(--primary); color: var(--primary-contrast); cursor: pointer; }
.proposal { display: flex; flex-direction: column; gap: 8px; }
.reply { margin: 0; font-size: 13px; }
.changes, .errors, .blocking ul { margin: 0; padding-left: 18px; font-size: 13px; }
.errors { color: #b45309; }
.blocking { padding: 8px 10px; border: 1px solid #fca5a5; border-radius: 6px; background: #fef2f2; color: #991b1b; font-size: 13px; }
.actions { display: flex; gap: 10px; }
.actions button { padding: 6px 16px; border-radius: 6px; cursor: pointer; }
.btn-apply { border: 1px solid var(--primary); background: var(--primary); color: var(--primary-contrast); }
.btn-discard { border: 1px solid var(--border); background: var(--surface); }
button:disabled { cursor: not-allowed; opacity: 0.5; }
.hint { font-size: 12px; color: var(--muted); }
.error { margin: 0; font-size: 12px; color: #b91c1c; }
</style>