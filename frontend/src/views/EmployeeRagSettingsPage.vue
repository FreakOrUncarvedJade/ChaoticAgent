<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import {
  ApiError,
  deleteKbDocument,
  getEmployeeRagSettings,
  getRagUsage,
  listKbDocuments,
  listRagQuotas,
  reindexKb,
  saveEmployeeRagSettings,
  setRagQuota,
  uploadKbDocument,
  type KbDocument,
  type RagQuotaList,
  type RagUsage,
} from "../api/client";
import DocAuditPanel from "../components/DocAuditPanel.vue";

const form = reactive({ enabled: true, daily_token_limit: 20000 });
const quotas = ref<RagQuotaList | null>(null);
const usage = ref<RagUsage | null>(null);
const documents = ref<KbDocument[]>([]);
const drafts = reactive<Record<string, string | number>>({});
const docName = ref("");
const docContent = ref("");
const message = ref("");
const error = ref("");
const saving = ref(false);
const uploading = ref(false);
const auditPanel = ref<InstanceType<typeof DocAuditPanel> | null>(null);

function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  return "请求失败，请稍后再试。";
}

async function loadSettings(): Promise<void> {
  const data = await getEmployeeRagSettings();
  form.enabled = data.enabled;
  form.daily_token_limit = data.daily_token_limit;
}

async function loadQuotas(): Promise<void> {
  quotas.value = await listRagQuotas();
  for (const row of quotas.value.items) {
    drafts[row.username] = row.daily_token_limit === null ? "" : String(row.daily_token_limit);
  }
}

async function loadUsage(): Promise<void> {
  usage.value = await getRagUsage(7);
}

async function loadDocuments(): Promise<void> {
  try {
    const data = await listKbDocuments("employee");
    documents.value = data.documents;
  } catch (err) {
    error.value = errorText(err);
  }
}

async function loadAll(): Promise<void> {
  error.value = "";
  try {
    await Promise.all([loadSettings(), loadQuotas(), loadUsage(), loadDocuments()]);
  } catch (err) {
    error.value = errorText(err);
  }
}

async function onSaveSettings(): Promise<void> {
  error.value = "";
  message.value = "";
  saving.value = true;
  try {
    const data = await saveEmployeeRagSettings({
      enabled: form.enabled,
      daily_token_limit: form.daily_token_limit,
    });
    form.enabled = data.enabled;
    form.daily_token_limit = data.daily_token_limit;
    message.value = "设置已保存";
    await loadQuotas();
  } catch (err) {
    error.value = errorText(err);
  } finally {
    saving.value = false;
  }
}

async function onSaveQuota(username: string): Promise<void> {
  error.value = "";
  message.value = "";
  // number 类型输入框的 v-model 会自动把值转成数字，这里统一按字符串处理。
  const raw = String(drafts[username] ?? "").trim();
  const limit = raw === "" ? null : Number(raw);
  if (limit !== null && (!Number.isInteger(limit) || limit < 1)) {
    error.value = "额度必须是大于 0 的整数，留空表示使用默认额度";
    return;
  }
  try {
    await setRagQuota(username, limit);
    message.value = `已更新 ${username} 的额度`;
    await loadQuotas();
  } catch (err) {
    error.value = errorText(err);
  }
}

async function onFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  if (!file.name.endsWith(".md")) {
    error.value = "只支持 .md 文件";
    return;
  }
  docName.value = file.name;
  docContent.value = await file.text();
}

async function onUpload(): Promise<void> {
  error.value = "";
  message.value = "";
  if (!docName.value.endsWith(".md") || !docContent.value.trim()) {
    error.value = "请填写 .md 文件名与制度内容";
    return;
  }
  uploading.value = true;
  try {
    const result = await uploadKbDocument(
      { name: docName.value, content: docContent.value },
      "employee",
    );
    message.value = `已提交审计：${result.audit_id}，审计通过后员工即可检索`;
    docContent.value = "";
    auditPanel.value?.refresh();
    await loadUsage();
  } catch (err) {
    error.value = errorText(err);
  } finally {
    uploading.value = false;
  }
}

async function onDelete(name: string): Promise<void> {
  error.value = "";
  message.value = "";
  try {
    await deleteKbDocument(name, "employee");
    message.value = `已删除 ${name}`;
    await loadDocuments();
  } catch (err) {
    error.value = errorText(err);
  }
}

async function onReindex(): Promise<void> {
  error.value = "";
  message.value = "";
  try {
    const result = await reindexKb("employee");
    message.value = `已重建索引，共 ${result.chunks} 个片段`;
    await loadDocuments();
  } catch (err) {
    error.value = errorText(err);
  }
}

onMounted(loadAll);
</script>

