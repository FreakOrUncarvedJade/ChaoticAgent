<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import NotificationBell from "../components/NotificationBell.vue";
import { useAuthStore } from "../stores/auth";
import { useThemeStore } from "../stores/theme";
import { useWorkforceStore } from "../stores/workforce";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const theme = useThemeStore();
const wf = useWorkforceStore();

// 员工端不展示「智能排班」入口，品牌链接直达我的班表。
const brandTo = computed(() => (wf.role === "employee" ? "/me" : "/"));
const brandLabel = computed(() => (wf.role === "employee" ? "员工中心" : "智能排班"));

async function onLogout(): Promise<void> {
  await auth.logout();
  await router.replace({ name: "login" });
}
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <router-link class="brand" :to="brandTo">{{ brandLabel }}</router-link>
      <nav class="nav">
        <router-link
          v-if="auth.user?.is_admin"
          to="/"
          class="nav-item"
          :class="{ active: route.name === 'workspace' }"
        >
          工作台
        </router-link>
        <router-link
          v-if="wf.role !== 'employee'"
          to="/workforce"
          class="nav-item"
          :class="{ active: route.name === 'workforce' }"
          :aria-current="route.name === 'workforce' ? 'page' : undefined"
        >
          团队排班
        </router-link>
        <router-link
          v-if="wf.role !== 'employee'"
          to="/workforce/todos"
          class="nav-item"
          :class="{ active: route.name === 'workforce-todos' }"
          :aria-current="route.name === 'workforce-todos' ? 'page' : undefined"
        >
          排班待办
        </router-link>
        <router-link
          v-if="wf.role !== 'employee'"
          to="/workforce/assistant"
          class="nav-item"
          :class="{ active: route.name === 'workforce-assistant' }"
          :aria-current="route.name === 'workforce-assistant' ? 'page' : undefined"
        >
          值班助手
        </router-link>
        <router-link
          v-if="wf.role === 'employee'"
          to="/me"
          class="nav-item"
          :class="{ active: route.name === 'me' }"
          :aria-current="route.name === 'me' ? 'page' : undefined"
        >
          我的班表
        </router-link>
        <router-link
          v-if="wf.role === 'employee'"
          to="/me/qa"
          class="nav-item"
          :class="{ active: route.name === 'me-qa' }"
          :aria-current="route.name === 'me-qa' ? 'page' : undefined"
        >
          制度问答
        </router-link>
        <router-link
          v-if="auth.user?.is_admin"
          to="/templates"
          class="nav-item"
          :class="{ active: route.name === 'templates' }"
        >
          排班模板
        </router-link>
        <router-link
          v-if="auth.user?.is_admin"
          to="/settings/api"
          class="nav-item"
          :class="{ active: route.name === 'settings-api' }"
        >
          API 配置
        </router-link>
        <router-link
          v-if="auth.user?.is_admin"
          to="/settings/kb"
          class="nav-item"
          :class="{ active: route.name === 'settings-kb' }"
          :aria-current="route.name === 'settings-kb' ? 'page' : undefined"
        >
          知识库
        </router-link>
        <router-link
          v-if="auth.user?.is_admin"
          to="/settings/employee-rag"
          class="nav-item"
          :class="{ active: route.name === 'settings-employee-rag' }"
          :aria-current="route.name === 'settings-employee-rag' ? 'page' : undefined"
        >
          员工问答
        </router-link>
        <router-link
          v-if="auth.user?.is_admin"
          to="/audit"
          class="nav-item"
          :class="{ active: route.name === 'audit-dashboard' }"
          :aria-current="route.name === 'audit-dashboard' ? 'page' : undefined"
        >
          审计看板
        </router-link>
        <router-link
          to="/settings/profile"
          class="nav-item"
          :class="{ active: route.name === 'settings-profile' }"
        >
          个人中心
        </router-link>
      </nav>
      <div class="tools">
        <NotificationBell />
        <button type="button" class="btn" @click="theme.cycle()">主题：{{ theme.label }}</button>
        <span class="user">{{ auth.user?.username }}</span>
        <button type="button" class="btn" @click="onLogout">退出</button>
      </div>
    </header>
    <main class="content"><router-view /></main>
  </div>
</template>

<style scoped>
.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 10px 24px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
}
.brand { font-weight: 700; color: var(--text); text-decoration: none; }
.nav { display: flex; gap: 4px; flex: 1; }
.nav-item {
  padding: 6px 12px;
  border-radius: 8px;
  color: var(--muted);
  text-decoration: none;
  font-size: 14px;
}
.nav-item.active { background: var(--primary-weak); color: var(--primary); }
.tools { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.user { color: var(--muted); }
.content { max-width: 1200px; margin: 0 auto; padding: 20px 24px 40px; }
@media (max-width: 720px) {
  .topbar { flex-wrap: wrap; padding: 10px 16px; }
  .nav { order: 3; width: 100%; overflow-x: auto; }
  .content { padding: 16px; }
}
@media print {
  .topbar { display: none !important; }
  .content { max-width: none; padding: 0; }
}
</style>
