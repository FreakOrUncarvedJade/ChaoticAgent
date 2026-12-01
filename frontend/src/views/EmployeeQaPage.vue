<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import {
  ApiError,
  askEmployeeQuestion,
  getRagHistory,
  getRagQuota,
  type RagHistoryItem,
  type RagQuota,
} from "../api/client";

const QUESTION_MAX = 100;

const question = ref("");
const asking = ref(false);
const error = ref("");
const quota = ref<RagQuota | null>(null);
const answer = ref("");
const citations = ref<string[]>([]);
const history = ref<RagHistoryItem[]>([]);

const counter = computed(() => `${question.value.length}/${QUESTION_MAX}`);
const canAsk = computed(() => question.value.trim().length > 0 && !asking.value);

function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429) return "今日 token 额度已用完，请明天再试。";
    if (err.status === 403) return "制度问答未启用或无权访问。";
    if (err.status === 503) return "制度库或模型暂时不可用，请稍后再试。";
    return err.message;
  }
  return "请求失败，请稍后再试。";
}

async function refreshQuota(): Promise<void> {
  try {
    quota.value = await getRagQuota();
  } catch {
    // 额度只作提示，读取失败不阻塞提问。
  }
}

async function loadHistory(): Promise<void> {
  try {
    history.value = await getRagHistory(20);
  } catch {
    // 历史加载失败不阻塞提问。
  }
}

async function onSubmit(): Promise<void> {
  const text = question.value.trim();
  if (!text || asking.value) return;
  error.value = "";
  asking.value = true;
  try {
    const result = await askEmployeeQuestion(text);
    answer.value = result.answer;
    citations.value = result.citations;
    quota.value = result.quota;
    question.value = "";
    await loadHistory();
  } catch (err) {
    error.value = errorText(err);
    await refreshQuota();
  } finally {
    asking.value = false;
  }
}

onMounted(async () => {
  await Promise.all([refreshQuota(), loadHistory()]);
});
</script>

<template>
  <div class="qa">
    <section class="card">
      <div class="head">
        <h2>制度问答</h2>
        <span v-if="quota" class="quota" data-testid="qa-quota">
          今日剩余 {{ quota.remaining }} / {{ quota.daily_limit }} token（已用 {{ quota.used_today }}）
        </span>
      </div>
      <p v-if="quota && !quota.enabled" class="notice">制度问答当前已停用，请联系管理员。</p>
      <form class="ask-form" @submit.prevent="onSubmit">
        <label class="field">
          你的问题（不超过 {{ QUESTION_MAX }} 字）
          <textarea
            v-model="question"
            class="input"
            rows="3"
            :maxlength="QUESTION_MAX"
            data-testid="qa-input"
            placeholder="例如：请假需要提前几天申请？"
          />
        </label>
        <div class="row">
          <span class="hint" data-testid="qa-counter">{{ counter }}</span>
          <button class="btn btn-primary" type="submit" :disabled="!canAsk" data-testid="qa-submit">
            {{ asking ? "查询中…" : "提问" }}
          </button>
        </div>
      </form>
      <p v-if="error" class="form-error" data-testid="qa-error">{{ error }}</p>
      <div v-if="answer" class="answer" data-testid="qa-answer">
        <p class="answer-text">{{ answer }}</p>
        <div v-if="citations.length" class="citations">
          <span class="hint">来源条款：</span>
          <span v-for="name in citations" :key="name" class="citation" data-testid="qa-citation">
            {{ name }}
          </span>
        </div>
      </div>
    </section>

    <section class="card">
      <h2>最近提问</h2>
      <p v-if="!history.length" class="hint">暂无提问记录。</p>
      <ul v-else class="history">
        <li v-for="item in history" :key="item.id" data-testid="qa-history-item">
          <div class="history-head">
            <strong>{{ item.question }}</strong>
            <span class="hint">{{ new Date(item.created_at).toLocaleString() }}</span>
          </div>
          <p class="history-answer">{{ item.answer }}</p>
          <p v-if="item.citations.length" class="hint">来源：{{ item.citations.join("、") }}</p>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.qa { display: grid; gap: 16px; max-width: 900px; margin: 0 auto; }
h2 { margin: 0; font-size: 18px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.quota { font-size: 13px; color: var(--muted); }
.ask-form { display: flex; flex-direction: column; gap: 10px; }
.ask-form textarea { resize: vertical; min-height: 76px; }
.row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.notice {
  margin: 0 0 12px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--primary-weak);
  color: var(--primary);
  font-size: 13px;
}
.answer {
  margin-top: 14px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--border);
}
.answer-text { margin: 0; white-space: pre-wrap; line-height: 1.7; }
.citations { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 10px; }
.citation {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--primary-weak);
  color: var(--primary);
  font-size: 12px;
}
.history { list-style: none; margin: 0; padding: 0; display: grid; gap: 12px; }
.history li { padding-top: 12px; border-top: 1px solid var(--border); }
.history li:first-child { padding-top: 0; border-top: 0; }
.history-head { display: flex; justify-content: space-between; gap: 12px; font-size: 14px; }
.history-answer { margin: 6px 0; font-size: 14px; line-height: 1.6; white-space: pre-wrap; }
</style>