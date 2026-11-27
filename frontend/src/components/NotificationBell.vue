<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";

interface Item {
  id: string;
  title: string;
  link: string;
  read: boolean;
}

const unread = ref(0);
const items = ref<Item[]>([]);
let timer: number | undefined;

async function load() {
  try {
    const resp = await fetch("/workforce-api/notifications", { credentials: "include" });
    if (!resp.ok) return;
    const data = (await resp.json()) as { items: Item[]; unread: number };
    items.value = data.items;
    unread.value = data.unread;
  } catch {
    // 通知轮询失败不打断主流程，下一轮再试。
  }
}

onMounted(() => {
  load();
  timer = window.setInterval(load, 60000);
});
onUnmounted(() => {
  if (timer) window.clearInterval(timer);
});
</script>

<template>
  <details class="notifications">
    <summary>通知<span v-if="unread"> ({{ unread }})</span></summary>
    <ul>
      <li v-for="item in items" :key="item.id">
        <router-link :to="item.link || '/me'">{{ item.title }}</router-link>
      </li>
      <li v-if="!items.length">暂无通知</li>
    </ul>
  </details>
</template>

<style scoped>
.notifications { position: relative; font-size: 13px; color: var(--muted); }
.notifications summary { cursor: pointer; padding: 6px 8px; }
.notifications ul {
  position: absolute;
  right: 0;
  z-index: 20;
  min-width: 220px;
  margin: 4px 0 0;
  padding: 8px 12px 8px 28px;
  list-style: disc;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  line-height: 1.8;
}
.notifications a { color: var(--text); text-decoration: none; }
.notifications a:hover { color: var(--primary); }
</style>
