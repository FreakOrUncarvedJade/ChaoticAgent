<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { PendingGate } from "../types";

const props = defineProps<{ gate: PendingGate; submitting: boolean; rejectLabel?: string }>();

const emit = defineEmits<{ (e: "submit", value: { decision: "approve" | "reject"; comment?: string }): void }>();

const comment = ref("");
watch(
  () => props.gate,
  () => {
    comment.value = "";
  },
);

const issues = computed(() => props.gate.validation?.issues ?? []);
const errorCount = computed(() => issues.value.filter((issue) => issue.severity === "error").length);
const explanation = computed(() => props.gate.explanation ?? null);
const canReject = computed(() => comment.value.trim().length >= 4 && !props.submitting);
const gateLabel = computed(() => (props.gate.gate === "constraints" ? "约束确认" : "排班结果确认"));

function approve() {
  if (props.submitting) return;
  emit("submit", { decision: "approve" });
}

function reject() {
  if (!canReject.value) return;
  emit("submit", { decision: "reject", comment: comment.value.trim() });
}
</script>

<template>
  <section class="review-bar">
    <h3>人工审核 · {{ gateLabel }}</h3>

    <div v-if="gate.gate === 'constraints'">
      <p v-if="issues.length === 0" class="ok">未发现校验问题，可直接通过。</p>
      <ul v-else class="issues">
        <li v-for="(issue, idx) in issues" :key="idx" :class="issue.severity">
          <span class="sev">{{ issue.severity === "error" ? "错误" : "警告" }}</span>
          {{ issue.message }}
        </li>
      </ul>
      <p v-if="errorCount" class="conflict">存在 {{ errorCount }} 条冲突：通过后将按当前 DSL 求解，建议先驳回修改需求。</p>
    </div>

    <div v-else>
      <p>{{ explanation?.summary ?? "（无解释）" }}</p>
      <div v-if="explanation?.binding?.length">
        <strong>起作用的关键约束：</strong>
        <ul>
          <li v-for="item in explanation.binding" :key="item">{{ item }}</li>
        </ul>
      </div>
      <div v-if="explanation?.violations?.length" class="issues">
        <strong>违反的软约束：</strong>
        <ul>
          <li v-for="violation in explanation.violations" :key="violation" class="warning">{{ violation }}</li>
        </ul>
      </div>
      <div v-if="explanation?.citations && Object.keys(explanation.citations).length">
        <strong>制度引用：</strong>
        <ul>
          <li v-for="(refs, key) in explanation.citations" :key="key">{{ key }}：{{ refs.join("、") }}</li>
        </ul>
      </div>
    </div>

    <textarea v-model="comment" rows="3" placeholder="驳回必须填写意见（不少于 4 个字）" />
    <div class="actions">
      <button type="button" :disabled="submitting" @click="approve">通过</button>
      <button type="button" class="reject" :disabled="!canReject" @click="reject">
        {{ rejectLabel ?? "驳回" }}
      </button>
    </div>
    <p v-if="submitting" class="hint">已提交，等待流程状态更新…</p>
  </section>
</template>

<style scoped>
.review-bar {
  margin-top: 16px;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  font-size: 13px;
}
.review-bar h3 { margin: 0 0 12px; font-size: 15px; }
.issues { margin: 8px 0; padding-left: 18px; }
.issues li { margin: 4px 0; }
.issues li.error { color: #b91c1c; }
.issues li.warning { color: #b45309; }
.sev { font-weight: 600; margin-right: 6px; }
.ok { color: #15803d; }
.conflict { color: #b91c1c; }
textarea { width: 100%; box-sizing: border-box; margin-top: 8px; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.actions { display: flex; gap: 8px; margin-top: 8px; }
button { padding: 6px 16px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.5; }
button.reject { border-color: #fca5a5; color: #b91c1c; }
.hint { color: var(--muted); }
</style>
