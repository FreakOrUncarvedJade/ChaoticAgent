import { createRouter, createWebHistory } from "vue-router";
import AuthLayout from "./layouts/AuthLayout.vue";
import MainLayout from "./layouts/MainLayout.vue";
import AuditDashboardPage from "./views/AuditDashboardPage.vue";
import EmployeePortalPage from "./views/EmployeePortalPage.vue";
import KbPage from "./views/KbPage.vue";
import LlmSettingsPage from "./views/LlmSettingsPage.vue";
import LoginPage from "./views/LoginPage.vue";
import ProfilePage from "./views/ProfilePage.vue";
import TemplatesPage from "./views/TemplatesPage.vue";
import WorkforcePage from "./views/WorkforcePage.vue";
import WorkspaceView from "./views/WorkspaceView.vue";
import OperationsPage from "./views/workforce/OperationsPage.vue";
import SupervisorAssistantPage from "./views/workforce/SupervisorAssistantPage.vue";
import { useAuthStore } from "./stores/auth";
import { useWorkforceStore } from "./stores/workforce";

let workforceOwnerId: string | null = null;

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
        { path: "workforce", name: "workforce", component: WorkforcePage },
        { path: "workforce/todos", name: "workforce-todos", component: OperationsPage },
        { path: "workforce/assistant", name: "workforce-assistant", component: SupervisorAssistantPage },
        { path: "me", name: "me", component: EmployeePortalPage },
        { path: "settings/api", name: "settings-api", component: LlmSettingsPage },
        { path: "settings/kb", name: "settings-kb", component: KbPage },
        { path: "audit", name: "audit-dashboard", component: AuditDashboardPage },
        { path: "settings/profile", name: "settings-profile", component: ProfilePage },
      ],
    },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});

router.beforeEach(async (to) => {
  const auth = useAuthStore();
  const wf = useWorkforceStore();
  if (!auth.loaded) await auth.fetchMe();
  if (!auth.user) {
    workforceOwnerId = null;
    wf.reset();
    if (to.meta.public) return true;
    return { name: "login", query: to.fullPath === "/" ? {} : { redirect: to.fullPath } };
  }
  if (to.meta.public) return { name: "workspace" };
  const user = auth.user;
  // Reload the workforce profile when the signed-in user changes, so a previous user's role is never reused.
  // A failed load stays uncached: owner id is only recorded on success so the next navigation retries.
  if (workforceOwnerId !== user.id) {
    if (await wf.load()) workforceOwnerId = user.id;
  }
  // The profile call may have hit a 401 and cleared the session.
  if (!auth.user) return { name: "login" };
  if (wf.loaded) {
    if (to.name === "me" && wf.role !== "employee") return { name: "workforce" };
    if (to.name === "workforce" && wf.role === "employee") return { name: "me" };
    if (to.name === "workforce-todos" && wf.role === "employee") return { name: "me" };
    if (to.name === "workforce-assistant" && wf.role === "employee") return { name: "me" };
  }
  if (to.name === "settings-kb" && !user.is_admin) return { name: "workspace" };
  if (to.name === "audit-dashboard" && !user.is_admin) return { name: "workspace" };
  if (user.must_change_password && to.name !== "settings-profile") {
    return { name: "settings-profile", query: { force: "1" } };
  }
  return true;
});
