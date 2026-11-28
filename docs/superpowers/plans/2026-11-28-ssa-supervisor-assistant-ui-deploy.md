# SSA Supervisor Assistant UI & Deployment Implementation Plan（计划 4/4）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 增加 `/workforce/assistant` 页面、store 与 API 客户端；补齐 `Dockerfile.kb`、compose、环境变量与端到端验收。

**Architecture:** 页面复用现有 `MainLayout` 与 workforce API 客户端；store 持有对话与场景状态；纯函数抽到 `assistantLogic.ts` 便于 Vitest；kb 用独立镜像与 compose 服务。

**Tech Stack:** Vue 3 + TypeScript + Vite + Pinia + Vitest；Docker Compose。

**Spec:** `docs/superpowers/specs/2026-11-28-ssa-workforce-supervisor-assistant-design.md`（§12、§16、§18）

**Series:** 第 4 份，依赖计划 1–3。

## Global Constraints

- 员工（`role=employee`）不得进入 `/workforce/assistant`，路由守卫回 `/me`。
- 场景卡必须同时展示事实与 LLM 文案；知识库无命中不得展示模型常识。
- 保存笔记前必须弹确认。
- 模型与索引目录不入库；compose 只挂载只读模型。
- 前端构建必须通过；现有 115 个测试不得回归。

## Review Focus

- **员工越权**：直接输入 URL 必须被守卫重定向，不能看到主管页面。
- **无团队**：未选择团队时发送/生成必须提示，不能请求空 `team_id`。
- **引用未命中**：`citations_valid=false` 时必须显示提示，不能把未引用片段当结论。
- **降级**：`degraded=true` 时必须显示黄色提示，不能让用户以为 AI 正常生成。
- **保存失败**：API 失败时保留表单内容，不能清空用户输入。

---

### Task 1: API 客户端、类型与 store

**Files:**
- Modify: `frontend/src/api/workforce.ts`
- Create: `frontend/src/stores/supervisorAssistant.ts`
- Create: `frontend/src/views/workforce/assistantLogic.ts`
- Test: `frontend/src/views/workforce/assistantLogic.test.ts`
- Test: `frontend/src/stores/supervisorAssistant.test.ts`

**Interfaces:**
- Produces: `assistantChat`、`assistantBrief`、`assistantHandover`、`assistantNotice`、`saveAssistantNote`、`listAssistantNotes`；`useSupervisorAssistantStore`；`trimMessages`、`formatCitation`、`uncitedHits`。

- [ ] **Step 1: 写失败测试**

```ts
// frontend/src/views/workforce/assistantLogic.test.ts
import { describe, expect, it } from "vitest";
import { formatCitation, trimMessages, uncitedHits } from "./assistantLogic";

describe("assistantLogic", () => {
  it("keeps the last 20 messages", () => {
    const messages = Array.from({ length: 25 }, (_, i) => ({ role: "user" as const, content: String(i) }));
    expect(trimMessages(messages)).toHaveLength(20);
    expect(trimMessages(messages)[0].content).toBe("5");
  });

  it("formats a citation with heading and source", () => {
    expect(
      formatCitation({ chunk_id: "a", content: "x", source: "complaint.md", heading: "受理", score: 0.9 }),
    ).toBe("受理（complaint.md）");
  });

  it("lists hits that were not cited", () => {
    const hits = [
      { chunk_id: "a", content: "x", source: "s.md", heading: "A", score: 1 },
      { chunk_id: "b", content: "y", source: "s.md", heading: "B", score: 1 },
    ];
    expect(uncitedHits(hits, ["a"]).map((hit) => hit.chunk_id)).toEqual(["b"]);
  });
});
```

