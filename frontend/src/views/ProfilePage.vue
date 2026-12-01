<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { useToastStore } from "../stores/toast";

const auth = useAuthStore();
const toast = useToastStore();
const route = useRoute();
const router = useRouter();
const form = reactive({ old_password: "", new_password: "", confirm: "" });
const error = ref("");
const saving = ref(false);
const forceChange = computed(
  () => route.query.force === "1" && auth.user?.must_change_password === true,
);

async function onChangePassword(): Promise<void> {
  error.value = "";
  if (form.new_password.length < 8) {
    error.value = "新密码至少 8 位";
    return;
  }
  if (form.new_password !== form.confirm) {
    error.value = "两次输入的新密码不一致";
    return;
  }
  saving.value = true;
  try {
    await auth.changePassword(form.old_password, form.new_password);
    toast.push("success", "密码已更新，其他设备的登录已失效");
    form.old_password = "";
    form.new_password = "";
    form.confirm = "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : "修改失败";
  } finally {
    saving.value = false;
  }
}

async function onLogout(): Promise<void> {
  await auth.logout();
  await router.replace({ name: "login" });
}
</script>

<template>
  <div class="profile">
    <section class="card">
      <h2>账号信息</h2>
      <dl>
        <dt>用户名</dt>
        <dd>{{ auth.user?.username }}</dd>
        <dt>创建时间</dt>
        <dd>{{ auth.user?.created_at ? new Date(auth.user.created_at).toLocaleString() : "—" }}</dd>
        <dt>上次登录</dt>
        <dd>{{ auth.user?.last_login_at ? new Date(auth.user.last_login_at).toLocaleString() : "—" }}</dd>
      </dl>
      <button type="button" class="btn" @click="onLogout">退出登录</button>
    </section>

    <section class="card">
      <h2>修改密码</h2>
      <p v-if="forceChange" class="force-notice">请先修改临时密码后再继续使用系统。</p>
      <form class="password-form" @submit.prevent="onChangePassword">
        <label class="field">
          当前密码
          <input v-model="form.old_password" class="input" type="password" autocomplete="current-password" />
        </label>
        <label class="field">
          新密码
          <input v-model="form.new_password" class="input" type="password" autocomplete="new-password" />
        </label>
        <label class="field">
          确认新密码
          <input v-model="form.confirm" class="input" type="password" autocomplete="new-password" />
        </label>
        <p v-if="error" class="form-error">{{ error }}</p>
        <button class="btn btn-primary" type="submit" :disabled="saving">
          {{ saving ? "提交中…" : "更新密码" }}
        </button>
      </form>
    </section>
  </div>
</template>

<style scoped>
.profile { display: grid; gap: 16px; max-width: 720px; margin: 0 auto; }
h2 { margin: 0 0 12px; font-size: 18px; }
dl { display: grid; grid-template-columns: 96px 1fr; gap: 8px; margin: 0 0 16px; font-size: 14px; }
dt { color: var(--muted); }
dd { margin: 0; }
.password-form { display: flex; flex-direction: column; gap: 12px; }
.force-notice {
  margin: 0 0 12px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--primary-weak);
  color: var(--primary);
  font-size: 13px;
}
</style>
