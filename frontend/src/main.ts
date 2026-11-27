import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import { onUnauthorized } from "./api/client";
import { router } from "./router";
import { useAuthStore } from "./stores/auth";
import "./styles/theme.css";

const pinia = createPinia();
const app = createApp(App);
app.use(pinia).use(router);

onUnauthorized(() => {
  useAuthStore(pinia).clear();
  const current = router.currentRoute.value;
  if (current.name !== "login") {
    void router.replace({ name: "login", query: { redirect: current.fullPath } });
  }
});

app.mount("#app");