```ts
// frontend/src/stores/supervisorAssistant.test.ts
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("../api/workforce", () => ({
  assistantChat: vi.fn(async () => ({
    reply: "没有待处理事项",
    tool_calls: [],
    citations: [],
    citations_valid: true,
    model: "mock",
    prompt_version: "v1",
    degraded: false,
  })),
  assistantBrief: vi.fn(),
  assistantHandover: vi.fn(),
  assistantNotice: vi.fn(),
  saveAssistantNote: vi.fn(),
  listAssistantNotes: vi.fn(async () => ({ items: [] })),
}));

import * as api from "../api/workforce";
import { useSupervisorAssistantStore } from "./supervisorAssistant";

describe("supervisorAssistant store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("appends user and assistant messages", async () => {
    const store = useSupervisorAssistantStore();
    await store.send("t1", "今天有什么要处理的？");
    expect(store.messages.map((m) => m.content)).toEqual(["今天有什么要处理的？", "没有待处理事项"]);
  });

  it("rolls back the user message on failure", async () => {
    vi.mocked(api.assistantChat).mockRejectedValueOnce(new Error("boom"));
    const store = useSupervisorAssistantStore();
    await store.send("t1", "hi");
    expect(store.messages).toHaveLength(0);
    expect(store.error).toBeTruthy();
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend; npx vitest run src/views/workforce/assistantLogic.test.ts src/stores/supervisorAssistant.test.ts`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现**

`frontend/src/api/workforce.ts` 追加：

```ts
export interface AssistantMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantToolCall {
  name: string;
  ok: boolean;
  summary: string;
}

export interface AssistantCitation {
  chunk_id: string;
  content: string;
  source: string;
  heading: string;
  score: number;
  rerank_score?: number;
}

export interface AssistantChatResponse {
  reply: string;
  tool_calls: AssistantToolCall[];
  citations: AssistantCitation[];
  citations_valid: boolean;
  model: string;
  prompt_version: string;
  degraded: boolean;
}

export interface DailyBriefNarrative {
  title: string;
  summary: string;
  highlights: string[];
  risks: string[];
  actions: string[];
  citation_ids: string[];
}

export interface BriefResponse {
  facts: Record<string, unknown>;
  narrative: DailyBriefNarrative;
  degraded: boolean;
}

export interface HandoverNote {
  summary: string;
  key_events: string[];
  pending_items: string[];
  next_shift_notes: string[];
  checklist: string[];
}

export interface HandoverResponse {
  content: HandoverNote;
  facts: Record<string, unknown>;
  degraded?: boolean;
}

export interface NoticeResponse {
  title: string;
  body: string;
  recipients: { employee_id: string; display_name: string }[];
}

export interface ShiftNote {
  id: string;
  team_id: string;
  kind: "handover" | "brief";
  note_date: string;
  shift_id: string | null;
  content: Record<string, unknown>;
  status: string;
  author_user_id: string;
  created_at: string;
}

export function assistantChat(teamId: string, messages: AssistantMessage[]) {
  return request<AssistantChatResponse>("/assistant/chat", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, messages }),
  });
}

export function assistantBrief(teamId: string, date: string) {
  return request<BriefResponse>("/assistant/brief", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, date }),
  });
}

export function assistantHandover(teamId: string, date: string, shiftId: string | null, freeText: string) {
  return request<HandoverResponse>("/assistant/handover/draft", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, date, shift_id: shiftId, free_text: freeText }),
  });
}

export function assistantNotice(teamId: string) {
  return request<NoticeResponse>("/assistant/notice/draft", {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, tone: "concise" }),
  });
}

export function saveAssistantNote(payload: {
  team_id: string;
  kind: "handover" | "brief";
  note_date: string;
  shift_id?: string | null;
  content: Record<string, unknown>;
  status?: "draft" | "final";
}) {
  return request<ShiftNote>("/assistant/notes", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listAssistantNotes(teamId: string, kind?: "handover" | "brief") {
  const suffix = kind ? `&kind=${kind}` : "";
  return request<{ items: ShiftNote[] }>(`/assistant/notes?team_id=${teamId}${suffix}`);
}
```

`frontend/src/views/workforce/assistantLogic.ts`：

