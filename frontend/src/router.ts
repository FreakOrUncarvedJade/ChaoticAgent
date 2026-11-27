import { createRouter, createWebHistory } from "vue-router";
import AuthLayout from "./layouts/AuthLayout.vue";
import MainLayout from "./layouts/MainLayout.vue";
import LlmSettingsPage from "./views/LlmSettingsPage.vue";
import LoginPage from "./views/LoginPage.vue";
import ProfilePage from "./views/ProfilePage.vue";
import TemplatesPage from "./views/TemplatesPage.vue";
import WorkspaceView from "./views/WorkspaceView.vue";
import { useAuthStore } from "./stores/auth";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/login",
      component: AuthLayout,
      children: [{ path: "", name: "login", component: LoginPage, meta: { public: true } }],
    },
    {
      path: "/",
      component: MainLayout,
      children: [
        { path: "", name: "workspace", component: WorkspaceView },
        { path: "templates", name: "templates", component: TemplatesPage },
        { path: "settings/api", name: "settings-api", component: LlmSettingsPage },
        { path: "settings/profile", name: "settings-profile", component: ProfilePage },
      ],
    },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});

router.beforeEach(async (to) => {
  const auth = useAuthStore();
  if (!auth.loaded) await auth.fetchMe();
  if (!to.meta.public && !auth.user) {
    return { name: "login", query: to.fullPath === "/" ? {} : { redirect: to.fullPath } };
  }
  if (to.meta.public && auth.user) return { name: "workspace" };
  return true;
});
