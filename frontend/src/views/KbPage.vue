<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import type { KbDocument, KbStatus } from "../api/client";
import { deleteKbDocument, listKbDocuments, reindexKb, uploadKbDocument } from "../api/client";
import DocAuditPanel from "../components/DocAuditPanel.vue";
import { askConfirm } from "../services/dialog";
import { useToastStore } from "../stores/toast";

const toast = useToastStore();
const status = ref<KbStatus | null>(null);
const documents = ref<KbDocument[]>([]);
const loading = ref(false);
const busy = ref(false);
const error = ref("");
const selectedName = ref("");
const selectedContent = ref("");
const fileInput = ref<HTMLInputElement | null>(null);
const auditPanel = ref<InstanceType<typeof DocAuditPanel> | null>(null);

const canUpload = computed(
  () => Boolean(selectedName.value && selectedContent.value.trim() && !busy.value),
);

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function size(bytes: number): string {
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    const data = await listKbDocuments();
    documents.value = data.documents;
    status.value = {
      corpus_version: data.corpus_version,
      semantic_available: data.semantic_available,
      rerank_available: data.rerank_available,
      chunks: data.chunks,
    };
  } catch (e) {
    error.value = message(e);
  } finally {
    loading.value = false;
  }
}

async function onFileChange(event: Event): Promise<void> {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) {
    selectedName.value = "";
    selectedContent.value = "";
    return;
  }
  selectedName.value = file.name;
  selectedContent.value = await file.text();
}

async function onUpload(): Promise<void> {
  if (!canUpload.value) return;
  busy.value = true;
  error.value = "";
  try {
    const result = await uploadKbDocument({
      name: selectedName.value,
      content: selectedContent.value,
    });
    toast.push("success", `已提交审计：${result.audit_id}，审计通过后自动入库`);
    selectedName.value = "";
    selectedContent.value = "";
    if (fileInput.value) fileInput.value.value = "";
    // 审计通过后才会入库，这里只刷新审计面板，不刷新语料列表。
    void auditPanel.value?.refresh();
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  } finally {
    busy.value = false;
  }
}

async function onDelete(name: string): Promise<void> {
  if (!(await askConfirm(`确认删除 ${name}？删除后会立即重建索引。`, { danger: true, title: "删除文档" }))) return;
  busy.value = true;
  error.value = "";
  try {
    await deleteKbDocument(name);
    toast.push("success", `已删除 ${name}`);
    await load();
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  } finally {
    busy.value = false;
  }
}

async function onReindex(): Promise<void> {
  busy.value = true;
  error.value = "";
  try {
    const result = await reindexKb();
    toast.push("success", `索引已重建，共 ${result.chunks} 个片段`);
    await load();
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="kb">
    <header class="page-head">
      <div>
        <h2>SOP 知识库</h2>
        <p class="hint">维护值班助手检索使用的制度与 SOP 文档；上传后先进入审计，通过后自动入库。</p>
      </div>
      <button type="button" class="btn" :disabled="busy || loading" @click="onReindex">
        {{ busy ? "处理中…" : "重建索引" }}
      </button>
    </header>

    <p v-if="error" class="form-error">{{ error }}</p>

    <div v-if="status" class="stats card">
      <div class="stat">
        <span class="label">语料版本</span>
        <strong>{{ status.corpus_version }}</strong>
      </div>
      <div class="stat">
        <span class="label">片段数</span>
        <strong>{{ status.chunks }}</strong>
      </div>
      <div class="stat">
        <span class="label">语义检索</span>
        <strong>{{ status.semantic_available ? "可用" : "不可用（仅关键词）" }}</strong>
      </div>
      <div class="stat">
        <span class="label">重排</span>
        <strong>{{ status.rerank_available ? "可用" : "不可用" }}</strong>
      </div>
    </div>

    <section class="card">
      <h3>语料文档</h3>
      <p v-if="loading" class="hint">加载中…</p>
      <p v-else-if="documents.length === 0" class="hint">
        还没有语料文档，先上传一份 .md 制度。
      </p>
      <table v-else class="table">
        <thead>
          <tr>
            <th>文档</th>
            <th>大小</th>
            <th>片段</th>
            <th>索引</th>
            <th>更新时间</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in documents" :key="doc.name">
            <td>{{ doc.name }}</td>
            <td>{{ size(doc.size_bytes) }}</td>
            <td>{{ doc.chunks }}</td>
            <td>
              <span class="badge" :class="doc.indexed ? 'badge-ok' : 'badge-warn'">
                {{ doc.indexed ? "已索引" : "待重建" }}
              </span>
            </td>
            <td>{{ new Date(doc.modified_at).toLocaleString() }}</td>
            <td class="actions">
              <button type="button" class="btn btn-danger" :disabled="busy" @click="onDelete(doc.name)">
                删除
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <DocAuditPanel ref="auditPanel" scope="admin" @ingested="load" />

    <form class="card uploader" @submit.prevent="onUpload">
      <h3>上传语料</h3>
      <p class="hint">仅支持 .md 文件，单个文件不超过 200 KB。</p>
      <input ref="fileInput" type="file" accept=".md" @change="onFileChange" />
      <p v-if="selectedName" class="hint">
        已选择：{{ selectedName }}（{{ selectedContent.length }} 字符）
      </p>
      <div>
        <button type="submit" class="btn btn-primary" :disabled="!canUpload">
          {{ busy ? "提交中…" : "提交审计" }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.kb { display: flex; flex-direction: column; gap: 16px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.page-head h2 { margin: 0 0 4px; font-size: 18px; }
.card h3 { margin: 0 0 8px; font-size: 15px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
.stat { display: flex; flex-direction: column; gap: 4px; }
.label { color: var(--muted); font-size: 12px; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th,
.table td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
.table th { color: var(--muted); font-weight: 500; }
.actions { text-align: right; }
.badge { padding: 2px 8px; border-radius: 999px; font-size: 12px; }
.badge-ok { background: var(--primary-weak); color: var(--success); }
.badge-warn { background: var(--surface-alt); color: var(--muted); }
.btn-danger { border-color: var(--danger); color: var(--danger); }
.uploader { display: flex; flex-direction: column; gap: 10px; }
</style>