```ts
import type { AssistantCitation, AssistantMessage } from "../../api/workforce";

export function trimMessages(messages: AssistantMessage[], max = 20): AssistantMessage[] {
  return messages.slice(-max);
}

export function formatCitation(citation: AssistantCitation): string {
  return `${citation.heading}（${citation.source}）`;
}

export function uncitedHits(hits: AssistantCitation[], citedIds: string[]): AssistantCitation[] {
  const cited = new Set(citedIds);
  return hits.filter((hit) => !cited.has(hit.chunk_id));
}
```

`frontend/src/stores/supervisorAssistant.ts`：

```ts
import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/workforce";
import type {
  AssistantCitation,
  AssistantMessage,
  AssistantToolCall,
  BriefResponse,
  HandoverResponse,
  NoticeResponse,
  ShiftNote,
} from "../api/workforce";
import { trimMessages } from "../views/workforce/assistantLogic";

export const useSupervisorAssistantStore = defineStore("supervisorAssistant", () => {
  const messages = ref<AssistantMessage[]>([]);
  const loading = ref(false);
  const error = ref("");
  const toolCalls = ref<AssistantToolCall[]>([]);
  const citations = ref<AssistantCitation[]>([]);
  const citationsValid = ref(true);
  const degraded = ref(false);
  const brief = ref<BriefResponse | null>(null);
  const handover = ref<HandoverResponse | null>(null);
  const notice = ref<NoticeResponse | null>(null);
  const notes = ref<ShiftNote[]>([]);
  let generation = 0;

  async function send(teamId: string, text: string): Promise<void> {
    const content = text.trim();
    if (!teamId || !content || loading.value) return;
    const current = generation;
    messages.value.push({ role: "user", content });
    loading.value = true;
    error.value = "";
    try {
      const resp = await api.assistantChat(teamId, trimMessages(messages.value));
      if (current !== generation) return;
      messages.value.push({ role: "assistant", content: resp.reply });
      toolCalls.value = resp.tool_calls;
      citations.value = resp.citations;
      citationsValid.value = resp.citations_valid;
      degraded.value = resp.degraded;
    } catch (e) {
      if (current !== generation) return;
      messages.value.pop();
      error.value = e instanceof Error ? e.message : String(e);
    } finally {
      if (current === generation) loading.value = false;
    }
  }

  async function loadBrief(teamId: string, date: string): Promise<void> {
    error.value = "";
    try {
      brief.value = await api.assistantBrief(teamId, date);
      degraded.value = brief.value.degraded;
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function draftHandover(teamId: string, date: string, shiftId: string | null, freeText: string): Promise<void> {
    error.value = "";
    try {
      handover.value = await api.assistantHandover(teamId, date, shiftId, freeText);
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function draftNotice(teamId: string): Promise<void> {
    error.value = "";
    try {
      notice.value = await api.assistantNotice(teamId);
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  }

  async function saveNote(payload: Parameters<typeof api.saveAssistantNote>[0]): Promise<void> {
    await api.saveAssistantNote(payload);
    notes.value = (await api.listAssistantNotes(payload.team_id, payload.kind)).items;
  }

  async function loadNotes(teamId: string, kind?: "handover" | "brief"): Promise<void> {
    notes.value = (await api.listAssistantNotes(teamId, kind)).items;
  }

  function reset(): void {
    generation += 1;
    messages.value = [];
    toolCalls.value = [];
    citations.value = [];
    citationsValid.value = true;
    degraded.value = false;
    brief.value = null;
    handover.value = null;
    notice.value = null;
    notes.value = [];
    error.value = "";
    loading.value = false;
  }

  return {
    messages, loading, error, toolCalls, citations, citationsValid, degraded,
    brief, handover, notice, notes,
    send, loadBrief, draftHandover, draftNotice, saveNote, loadNotes, reset,
  };
});
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend; npx vitest run src/views/workforce/assistantLogic.test.ts src/stores/supervisorAssistant.test.ts`
Expected: 5 passed。

- [ ] **Step 5: 提交**

