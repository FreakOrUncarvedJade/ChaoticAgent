<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ApiError, getScorecard, type Scorecard } from "../api/client";

const props = defineProps<{ sessionId: string }>();

const card = ref<Scorecard | null>(null);
const error = ref("");
const loading = ref(false);

const itemOrder = ["coverage", "hard_constraints", "fairness"] as const;

const items = computed(() =>
  card.value ? itemOrder.map((key) => card.value!.items[key]) : [],
);

watch(
  () => props.sessionId,
  async () => {
    card.value = null;
    error.value = "";
    if (!props.sessionId) return;
    loading.value = true;
    try {
      card.value = await getScorecard(props.sessionId);
    } catch (e) {
      // 结果尚未产生（409）时静默隐藏评分卡，其余错误显式提示。
      if (!(e instanceof ApiError && e.status === 409)) {
        error.value = e instanceof Error ? e.message : "评分加载失败";
      }
    } finally {
      loading.value = false;
    }
  },
  { immediate: true },
);
</script>

<template>
  <section v-if="card" class="scorecard">
    <div class="head">
      <h3>排班质量评分</h3>
      <span class="grade" :class="`grade-${card.grade.toLowerCase()}`">
        {{ card.grade }} · {{ card.overall }} 分
      </span>
    </div>

    <p v-if="card.review_required" class="warn">存在覆盖缺口或硬约束违规，建议人工复核。</p>

    <div class="items">
      <div v-for="item in items" :key="item.label" class="item">
        <div class="item-head">
          <span>{{ item.label }}</span>
          <strong>{{ item.score }}</strong>
        </div>
        <div class="bar"><span :style="{ width: `${item.score}%` }" /></div>
        <span class="detail">{{ item.detail }}</span>
      </div>
    </div>

    <div class="metrics">
      <span>成本 {{ card.metrics.cost.toFixed(0) }} 元</span>
      <span>总工时 {{ card.metrics.total_hours }}h</span>
      <span>夜班 {{ card.metrics.night_shifts }}</span>
      <span>周末班 {{ card.metrics.weekend_shifts }}</span>
      <span>工时基尼 {{ card.metrics.gini_hours.toFixed(3) }}</span>
    </div>
  </section>

  <p v-else-if="error" class="hint">{{ error }}</p>
</template>

<style scoped>
.scorecard { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h3 { margin: 0; font-size: 15px; }
.grade { padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: var(--primary-weak); color: var(--primary); }
.grade-a { background: #dcfce7; color: #166534; }
.grade-b { background: #dbeafe; color: #1e40af; }
.grade-c { background: #fef3c7; color: #92400e; }
.grade-d { background: #fee2e2; color: #991b1b; }
.warn { margin: 0; font-size: 12px; color: #b45309; }
.items { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.item { display: flex; flex-direction: column; gap: 4px; }
.item-head { display: flex; justify-content: space-between; font-size: 13px; }
.bar { height: 6px; border-radius: 999px; background: var(--border); overflow: hidden; }
.bar span { display: block; height: 100%; background: var(--primary); }
.detail { font-size: 12px; color: var(--muted); }
.metrics { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--muted); }
.hint { font-size: 12px; color: var(--muted); }
@media print {
  .scorecard { display: none !important; }
}
</style>