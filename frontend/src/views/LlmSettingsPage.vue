<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import type { LlmTestResult } from "../api/client";
import { useSettingsStore } from "../stores/settings";
import { useToastStore } from "../stores/toast";

const store = useSettingsStore();
const toast = useToastStore();
const form = reactive({
  provider: "mock" as "mock" | "dashscope" | "openai",
  base_url: "",
  model: "",
  api_key: "",
});
const masked = ref("");
const updatedAt = ref<string | null>(null);
const testing = ref(false);
const testResult = ref<LlmTestResult | null>(null);
const error = ref("");

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

onMounted(async () => {
  try {
    const data = await store.load();
    form.provider = data.provider;
    form.base_url = data.base_url;
    form.model = data.model;
    masked.value = data.api_key_masked;
    updatedAt.value = data.updated_at;
  } catch (e) {
    error.value = message(e);
  }
});

async function onSave(): Promise<void> {
  error.value = "";
  try {
    await store.save({
      provider: form.provider,
      base_url: form.base_url.trim(),
      model: form.model.trim(),
      api_key: form.api_key.trim() || undefined,
    });
    const saved = store.llm;
    if (saved) {
      masked.value = saved.api_key_masked;
      updatedAt.value = saved.updated_at;
    }
    form.api_key = "";
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  }
}

async function onTest(): Promise<void> {
  testing.value = true;
  testResult.value = null;
  try {
    testResult.value = await store.test();
    toast.push(
      testResult.value.ok ? "success" : "error",
      `${testResult.value.message}（${testResult.value.latency_ms} ms）`,
    );
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    testing.value = false;
  }
}
</script>

<template>
  <section class="settings card">
    <header>
      <h2>模型接入配置</h2>
      <p class="hint">配置全局生效；新排班会话会自动使用最新配置，无需重启服务。</p>
    </header>

    <label class="field">
      接入方式
      <select v-model="form.provider" class="input">
        <option value="mock">mock（离线，不调用外部模型）</option>
        <option value="dashscope">DashScope（OpenAI 兼容）</option>
        <option value="openai">OpenAI 兼容端点</option>
      </select>
    </label>

    <label class="field">
      Base URL
      <input v-model="form.base_url" class="input" placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1" />
    </label>

    <label class="field">
      模型名称
      <input v-model="form.model" class="input" placeholder="qwen3.7-flash" />
    </label>

    <label class="field">
      API Key
      <input
        v-model="form.api_key"
        class="input"
        type="password"
        autocomplete="off"
        :placeholder="masked ? `已保存：${masked}（留空则不修改）` : '未保存'"
      />
      <span class="hint">Key 以加密形式存储，接口只返回脱敏值。</span>
    </label>

    <p v-if="updatedAt" class="hint">最近保存：{{ new Date(updatedAt).toLocaleString() }}</p>
    <p v-if="error" class="form-error">{{ error }}</p>
    <p v-if="testResult" class="hint">
      连通性：{{ testResult.ok ? "正常" : "失败" }} · {{ testResult.message }}
    </p>

    <div class="actions">
      <button type="button" class="btn btn-primary" :disabled="store.saving" @click="onSave">
        {{ store.saving ? "保存中…" : "保存配置" }}
      </button>
      <button type="button" class="btn" :disabled="testing" @click="onTest">
        {{ testing ? "测试中…" : "测试连接" }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.settings { display: flex; flex-direction: column; gap: 14px; max-width: 640px; margin: 0 auto; }
.settings h2 { margin: 0 0 4px; font-size: 18px; }
.actions { display: flex; gap: 8px; }
</style>