```bash
git add frontend/src/api/workforce.ts frontend/src/stores/supervisorAssistant.ts frontend/src/views/workforce/assistantLogic.ts frontend/src/views/workforce/assistantLogic.test.ts frontend/src/stores/supervisorAssistant.test.ts
git commit -m "feat: add the supervisor assistant api and store"
```

---

### Task 2: 页面与组件

**Files:**
- Create: `frontend/src/views/workforce/SupervisorAssistantPage.vue`
- Create: `frontend/src/views/workforce/AssistantChatPanel.vue`
- Create: `frontend/src/views/workforce/DailyBriefCard.vue`
- Create: `frontend/src/views/workforce/HandoverCard.vue`
- Create: `frontend/src/views/workforce/NoticeCard.vue`
- Create: `frontend/src/views/workforce/CitationList.vue`
- Test: `frontend/src/views/workforce/SupervisorAssistantPage.test.ts`

**Interfaces:**
- Consumes: `useSupervisorAssistantStore`、`useWorkforceStore`、`api.listTeams`。

- [ ] **Step 1: 写失败测试**

```ts
// frontend/src/views/workforce/SupervisorAssistantPage.test.ts
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../../api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/workforce")>();
  return {
    ...actual,
    listTeams: vi.fn(async () => ({ items: [] })),
    assistantChat: vi.fn(async () => ({ reply: "ok", tool_calls: [], citations: [], citations_valid: true, model: "m", prompt_version: "v", degraded: false })),
  };
});

import SupervisorAssistantPage from "./SupervisorAssistantPage.vue";

describe("SupervisorAssistantPage", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("prompts for a team before sending", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/workforce/assistant", component: SupervisorAssistantPage }],
    });
    await router.push("/workforce/assistant");
    const wrapper = mount(SupervisorAssistantPage, { global: { plugins: [router] } });
    await flushPromises();
    await wrapper.find("textarea").setValue("今天有什么要处理的？");
    await wrapper.find("form").trigger("submit");
    expect(wrapper.text()).toContain("请先选择团队");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend; npx vitest run src/views/workforce/SupervisorAssistantPage.test.ts`
Expected: FAIL（组件不存在）。

- [ ] **Step 3: 实现**

`SupervisorAssistantPage.vue`（骨架，样式沿用现有 `OperationsPage.vue` 的类名风格）：

```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import * as api from "../../api/workforce";
import AssistantChatPanel from "./AssistantChatPanel.vue";
import DailyBriefCard from "./DailyBriefCard.vue";
import HandoverCard from "./HandoverCard.vue";
import NoticeCard from "./NoticeCard.vue";

type Tab = "chat" | "brief" | "handover" | "notice";
const tabs: { key: Tab; label: string }[] = [
  { key: "chat", label: "对话" },
  { key: "brief", label: "每日简报" },
  { key: "handover", label: "交接班" },
  { key: "notice", label: "催确认" },
];
const tab = ref<Tab>("chat");
const teams = ref<api.Team[]>([]);
const teamId = ref("");
const notice = ref("");

onMounted(async () => {
  teams.value = (await api.listTeams()).items;
  teamId.value = teams.value[0]?.id ?? "";
});

function requireTeam(): boolean {
  if (!teamId.value) {
    notice.value = "请先选择团队";
    return false;
  }
  notice.value = "";
  return true;
}
</script>

<template>
  <main class="assistant-page">
    <header class="head">
      <h1>值班助手</h1>
      <select v-model="teamId">
        <option value="" disabled>选择团队</option>
        <option v-for="team in teams" :key="team.id" :value="team.id">{{ team.name }}</option>
      </select>
    </header>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <nav class="tabs">
      <button
        v-for="item in tabs"
        :key="item.key"
        type="button"
        :class="{ active: tab === item.key }"
        @click="tab = item.key"
      >
        {{ item.label }}
      </button>
    </nav>
    <AssistantChatPanel v-if="tab === 'chat'" :team-id="teamId" :require-team="requireTeam" />
    <DailyBriefCard v-else-if="tab === 'brief'" :team-id="teamId" :require-team="requireTeam" />
    <HandoverCard v-else-if="tab === 'handover'" :team-id="teamId" :require-team="requireTeam" />
    <NoticeCard v-else :team-id="teamId" :require-team="requireTeam" />
  </main>
</template>

<style scoped>
.assistant-page { display: flex; flex-direction: column; gap: 12px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head h1 { margin: 0; font-size: 20px; }
.tabs { display: flex; gap: 8px; }
.tabs button { padding: 6px 14px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
.tabs button.active { border-color: var(--primary); color: var(--primary); }
.notice { color: #b45309; }
</style>
```

