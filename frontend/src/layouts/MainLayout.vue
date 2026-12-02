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
  gap: 20px;
  padding: 12px 28px;
  border-bottom: 1px solid var(--border);
  background: var(--topbar-bg);
  backdrop-filter: blur(14px) saturate(140%);
  -webkit-backdrop-filter: blur(14px) saturate(140%);
}
.brand {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  font-weight: 750;
  font-size: 16px;
  letter-spacing: 0.2px;
  color: var(--text);
  text-decoration: none;
  white-space: nowrap;
}
.brand::before {
  content: "";
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: linear-gradient(135deg, #2fd6d1, #0fa3a0);
  box-shadow: 0 0 0 4px var(--primary-weak);
}
.nav {
  display: flex;
  gap: 4px;
  flex: 1;
  overflow-x: auto;
  scrollbar-width: none;
}
.nav::-webkit-scrollbar {
  display: none;
}
.nav-item {
  padding: 7px 14px;
  border-radius: 999px;
  color: var(--muted);
  text-decoration: none;
  font-size: 13.5px;
  white-space: nowrap;
  transition: background 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;
}
.nav-item:hover {
  background: var(--surface-alt);
  color: var(--text);
}
.nav-item.active {
  background: var(--primary-weak);
  color: var(--primary-hover);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px rgba(19, 181, 177, 0.16);
}
html[data-theme="dark"] .nav-item.active {
  color: var(--primary);
}
.tools { display: flex; align-items: center; gap: 10px; font-size: 13px; }
.user {
  padding: 4px 11px;
  border-radius: 999px;
  background: var(--surface-alt);
  color: var(--muted);
  white-space: nowrap;
}
.content { max-width: 1240px; margin: 0 auto; padding: 28px 28px 48px; }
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
