<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useSessionStore } from "../stores/session";

const store = useSessionStore();
const selected = ref<number | null>(null);

const constraints = computed(() =>
  (store.problem?.constraints ?? []).map((constraint, index) => ({ ...constraint, index })),
);
const hard = computed(() => constraints.value.filter((item) => item.level === "hard"));
const soft = computed(() => constraints.value.filter((item) => item.level === "soft"));
const issues = computed(() => store.pendingGate?.validation?.issues ?? []);
const unbound = computed(() => issues.value.filter((issue) => issue.constraint_index == null));

const constraintKey = computed(() =>
  constraints.value
    .map((item) => `${item.type}|${item.level}|${item.weight}|${JSON.stringify(item.params)}`)
    .join(";"),
);

watch(constraintKey, () => {
  selected.value = null;
});

function issuesOf(index: number) {
  return issues.value.filter((issue) => issue.constraint_index === index);
}

function paramsText(params: Record<string, unknown>): string {
  return JSON.stringify(params);
}
</script>

<template>
  <section class="constraints-view">
    <p v-if="!constraints.length" class="empty">暂无约束数据，请先在「排班表」中发起一次排班。</p>
    <template v-else>
      <h3>硬约束（{{ hard.length }}）</h3>
      <ul class="constraint-list">
        <li
          v-for="item in hard"
          :key="item.index"
          :class="{ selected: selected === item.index, flagged: issuesOf(item.index).length > 0 }"
          @click="selected = selected === item.index ? null : item.index"
        >
          <span class="tag hard">hard</span>
          <strong>{{ item.type }}</strong>
          <code>{{ paramsText(item.params) }}</code>
          <span v-if="issuesOf(item.index).length" class="badge">{{ issuesOf(item.index).length }} 条提示</span>
          <ul v-if="selected === item.index && issuesOf(item.index).length" class="issue-list">
            <li v-for="(issue, i) in issuesOf(item.index)" :key="i" :class="issue.severity">{{ issue.message }}</li>
          </ul>
        </li>
      </ul>

      <h3>软约束（{{ soft.length }}）</h3>
      <ul class="constraint-list">
        <li
          v-for="item in soft"
          :key="item.index"
          :class="{ selected: selected === item.index, flagged: issuesOf(item.index).length > 0 }"
          @click="selected = selected === item.index ? null : item.index"
        >
          <span class="tag soft">soft</span>
          <strong>{{ item.type }}</strong>
          <code>{{ paramsText(item.params) }}</code>
          <span class="weight">权重 {{ item.weight }}</span>
          <span v-if="issuesOf(item.index).length" class="badge">{{ issuesOf(item.index).length }} 条提示</span>
          <ul v-if="selected === item.index && issuesOf(item.index).length" class="issue-list">
            <li v-for="(issue, i) in issuesOf(item.index)" :key="i" :class="issue.severity">{{ issue.message }}</li>
          </ul>
        </li>
      </ul>

      <template v-if="unbound.length">
        <h3>未关联具体约束的提示</h3>
        <ul class="issue-list standalone">
          <li v-for="(issue, i) in unbound" :key="i" :class="issue.severity">{{ issue.message }}</li>
        </ul>
      </template>
    </template>
  </section>
</template>

<style scoped>
.constraints-view { display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.constraints-view h3 { margin: 8px 0 4px; font-size: 14px; }
.empty { color: var(--muted); }
.constraint-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.constraint-list > li { padding: 8px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
.constraint-list > li.flagged { border-color: #fca5a5; }
.constraint-list > li.selected { box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.25); }
.tag { display: inline-block; min-width: 40px; margin-right: 8px; padding: 1px 6px; border-radius: 4px; font-size: 11px; text-align: center; }
.tag.hard { background: #fee2e2; color: #b91c1c; }
.tag.soft { background: #fef3c7; color: #b45309; }
code { margin-left: 8px; color: var(--muted); }
.weight { margin-left: 8px; color: var(--muted); }
.badge { margin-left: 8px; color: #b91c1c; }
.issue-list { margin: 6px 0 0; padding-left: 18px; }
.issue-list li.error { color: #b91c1c; }
.issue-list li.warning { color: #b45309; }
.issue-list.standalone { margin: 0; }
</style>