`AssistantChatPanel.vue`：

```vue
<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";
import CitationList from "./CitationList.vue";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const input = ref("");

async function onSubmit(): Promise<void> {
  if (!props.requireTeam()) return;
  const text = input.value;
  input.value = "";
  await store.send(props.teamId, text);
}
</script>

<template>
  <section class="chat">
    <div class="messages">
      <p v-if="!store.messages.length" class="hint">试试问：「今天有什么要处理的？」或「客诉怎么升级？」</p>
      <p v-for="(message, index) in store.messages" :key="index" :class="message.role">{{ message.content }}</p>
    </div>
    <ul v-if="store.toolCalls.length" class="trace">
      <li v-for="call in store.toolCalls" :key="call.name">{{ call.name }}：{{ call.summary }}</li>
    </ul>
    <CitationList :citations="store.citations" :valid="store.citationsValid" />
    <p v-if="store.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
    <p v-if="store.error" class="error">{{ store.error }}</p>
    <form class="composer" @submit.prevent="onSubmit">
      <textarea v-model="input" :disabled="store.loading" rows="2" placeholder="输入问题" />
      <button type="submit" :disabled="store.loading || !input.trim()">{{ store.loading ? "思考中…" : "发送" }}</button>
    </form>
  </section>
</template>

<style scoped>
.chat { display: flex; flex-direction: column; gap: 10px; }
.messages { display: flex; flex-direction: column; gap: 6px; min-height: 120px; }
.messages .user { align-self: flex-end; background: var(--surface-alt); padding: 6px 10px; border-radius: 8px; }
.messages .assistant { color: var(--text); }
.hint { color: var(--muted); }
.trace { margin: 0; padding-left: 18px; color: var(--muted); font-size: 12px; }
.composer { display: flex; gap: 8px; }
.composer textarea { flex: 1; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.error { color: #b91c1c; }
.degraded { color: #b45309; }
</style>
```

`CitationList.vue`：

```vue
<script setup lang="ts">
import type { AssistantCitation } from "../../api/workforce";
import { formatCitation } from "./assistantLogic";

defineProps<{ citations: AssistantCitation[]; valid: boolean }>();
</script>

<template>
  <section v-if="citations.length" class="citations">
    <p v-if="!valid" class="warn">部分引用未在检索结果中找到，已忽略。</p>
    <ul>
      <li v-for="citation in citations" :key="citation.chunk_id">
        <strong>{{ formatCitation(citation) }}</strong>
        <span>{{ citation.content }}</span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.citations { border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.citations ul { margin: 0; padding-left: 18px; }
.citations li { margin-bottom: 6px; }
.citations span { display: block; color: var(--muted); }
.warn { color: #b45309; }
</style>
```

`DailyBriefCard.vue`：

