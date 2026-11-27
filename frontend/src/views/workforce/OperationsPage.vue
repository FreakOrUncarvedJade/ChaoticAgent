<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import * as api from "../../api/workforce";

const items = ref<api.OperationsSummaryItem[]>([]);
const loading = ref(false);
const error = ref("");

const hasAction = computed(() => items.value.some((item) => item.counts.pending + item.counts.declined > 0));

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    items.value = (await api.getOperationsSummary()).items;
  } catch (e) {
    items.value = [];
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="todos">
    <header class="head">
      <div>
        <h2>排班待办</h2>
        <p class="hint">按团队汇总最新一期班表的确认情况；待确认/已拒绝优先。</p>
      </div>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "刷新中…" : "刷新" }}
      </button>
    </header>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="loading" class="hint">加载中…</p>
    <p v-else-if="!items.length && !error" class="hint">
      暂无团队。请先到「团队排班」创建团队并发布班表。
    </p>
    <p v-else-if="!hasAction && !error" class="hint">所有团队都已处理完，暂无待办。</p>

    <div v-if="items.length" class="cards">
      <article
        v-for="item in items"
        :key="item.team_id"
        class="card todo-card"
        :class="{ urgent: item.counts.pending + item.counts.declined > 0 }"
      >
        <h3>{{ item.team_name }}</h3>
        <p v-if="!item.publication" class="hint">暂无已发布班表</p>
        <template v-else>
          <p class="hint">
            v{{ item.publication.version }} · {{ item.publication.period_start }} 起
            {{ item.publication.days }} 天
          </p>
          <p class="counts">
            <span class="pending">待确认 {{ item.counts.pending }}</span>
            <span class="declined">已拒绝 {{ item.counts.declined }}</span>
            <span class="confirmed">已确认 {{ item.counts.confirmed }}</span>
          </p>
        </template>
        <router-link
          class="btn btn-primary"
          :to="{ path: '/workforce', query: { team: item.team_id, tab: 'publications' } }"
        >
          查看并处理
        </router-link>
      </article>
    </div>
  </section>
</template>

<style scoped>
.todos { display: flex; flex-direction: column; gap: 14px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.head h2 { margin: 0 0 4px; font-size: 18px; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }
.todo-card { display: flex; flex-direction: column; gap: 10px; }
.todo-card.urgent { border-color: #f59e0b; }
.todo-card h3 { margin: 0; font-size: 16px; }
.counts { display: flex; flex-wrap: wrap; gap: 10px; font-size: 13px; margin: 0; }
.counts .pending { color: #b45309; }
.counts .declined { color: #b91c1c; }
.counts .confirmed { color: #15803d; }
</style>