<template>
  <div class="page">
    <section class="card">
      <h2>员工问答设置</h2>
      <p class="hint">
        员工问答使用独立的员工制度库；员工提问不超过 100 字，回答不做截断。token 额度按北京时间每日重置。
      </p>
      <form class="settings-form" @submit.prevent="onSaveSettings">
        <label class="check">
          <input v-model="form.enabled" type="checkbox" data-testid="rag-enabled" />
          启用员工制度问答
        </label>
        <label class="field">
          每名员工每日默认 token 额度
          <input
            v-model.number="form.daily_token_limit"
            class="input"
            type="number"
            min="1"
            step="1000"
            data-testid="rag-daily-limit"
          />
        </label>
        <button class="btn btn-primary" type="submit" :disabled="saving" data-testid="rag-save">
          {{ saving ? "保存中…" : "保存设置" }}
        </button>
      </form>
      <p v-if="message" class="ok">{{ message }}</p>
      <p v-if="error" class="form-error" data-testid="rag-error">{{ error }}</p>
    </section>

    <section class="card">
      <div class="head">
        <h2>员工额度覆盖</h2>
        <span class="hint">默认 {{ quotas?.daily_limit ?? form.daily_token_limit }} token / 天</span>
      </div>
      <table class="table">
        <thead>
          <tr>
            <th>员工</th>
            <th>今日已用</th>
            <th>剩余</th>
            <th>专属额度（留空 = 默认）</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in quotas?.items ?? []" :key="row.user_id">
            <td>{{ row.username }}</td>
            <td>{{ row.used_today }}</td>
            <td>{{ row.remaining }}</td>
            <td>
              <input
                v-model="drafts[row.username]"
                class="input quota-input"
                type="number"
                min="1"
                placeholder="默认"
                :data-testid="`rag-quota-${row.username}`"
              />
            </td>
            <td>
              <button class="btn" type="button" @click="onSaveQuota(row.username)">保存</button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card">
      <div class="head">
        <h2>员工制度库</h2>
        <button class="btn" type="button" @click="onReindex">重建索引</button>
      </div>
      <p v-if="!documents.length" class="hint">暂无文档，上传 .md 制度文件后员工即可检索。</p>
      <ul v-else class="docs">
        <li v-for="doc in documents" :key="doc.name">
          <span>{{ doc.name }}</span>
          <span class="hint">{{ doc.chunks }} 个片段</span>
          <button class="btn" type="button" @click="onDelete(doc.name)">删除</button>
        </li>
      </ul>
      <div class="upload">
        <p class="hint">提交后先审计，通过后才会进入员工制度库。</p>
        <label class="field">
          文件名（.md）
          <input v-model="docName" class="input" placeholder="leave-policy.md" />
        </label>
        <input type="file" accept=".md,text/markdown" @change="onFile" />
        <label class="field">
          内容
          <textarea v-model="docContent" class="input" rows="6" placeholder="# 请假制度…" />
        </label>
        <button class="btn btn-primary" type="button" :disabled="uploading" @click="onUpload">
          {{ uploading ? "提交中…" : "提交审计" }}
        </button>
      </div>
    </section>

    <DocAuditPanel ref="auditPanel" scope="employee" @ingested="loadDocuments" />

    <section class="card">
      <h2>近 7 天用量</h2>
      <p v-if="usage" class="hint">
        合计 {{ usage.total_requests }} 次提问，{{ usage.total_tokens }} token
      </p>
      <table class="table">
        <thead>
          <tr>
            <th>日期</th>
            <th>提问次数</th>
            <th>token 消耗</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="day in usage?.days ?? []" :key="day.date">
            <td>{{ day.date }}</td>
            <td>{{ day.requests }}</td>
            <td>{{ day.tokens }}</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>

<style scoped>
.page { display: grid; gap: 16px; max-width: 980px; margin: 0 auto; }
h2 { margin: 0; font-size: 18px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.settings-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 16px; margin-top: 12px; }
.check { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.field input[type="number"] { width: 200px; }
.table { width: 100%; border-collapse: collapse; font-size: 14px; }
.table th,
.table td { padding: 8px; border-bottom: 1px solid var(--border); text-align: left; }
.table th { color: var(--muted); font-weight: 500; }
.quota-input { width: 120px; }
.docs { list-style: none; margin: 0 0 16px; padding: 0; display: grid; gap: 8px; }
.docs li { display: flex; align-items: center; gap: 12px; font-size: 14px; }
.docs li span:first-child { flex: 1; }
.upload { display: flex; flex-direction: column; gap: 12px; padding-top: 12px; border-top: 1px solid var(--border); }
.upload textarea { resize: vertical; }
.ok { margin: 8px 0 0; color: var(--primary); font-size: 13px; }
</style>