```vue
<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const day = ref(new Date().toISOString().slice(0, 10));

async function onGenerate(): Promise<void> {
  if (!props.requireTeam()) return;
  await store.loadBrief(props.teamId, day.value);
}

async function onSave(): Promise<void> {
  if (!store.brief) return;
  await store.saveNote({
    team_id: props.teamId,
    kind: "brief",
    note_date: day.value,
    content: store.brief.narrative as unknown as Record<string, unknown>,
    status: "final",
  });
}
</script>

<template>
  <section class="card">
    <div class="row">
      <input v-model="day" type="date" />
      <button type="button" @click="onGenerate">生成简报</button>
      <button type="button" :disabled="!store.brief" @click="onSave">保存简报</button>
    </div>
    <p v-if="store.degraded" class="degraded">AI 文案不可用，已使用固定模板。</p>
    <div v-if="store.brief" class="grid">
      <div>
        <h3>事实</h3>
        <pre>{{ JSON.stringify(store.brief.facts, null, 2) }}</pre>
      </div>
      <div>
        <h3>{{ store.brief.narrative.title }}</h3>
        <p>{{ store.brief.narrative.summary }}</p>
        <h4>风险</h4>
        <ul><li v-for="item in store.brief.narrative.risks" :key="item">{{ item }}</li></ul>
        <h4>建议</h4>
        <ul><li v-for="item in store.brief.narrative.actions" :key="item">{{ item }}</li></ul>
      </div>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.row { display: flex; gap: 8px; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
pre { background: var(--surface-alt); padding: 8px; border-radius: 6px; overflow: auto; font-size: 12px; }
.degraded { color: #b45309; }
.error { color: #b91c1c; }
</style>
```

`HandoverCard.vue`：

```vue
<script setup lang="ts">
import { ref } from "vue";
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();
const day = ref(new Date().toISOString().slice(0, 10));
const shiftId = ref("");
const freeText = ref("");

async function onDraft(): Promise<void> {
  if (!props.requireTeam()) return;
  await store.draftHandover(props.teamId, day.value, shiftId.value || null, freeText.value);
}

async function onSave(): Promise<void> {
  if (!store.handover) return;
  await store.saveNote({
    team_id: props.teamId,
    kind: "handover",
    note_date: day.value,
    shift_id: shiftId.value || null,
    content: store.handover.content as unknown as Record<string, unknown>,
    status: "final",
  });
}
</script>

<template>
  <section class="card">
    <div class="row">
      <input v-model="day" type="date" />
      <input v-model="shiftId" placeholder="班次（可选）" />
      <button type="button" @click="onDraft">生成草稿</button>
      <button type="button" :disabled="!store.handover" @click="onSave">保存记录</button>
    </div>
    <textarea v-model="freeText" rows="4" placeholder="今天发生了什么、有哪些待办与注意事项" />
    <div v-if="store.handover" class="preview">
      <h3>{{ store.handover.content.summary }}</h3>
      <h4>关键事件</h4>
      <ul><li v-for="item in store.handover.content.key_events" :key="item">{{ item }}</li></ul>
      <h4>待办</h4>
      <ul><li v-for="item in store.handover.content.pending_items" :key="item">{{ item }}</li></ul>
      <h4>下一班注意</h4>
      <ul><li v-for="item in store.handover.content.next_shift_notes" :key="item">{{ item }}</li></ul>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
textarea { width: 100%; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.preview { border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.error { color: #b91c1c; }
</style>
```

`NoticeCard.vue`：

```vue
<script setup lang="ts">
import { useSupervisorAssistantStore } from "../../stores/supervisorAssistant";

const props = defineProps<{ teamId: string; requireTeam: () => boolean }>();
const store = useSupervisorAssistantStore();

async function onDraft(): Promise<void> {
  if (!props.requireTeam()) return;
  await store.draftNotice(props.teamId);
}

async function copy(): Promise<void> {
  if (store.notice) await navigator.clipboard.writeText(store.notice.body);
}
</script>

<template>
  <section class="card">
    <button type="button" @click="onDraft">生成催确认文案</button>
    <div v-if="store.notice">
      <h3>{{ store.notice.title }}</h3>
      <p>{{ store.notice.body }}</p>
      <p class="muted">收件人：{{ store.notice.recipients.map((r) => r.display_name).join("、") || "无" }}</p>
      <button type="button" @click="copy">复制正文</button>
      <p class="muted">一期只预览，不发送。</p>
    </div>
    <p v-if="store.error" class="error">{{ store.error }}</p>
  </section>
</template>

<style scoped>
.card { display: flex; flex-direction: column; gap: 10px; }
.muted { color: var(--muted); }
.error { color: #b91c1c; }
</style>
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend; npx vitest run src/views/workforce/SupervisorAssistantPage.test.ts`
Expected: 1 passed。

