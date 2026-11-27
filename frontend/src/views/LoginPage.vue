<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const username = ref("");
const password = ref("");
const error = ref("");
const submitting = ref(false);

async function onSubmit(): Promise<void> {
  if (!username.value.trim() || !password.value) return;
  submitting.value = true;
  error.value = "";
  try {
    await auth.login(username.value.trim(), password.value);
    const redirect = typeof route.query.redirect === "string" ? route.query.redirect : "/";
    await router.replace(redirect);
  } catch (e) {
    error.value = e instanceof Error ? e.message : "登录失败";
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <form class="login-form" @submit.prevent="onSubmit">
    <h2>登录</h2>
    <label class="field">
      账号
      <input v-model="username" class="input" autocomplete="username" placeholder="admin" />
    </label>
    <label class="field">
      密码
      <input
        v-model="password"
        class="input"
        type="password"
        autocomplete="current-password"
        placeholder="请输入密码"
      />
    </label>
    <p v-if="error" class="form-error">{{ error }}</p>
    <button class="btn btn-primary" type="submit" :disabled="submitting || !username || !password">
      {{ submitting ? "登录中…" : "登录" }}
    </button>
    <p class="hint">首次登录请使用管理员账号，并在「个人中心」修改初始密码。</p>
  </form>
</template>

<style scoped>
.login-form { display: flex; flex-direction: column; gap: 14px; }
.login-form h2 { margin: 0; font-size: 18px; }
</style>