- [ ] **Step 5: 提交**

```bash
git add frontend/src/views/workforce/SupervisorAssistantPage.vue frontend/src/views/workforce/AssistantChatPanel.vue frontend/src/views/workforce/DailyBriefCard.vue frontend/src/views/workforce/HandoverCard.vue frontend/src/views/workforce/NoticeCard.vue frontend/src/views/workforce/CitationList.vue frontend/src/views/workforce/SupervisorAssistantPage.test.ts
git commit -m "feat: add the supervisor assistant page"
```

---

### Task 3: 路由、导航与守卫

**Files:**
- Modify: `frontend/src/router.ts`
- Modify: `frontend/src/layouts/MainLayout.vue`

**Interfaces:**
- Produces: `/workforce/assistant`（`name: "workforce-assistant"`）；员工访问重定向 `/me`。

- [ ] **Step 1: 写失败测试（守卫）**

```ts
// frontend/src/router.test.ts
import { describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("./api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/workforce")>();
  return {
    ...actual,
    fetchProfile: vi.fn(async () => ({ role: "employee", teams: [], employee_id: "e1" })),
  };
});

import { router } from "./router";
import { useAuthStore } from "./stores/auth";

describe("router guard", () => {
  it("redirects employees away from the assistant page", async () => {
    setActivePinia(createPinia());
    const auth = useAuthStore();
    auth.loaded = true;
    auth.user = { id: "u1", username: "E1", is_admin: false } as never;
    await router.push("/workforce/assistant");
    expect(router.currentRoute.value.name).toBe("me");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend; npx vitest run src/router.test.ts`
Expected: FAIL（路由不存在或未重定向）。

- [ ] **Step 3: 实现**

`frontend/src/router.ts`：
- import `SupervisorAssistantPage`。
- 路由增加：

```ts
{ path: "workforce/assistant", name: "workforce-assistant", component: SupervisorAssistantPage },
```

- 守卫增加：

```ts
if (to.name === "workforce-assistant" && wf.role === "employee") return { name: "me" };
```

`frontend/src/layouts/MainLayout.vue`：在「排班待办」后增加：

```vue
<router-link
  v-if="wf.role !== 'employee'"
  to="/workforce/assistant"
  class="nav-item"
  :class="{ active: route.name === 'workforce-assistant' }"
  :aria-current="route.name === 'workforce-assistant' ? 'page' : undefined"
>
  值班助手
</router-link>
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend; npx vitest run src/router.test.ts`
Expected: 1 passed。

- [ ] **Step 5: 提交**

```bash
git add frontend/src/router.ts frontend/src/router.test.ts frontend/src/layouts/MainLayout.vue
git commit -m "feat: route managers to the supervisor assistant"
```

---

### Task 4: 部署、环境变量与端到端验收

**Files:**
- Create: `Dockerfile.kb`
- Modify: `docker-compose.yml`
- Modify: `.env.example`
- Modify: `.env.docker.example`
- Modify: `README.md`

**Interfaces:**
- Produces: `ssa-kb:local` 镜像、`kb` 服务、`SSA_KB_URL` 配置、验收命令。

- [ ] **Step 1: 写部署文件**

`Dockerfile.kb`：

```dockerfile
FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL}

WORKDIR /app
COPY pyproject.toml ./
COPY common ./common
COPY kb_service ./kb_service
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install ".[rag]" \
    && useradd --create-home --uid 10001 ssa
USER ssa
WORKDIR /app
EXPOSE 8006
CMD ["python", "-m", "uvicorn", "kb_service.main:app", "--host", "0.0.0.0", "--port", "8006"]
```

`docker-compose.yml` 增加：

```yaml
  kb:
    build:
      context: .
      dockerfile: Dockerfile.kb
    image: ssa-kb:local
    container_name: ssa-kb
    restart: unless-stopped
    environment:
      SSA_KB_CORPUS_DIR: /app/docs/sop
      SSA_KB_INDEX_DIR: /app/kb_index
      SSA_KB_MODEL_DIR: /models
      SSA_KB_REQUIRE_MODELS: "1"
      SSA_KB_DEVICE: cpu
      SSA_SERVICE_TOKEN: ${SSA_SERVICE_TOKEN:-}
    volumes:
      - ./docs/sop:/app/docs/sop:ro
      - kb_index:/app/kb_index
      - ./BAAI--bge-small-zh-v1.5:/models/BAAI--bge-small-zh-v1.5:ro
      - ./bge-reranker-v2-m3:/models/bge-reranker-v2-m3:ro
    ports:
      - "8006:8006"
    healthcheck:
      test: ["CMD", "python", "-c", "import sys, urllib.request; req=urllib.request.Request('http://127.0.0.1:8006/healthz', headers={'X-SSA-Service-Token': __import__('os').environ.get('SSA_SERVICE_TOKEN','')}); sys.exit(0 if urllib.request.urlopen(req, timeout=2).status == 200 else 1)"]
      interval: 10s
      timeout: 5s
      retries: 12
      start_period: 40s
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```

`workforce` 服务 environment 增加：

```yaml
      SSA_KB_URL: http://kb:8006
```

`volumes` 增加 `kb_index: { name: ssa_kb_index }`。

`.env.example` / `.env.docker.example` 增加：

```bash
# workforce 访问 kb_service（缺失时知识库工具返回 kb_not_configured）
SSA_KB_URL=http://localhost:8006
# kb_service 本地配置
SSA_KB_CORPUS_DIR=docs/sop
SSA_KB_INDEX_DIR=kb_index
SSA_KB_MODEL_DIR=.
SSA_KB_REQUIRE_MODELS=0
```

`README.md` 增加「值班助手」小节：启动 kb、启动 workforce、访问 `/workforce/assistant`、模型目录说明、知识库语料格式。

- [ ] **Step 2: 验证 compose 配置**

Run: `docker compose config`
Expected: 退出码 0，输出包含 `kb` 服务与 `ssa_kb_index` 卷。

- [ ] **Step 3: 全量回归**

Run: `python -m pytest -q`
Expected: 全部通过。

Run: `ruff check .`
Expected: 0 errors。

Run: `cd frontend; npx vitest run`
Expected: 全部通过。

Run: `cd frontend; npm run build`
Expected: 构建成功。

- [ ] **Step 4: 模型冒烟（可选，需本地模型）**

Run: `$env:SSA_KB_MODEL_SMOKE="1"; python -m pytest kb_service/tests/test_model_smoke.py -v`
Expected: 1 passed。

- [ ] **Step 5: 手工验收**

1. 启动 compose 或本地 6 个进程；
2. 登录主管账号，访问 `/workforce/assistant`；
3. 选择团队，问「今天有什么要处理的？」→ 有工具轨迹与回答；
4. 问「客诉怎么升级？」→ 有出处；语料无相关文档时明确说没有；
5. 生成每日简报 → 事实与数据库一致；保存 → 笔记列表可见；
6. 生成交接班草稿 → 保存 → 审计有 `assistant.note_saved`；
7. 生成催确认文案 → 只预览，不发送；
8. 员工账号访问 `/workforce/assistant` → 重定向 `/me`。

- [ ] **Step 6: 提交**

```bash
git add Dockerfile.kb docker-compose.yml .env.example .env.docker.example README.md
git commit -m "chore: deploy the kb service and document the assistant"
```

---

## Execution Handoff

四份计划全部完成后，按 spec §18 验收。

**执行方式建议：** Subagent-driven。原因：UI 与部署任务依赖前三份计划的真实接口名与返回结构，逐任务复核能尽早发现前后端字段漂移。
