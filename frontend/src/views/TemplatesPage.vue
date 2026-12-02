<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import KeyValueEditor from "../components/KeyValueEditor.vue";
import { useDraftHandoffStore } from "../stores/draftHandoff";
import { useTemplatesStore } from "../stores/templates";
import { useToastStore } from "../stores/toast";
import { askConfirm } from "../services/dialog";
import type {
  ConstraintSetting,
  Employee,
  ScheduleProblemPayload,
  Shift,
  TemplateItem,
  ValidationReport,
} from "../types";
import {
  clonePayload,
  formFromPayload,
  mergeFormIntoRaw,
  nextCopyName,
  parsePayloadJson,
  splitList,
  validatePayload,
} from "../utils/templatePayload";

interface ParamDef {
  key: string;
  label: string;
  kind: "number" | "select" | "days";
  options?: string[];
  optionLabels?: Record<string, string>;
  default?: number | string;
  min?: number;
  max?: number;
}

interface ConstraintDef {
  type: string;
  label: string;
  params: ParamDef[];
}

const CONSTRAINT_DEFS: ConstraintDef[] = [
  { type: "coverage", label: "覆盖人数（按班次需求）", params: [] },
  {
    type: "rest_between_shifts",
    label: "班次间休息",
    params: [{ key: "min_hours", label: "最少间隔（小时）", kind: "number", default: 11, min: 0, max: 48 }],
  },
  {
    type: "max_weekly_hours",
    label: "周期工时上限",
    params: [{ key: "hours", label: "上限（小时）", kind: "number", default: 40, min: 0 }],
  },
  {
    type: "min_weekly_hours",
    label: "周期工时下限",
    params: [{ key: "hours", label: "下限（小时）", kind: "number", default: 0, min: 0 }],
  },
  {
    type: "cost_budget",
    label: "人力成本预算",
    params: [{ key: "max_cost", label: "上限（元）", kind: "number", default: 10000, min: 0 }],
  },
  { type: "max_one_shift_per_day", label: "一天最多一班", params: [] },
  {
    type: "max_consecutive_days",
    label: "最多连续上班天数",
    params: [{ key: "max_days", label: "最大天数", kind: "number", default: 6, min: 1, max: 31 }],
  },
  { type: "skill_match", label: "技能匹配", params: [] },
  {
    type: "fairness",
    label: "公平性",
    params: [
      {
        key: "metric",
        label: "指标",
        kind: "select",
        options: ["night_shift_variance", "weekend_shift_variance"],
        optionLabels: {
          night_shift_variance: "夜班班次方差",
          weekend_shift_variance: "周末班次方差",
        },
        default: "night_shift_variance",
      },
    ],
  },
  {
    type: "preference_satisfaction",
    label: "满足员工偏好",
    params: [
      { key: "penalty_per_violation", label: "每次违反罚分", kind: "number", default: 1, min: 0 },
    ],
  },
  {
    type: "required_day_off",
    label: "固定休息日",
    params: [{ key: "days", label: "星期（0=周一，逗号分隔）", kind: "days" }],
  },
  { type: "attribute_match", label: "自定义维度匹配", params: [] },
];

const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const TEMPLATE_LABELS: Record<string, string> = {
  call_center: "呼叫中心",
  hospital: "医院",
  chain_store: "连锁门店",
};

const store = useTemplatesStore();
const toast = useToastStore();
const handoff = useDraftHandoffStore();

const mode = ref<"list" | "edit">("list");
const editingId = ref<string | null>(null);
const draft = ref<ScheduleProblemPayload>(blankPayload("新模板"));
const name = ref("");
const tab = ref<"form" | "json">("form");
const jsonText = ref("");
const error = ref("");
const notice = ref("");
const saving = ref(false);
const validating = ref(false);
const validation = ref<ValidationReport | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);

const items = computed(() => store.items);
const names = computed(() => store.items.map((item) => item.name));

function blankPayload(templateName: string): ScheduleProblemPayload {
  const today = new Date();
  const iso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(
    today.getDate(),
  ).padStart(2, "0")}`;
  return {
    version: "1.0",
    template: templateName,
    horizon: { start: iso, days: 7 },
    shifts: [
      {
        id: "day",
        start: "08:00",
        end: "16:00",
        demand: 1,
        required_skills: [],
        requirements: {},
      },
    ],
    employees: [
      {
        id: "E01",
        skills: [],
        attributes: {},
        hourly_cost: 20,
        max_weekly_hours: 40,
        unavailable: [],
        preferences: { avoid_shifts: [] },
      },
    ],
    constraints: [{ type: "coverage", level: "hard", weight: 1, params: {} }],
  };
}

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function defFor(type: string): ConstraintDef {
  return CONSTRAINT_DEFS.find((item) => item.type === type) ?? CONSTRAINT_DEFS[0];
}

function defaultParams(type: string): Record<string, unknown> {
  const def = defFor(type);
  const params: Record<string, unknown> = {};
  for (const param of def.params) {
    if (param.default !== undefined) params[param.key] = param.default;
  }
  return params;
}

function resetEditorState(): void {
  tab.value = "form";
  jsonText.value = "";
  error.value = "";
  notice.value = "";
  validation.value = null;
}

function uniqueDraftName(base: string): string {
  if (!names.value.some((item) => item.toLowerCase() === base.toLowerCase())) return base;
  let index = 2;
  while (names.value.some((item) => item.toLowerCase() === `${base} ${index}`.toLowerCase())) {
    index += 1;
  }
  return `${base} ${index}`;
}

function openCreate(): void {
  editingId.value = null;
  draft.value = blankPayload("新模板");
  name.value = uniqueDraftName("新模板");
  resetEditorState();
  mode.value = "edit";
}

async function openCopy(item: TemplateItem): Promise<void> {
  try {
    const detail = await store.detail(item.id);
    draft.value = clonePayload(detail.payload);
    name.value = nextCopyName(templateLabel(item), names.value);
    editingId.value = null;
    resetEditorState();
    notice.value =
      item.source === "builtin"
        ? "已复制内置模板。内置排班日期为固定示例，请按实际周期修改开始日期。"
        : "已复制模板，可修改后另存为新模板。";
    mode.value = "edit";
  } catch (e) {
    toast.push("error", message(e));
  }
}

async function openEdit(item: TemplateItem): Promise<void> {
  try {
    const detail = await store.detail(item.id);
    draft.value = clonePayload(detail.payload);
    name.value = detail.name;
    editingId.value = detail.id;
    resetEditorState();
    mode.value = "edit";
  } catch (e) {
    toast.push("error", message(e));
  }
}

function backToList(): void {
  mode.value = "list";
  error.value = "";
  notice.value = "";
  validation.value = null;
}

function addShift(): void {
  const used = new Set(draft.value.shifts.map((shift) => shift.id));
  let index = draft.value.shifts.length + 1;
  while (used.has(`shift${index}`)) index += 1;
  draft.value.shifts.push({
    id: `shift${index}`,
    start: "08:00",
    end: "16:00",
    demand: 1,
    required_skills: [],
    requirements: {},
  });
}

function removeShift(index: number): void {
  draft.value.shifts.splice(index, 1);
}

function addEmployee(): void {
  const used = new Set(draft.value.employees.map((employee) => employee.id));
  let index = draft.value.employees.length + 1;
  while (used.has(`E${String(index).padStart(2, "0")}`)) index += 1;
  draft.value.employees.push({
    id: `E${String(index).padStart(2, "0")}`,
    skills: [],
    attributes: {},
    hourly_cost: 20,
    max_weekly_hours: 40,
    unavailable: [],
    preferences: { avoid_shifts: [] },
  });
}

function removeEmployee(index: number): void {
  draft.value.employees.splice(index, 1);
}

function addConstraint(): void {
  draft.value.constraints.push({
    type: "rest_between_shifts",
    level: "hard",
    weight: 1,
    params: defaultParams("rest_between_shifts"),
  });
}

function removeConstraint(index: number): void {
  draft.value.constraints.splice(index, 1);
}

function onConstraintType(constraint: ConstraintSetting, event: Event): void {
  const type = (event.target as HTMLSelectElement).value;
  constraint.type = type;
  constraint.params = defaultParams(type);
  if (type === "fairness" || type === "preference_satisfaction") {
    constraint.level = "soft";
    if (constraint.weight <= 1) constraint.weight = 5;
  }
}

function numberParam(constraint: ConstraintSetting, key: string): string {
  const value = constraint.params[key];
  return typeof value === "number" ? String(value) : "";
}

function setNumberParam(constraint: ConstraintSetting, key: string, event: Event): void {
  const raw = (event.target as HTMLInputElement).value;
  const next = { ...constraint.params };
  if (raw === "" || Number.isNaN(Number(raw))) {
    delete next[key];
  } else {
    next[key] = Number(raw);
  }
  constraint.params = next;
}

function textParam(constraint: ConstraintSetting, key: string): string {
  const value = constraint.params[key];
  return typeof value === "string" ? value : "";
}

function setTextParam(constraint: ConstraintSetting, key: string, event: Event): void {
  constraint.params = {
    ...constraint.params,
    [key]: (event.target as HTMLSelectElement).value,
  };
}

function daysParam(constraint: ConstraintSetting): string {
  const value = constraint.params.days;
  return Array.isArray(value) ? value.join(", ") : "";
}

function setDaysParam(constraint: ConstraintSetting, event: Event): void {
  const value = splitList((event.target as HTMLInputElement).value)
    .map(Number)
    .filter((item) => Number.isInteger(item) && item >= 0 && item <= 6);
  constraint.params = { ...constraint.params, days: value };
}

function listValue(values: string[] | undefined): string {
  return (values ?? []).join(", ");
}

function setList(target: Shift | Employee, key: "required_skills" | "skills" | "unavailable", event: Event): void {
  (target as unknown as Record<string, unknown>)[key] = splitList(
    (event.target as HTMLInputElement).value,
  );
}

function prefList(employee: Employee, key: string): string {
  const value = employee.preferences?.[key];
  return Array.isArray(value) ? value.join(", ") : "";
}

function setPrefList(employee: Employee, key: string, event: Event, numeric = false): void {
  const raw = splitList((event.target as HTMLInputElement).value);
  const value = numeric
    ? raw.map(Number).filter((item) => Number.isInteger(item) && item >= 0 && item <= 6)
    : raw;
  employee.preferences = { ...(employee.preferences ?? {}), [key]: value };
}

function weekdayDemand(shift: Shift, day: number): string {
  const value = shift.demand_by_weekday?.[day];
  return typeof value === "number" ? String(value) : "";
}

function setWeekdayDemand(shift: Shift, day: number, event: Event): void {
  const raw = (event.target as HTMLInputElement).value;
  const next = { ...(shift.demand_by_weekday ?? {}) };
  if (raw === "" || Number.isNaN(Number(raw))) {
    delete next[day];
  } else {
    next[day] = Number(raw);
  }
  shift.demand_by_weekday = Object.keys(next).length ? next : null;
}

function switchToJson(): void {
  const payload = mergeFormIntoRaw(draft.value, formFromPayload(draft.value), name.value.trim());
  jsonText.value = JSON.stringify(payload, null, 2);
  error.value = "";
  tab.value = "json";
}

function openFormTab(): void {
  if (tab.value === "json") switchToForm();
}

function switchToForm(): void {
  try {
    draft.value = parsePayloadJson(jsonText.value);
    const issue = validatePayload(draft.value);
    if (issue) throw new Error(issue);
    error.value = "";
    tab.value = "form";
  } catch (e) {
    error.value = message(e);
  }
}

function formatJson(): void {
  try {
    jsonText.value = JSON.stringify(parsePayloadJson(jsonText.value), null, 2);
  } catch (e) {
    error.value = message(e);
  }
}

function currentPayload(): ScheduleProblemPayload | null {
  if (tab.value === "json") {
    try {
      draft.value = parsePayloadJson(jsonText.value);
    } catch (e) {
      error.value = message(e);
      return null;
    }
  }
  const issue = validatePayload(draft.value);
  if (issue) {
    error.value = issue;
    return null;
  }
  return mergeFormIntoRaw(draft.value, formFromPayload(draft.value), name.value.trim());
}

async function onValidate(): Promise<void> {
  const payload = currentPayload();
  if (!payload) return;
  validating.value = true;
  validation.value = null;
  try {
    validation.value = await store.validate(payload);
    toast.push(
      validation.value.ok ? "success" : "error",
      validation.value.ok ? "模板校验通过" : `校验发现问题：${validation.value.issues.length} 项`,
    );
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    validating.value = false;
  }
}

async function onSave(): Promise<void> {
  const trimmed = name.value.trim();
  if (!trimmed) {
    error.value = "模板名称不能为空";
    return;
  }
  const payload = currentPayload();
  if (!payload) return;
  saving.value = true;
  try {
    if (editingId.value) {
      await store.update(editingId.value, { name: trimmed, payload });
      toast.push("success", "模板已更新");
    } else {
      await store.create(trimmed, payload);
      toast.push("success", "模板已创建");
    }
    backToList();
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  } finally {
    saving.value = false;
  }
}

async function onDelete(item: TemplateItem): Promise<void> {
  if (!(await askConfirm(`确认删除模板「${templateLabel(item)}」？此操作不可恢复。`, { danger: true, title: "删除模板" }))) return;
  try {
    await store.remove(item.id);
    toast.push("success", "模板已删除");
  } catch (e) {
    toast.push("error", message(e));
  }
}

async function onExport(item: TemplateItem): Promise<void> {
  try {
    const detail = await store.detail(item.id);
    const blob = new Blob([JSON.stringify(detail.payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${templateLabel(item)}.json`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (e) {
    toast.push("error", message(e));
  }
}

function triggerImport(): void {
  fileInput.value?.click();
}

async function onImport(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  try {
    const payload = parsePayloadJson(await file.text());
    draft.value = payload;
    const baseName =
      payload.template && payload.template !== "custom"
        ? payload.template
        : file.name.replace(/\.json$/i, "");
    name.value = uniqueDraftName(baseName);
    editingId.value = null;
    resetEditorState();
    notice.value = "已载入导入文件，请确认名称与内容后保存。";
    mode.value = "edit";
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    input.value = "";
  }
}

function templateLabel(item: TemplateItem): string {
  return item.source === "builtin" ? TEMPLATE_LABELS[item.name] ?? item.name : item.name;
}

function statText(item: TemplateItem): string {
  if (!item.stats) return "—";
  const special = item.stats.special ? ` · 特殊 ${item.stats.special}` : "";
  return `${item.stats.shifts} 班 / ${item.stats.employees} 人 / ${item.stats.constraints} 约束${special}`;
}

onMounted(() => {
  const pending = handoff.take();
  if (pending) {
    draft.value = clonePayload(pending.payload);
    name.value = pending.name;
    editingId.value = null;
    resetEditorState();
    notice.value = "已载入 AI 草稿，请确认名称与内容后保存。";
    mode.value = "edit";
  }
  void store.load().catch((e: unknown) => toast.push("error", message(e)));
});
</script>

<template>
  <section class="templates">
    <template v-if="mode === 'list'">
      <header class="head">
        <div>
          <h2>排班模板</h2>
          <p class="hint">
            内置模板只读；可复制后修改，或新建自定义模板。自定义模板在「工作台」的模板下拉中直接选用。
          </p>
        </div>
        <div class="head-actions">
          <input
            ref="fileInput"
            type="file"
            accept="application/json,.json"
            class="hidden-file"
            @change="onImport"
          />
          <button type="button" class="btn" @click="triggerImport">导入 JSON</button>
          <button type="button" class="btn btn-primary" @click="openCreate">新建模板</button>
        </div>
      </header>

      <div class="table-wrap card">
        <table class="template-table">
          <thead>
            <tr>
              <th>名称</th>
              <th>来源</th>
              <th>规模</th>
              <th>创建者</th>
              <th>更新时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in items" :key="item.id">
              <td>
                <strong>{{ templateLabel(item) }}</strong>
                <span v-if="item.invalid" class="badge danger">内容损坏</span>
              </td>
              <td>
                <span class="badge" :class="item.source === 'builtin' ? 'muted' : 'primary'">
                  {{ item.source === "builtin" ? "内置" : "自定义" }}
                </span>
              </td>
              <td>{{ statText(item) }}</td>
              <td>{{ item.created_by || "—" }}</td>
              <td>{{ item.updated_at ? new Date(item.updated_at).toLocaleString() : "—" }}</td>
              <td class="row-actions">
                <button
                  v-if="!item.read_only"
                  type="button"
                  class="btn btn-sm"
                  @click="openEdit(item)"
                >
                  编辑
                </button>
                <button type="button" class="btn btn-sm" @click="openCopy(item)">复制</button>
                <button type="button" class="btn btn-sm" @click="onExport(item)">导出</button>
                <button
                  v-if="!item.read_only"
                  type="button"
                  class="btn btn-sm danger-text"
                  @click="onDelete(item)"
                >
                  删除
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <template v-else>
      <header class="head">
        <div>
          <h2>{{ editingId ? "编辑模板" : "新建模板" }}</h2>
          <p class="hint">表单覆盖常用字段；更复杂的字段（需求区间、历史排班等）可在「JSON」页签编辑。</p>
        </div>
        <div class="head-actions">
          <button type="button" class="btn" @click="backToList">返回列表</button>
          <button type="button" class="btn" :disabled="saving" @click="onSave">
            {{ saving ? "保存中…" : "保存模板" }}
          </button>
          <button type="button" class="btn" :disabled="validating" @click="onValidate">
            {{ validating ? "校验中…" : "校验" }}
          </button>
        </div>
      </header>

      <p v-if="notice" class="hint notice">{{ notice }}</p>
      <p v-if="error" class="form-error">{{ error }}</p>
      <div v-if="validation" class="validation card" :class="{ ok: validation.ok }">
        <strong>{{ validation.ok ? "校验通过" : "校验发现问题" }}</strong>
        <ul v-if="validation.issues.length">
          <li v-for="(issue, index) in validation.issues" :key="index">
            [{{ issue.severity }}] {{ issue.message }}
          </li>
        </ul>
        <p v-if="validation.stats" class="hint">
          班次 {{ validation.stats.shifts ?? "—" }} · 员工 {{ validation.stats.employees ?? "—" }} ·
          总需求工时 {{ validation.stats.total_demand_hours ?? "—" }} · 总容量工时
          {{ validation.stats.total_capacity_hours ?? "—" }}
        </p>
      </div>

      <div class="tabs">
        <button type="button" :class="{ active: tab === 'form' }" @click="openFormTab">表单</button>
        <button type="button" :class="{ active: tab === 'json' }" @click="switchToJson">JSON</button>
        <button v-if="tab === 'json'" type="button" class="btn btn-sm" @click="switchToForm">
          应用 JSON 到表单
        </button>
      </div>

      <div v-if="tab === 'form'" class="form-stack">
        <section class="card">
          <h3>基本信息</h3>
          <div class="grid-3">
            <label class="field">
              模板名称
              <input v-model="name" class="input" maxlength="120" placeholder="例如 A" />
            </label>
            <label class="field">
              开始日期
              <input v-model="draft.horizon.start" class="input" type="date" />
            </label>
            <label class="field">
              排班天数（1–56）
              <input v-model.number="draft.horizon.days" class="input" type="number" min="1" max="56" />
            </label>
          </div>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>班次</h3>
            <button type="button" class="btn btn-sm" @click="addShift">添加班次</button>
          </div>
          <div class="table-wrap">
            <table class="edit-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>开始</th>
                  <th>结束</th>
                  <th>需求人数</th>
                  <th>技能要求</th>
                  <th v-for="day in WEEKDAYS" :key="day">{{ day }}</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(shift, index) in draft.shifts" :key="index">
                  <td><input v-model="shift.id" class="input input-sm" /></td>
                  <td><input v-model="shift.start" class="input input-sm" placeholder="08:00" /></td>
                  <td><input v-model="shift.end" class="input input-sm" placeholder="16:00" /></td>
                  <td>
                    <input v-model.number="shift.demand" class="input input-sm" type="number" min="0" />
                  </td>
                  <td>
                    <input
                      :value="listValue(shift.required_skills)"
                      class="input input-sm"
                      placeholder="逗号分隔"
                      @input="setList(shift, 'required_skills', $event)"
                    />
                  </td>
                  <td v-for="(dayLabel, day) in WEEKDAYS" :key="dayLabel">
                    <input
                      :value="weekdayDemand(shift, day)"
                      class="input input-xs"
                      type="number"
                      min="0"
                      placeholder="—"
                      @input="setWeekdayDemand(shift, day, $event)"
                    />
                  </td>
                  <td>
                    <button type="button" class="btn btn-sm danger-text" @click="removeShift(index)">
                      删除
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="hint">星期列留空表示使用「需求人数」；填写后覆盖该星期的需求。</p>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>员工</h3>
            <button type="button" class="btn btn-sm" @click="addEmployee">添加员工</button>
          </div>
          <div class="table-wrap">
            <table class="edit-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>技能</th>
                  <th>时薪</th>
                  <th>工时上限</th>
                  <th>工时下限</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(employee, index) in draft.employees" :key="index">
                  <td><input v-model="employee.id" class="input input-sm" /></td>
                  <td>
                    <input
                      :value="listValue(employee.skills)"
                      class="input input-sm"
                      placeholder="逗号分隔"
                      @input="setList(employee, 'skills', $event)"
                    />
                  </td>
                  <td>
                    <input v-model.number="employee.hourly_cost" class="input input-sm" type="number" min="0" />
                  </td>
                  <td>
                    <input
                      v-model.number="employee.max_weekly_hours"
                      class="input input-sm"
                      type="number"
                      min="0"
                    />
                  </td>
                  <td>
                    <input
                      v-model.number="employee.min_weekly_hours"
                      class="input input-sm"
                      type="number"
                      min="0"
                    />
                  </td>
                  <td>
                    <button type="button" class="btn btn-sm danger-text" @click="removeEmployee(index)">
                      删除
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>特殊数据</h3>
          </div>
          <p class="hint">
            员工请假与偏好：不可用日期是硬约束；避开班次、偏好休息日、希望/避开日期由「满足员工偏好」软约束处理。
            指定日期避开某班次（avoid_date_shifts）请在 JSON 页签配置。
          </p>
          <div class="table-wrap">
            <table class="edit-table">
              <thead>
                <tr>
                  <th>员工</th>
                  <th>不可用日期（请假）</th>
                  <th>避开班次</th>
                  <th>偏好休息日</th>
                  <th>避开日期</th>
                  <th>希望班次</th>
                  <th>希望日期</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="employee in draft.employees" :key="employee.id">
                  <td>{{ employee.id }}</td>
                  <td>
                    <input
                      :value="listValue(employee.unavailable)"
                      class="input input-sm"
                      placeholder="YYYY-MM-DD"
                      @input="setList(employee, 'unavailable', $event)"
                    />
                  </td>
                  <td>
                    <input
                      :value="prefList(employee, 'avoid_shifts')"
                      class="input input-sm"
                      placeholder="逗号分隔"
                      @input="setPrefList(employee, 'avoid_shifts', $event)"
                    />
                  </td>
                  <td>
                    <input
                      :value="prefList(employee, 'preferred_days_off')"
                      class="input input-sm"
                      placeholder="0=周一，逗号分隔"
                      @input="setPrefList(employee, 'preferred_days_off', $event, true)"
                    />
                  </td>
                  <td>
                    <input
                      :value="prefList(employee, 'avoid_dates')"
                      class="input input-sm"
                      placeholder="YYYY-MM-DD"
                      @input="setPrefList(employee, 'avoid_dates', $event)"
                    />
                  </td>
                  <td>
                    <input
                      :value="prefList(employee, 'wanted_shifts')"
                      class="input input-sm"
                      placeholder="逗号分隔"
                      @input="setPrefList(employee, 'wanted_shifts', $event)"
                    />
                  </td>
                  <td>
                    <input
                      :value="prefList(employee, 'wanted_dates')"
                      class="input input-sm"
                      placeholder="YYYY-MM-DD"
                      @input="setPrefList(employee, 'wanted_dates', $event)"
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>班次维度要求</h3>
          </div>
          <p class="hint">
            键值需与员工属性完全一致才能排该班次；需同时添加「自定义维度匹配」约束（硬约束=必须匹配，软约束=尽量匹配）。
          </p>
          <div class="dimension-list">
            <div v-for="shift in draft.shifts" :key="shift.id" class="dimension-row">
              <span class="dimension-name">班次 {{ shift.id }}</span>
              <KeyValueEditor
                v-model="shift.requirements"
                key-placeholder="例如 门店"
                value-placeholder="例如 A"
              />
            </div>
          </div>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>员工维度属性</h3>
          </div>
          <p class="hint">例如 门店=A、岗位等级=L2；维度名可自由定义，与班次维度要求配合使用。</p>
          <div class="dimension-list">
            <div v-for="employee in draft.employees" :key="employee.id" class="dimension-row">
              <span class="dimension-name">{{ employee.id }}</span>
              <KeyValueEditor
                v-model="employee.attributes"
                key-placeholder="例如 门店"
                value-placeholder="例如 A"
              />
            </div>
          </div>
        </section>

        <section class="card">
          <div class="section-head">
            <h3>约束</h3>
            <button type="button" class="btn btn-sm" @click="addConstraint">添加约束</button>
          </div>
          <div class="constraint-list">
            <div v-for="(constraint, index) in draft.constraints" :key="index" class="constraint-row">
              <select
                class="input"
                :value="constraint.type"
                @change="onConstraintType(constraint, $event)"
              >
                <option v-for="def in CONSTRAINT_DEFS" :key="def.type" :value="def.type">
                  {{ def.label }}
                </option>
              </select>
              <select v-model="constraint.level" class="input level">
                <option value="hard">硬约束</option>
                <option value="soft">软约束</option>
              </select>
              <label v-if="constraint.level === 'soft'" class="inline-field">
                权重
                <input v-model.number="constraint.weight" class="input input-sm" type="number" min="0" />
              </label>
              <label
                v-for="param in defFor(constraint.type).params"
                :key="param.key"
                class="inline-field"
              >
                {{ param.label }}
                <select
                  v-if="param.kind === 'select'"
                  class="input input-sm"
                  :value="textParam(constraint, param.key)"
                  @change="setTextParam(constraint, param.key, $event)"
                >
                  <option v-for="option in param.options" :key="option" :value="option">
                    {{ param.optionLabels?.[option] ?? option }}
                  </option>
                </select>
                <input
                  v-else-if="param.kind === 'number'"
                  class="input input-sm"
                  type="number"
                  :min="param.min"
                  :max="param.max"
                  :value="numberParam(constraint, param.key)"
                  @input="setNumberParam(constraint, param.key, $event)"
                />
                <input
                  v-else
                  class="input input-sm"
                  :value="daysParam(constraint)"
                  placeholder="例如 5, 6"
                  @input="setDaysParam(constraint, $event)"
                />
              </label>
              <button type="button" class="btn btn-sm danger-text" @click="removeConstraint(index)">
                删除
              </button>
            </div>
          </div>
          <p class="hint">
            「覆盖人数」的按班次最低人数（min_by_shift）等高级参数请在 JSON 页签配置。
            「自定义维度匹配」硬约束下属性不一致不能排班；软约束按违反次数扣分。
          </p>
        </section>
      </div>

      <div v-else class="form-stack">
        <section class="card">
          <div class="section-head">
            <h3>原始 JSON</h3>
            <button type="button" class="btn btn-sm" @click="formatJson">格式化</button>
          </div>
          <textarea v-model="jsonText" class="input json-area" spellcheck="false" />
          <p class="hint">
            修改后点「应用 JSON 到表单」或直接保存；保存前会做时间网格、id 唯一等基础校验。
          </p>
        </section>
      </div>
    </template>
  </section>
</template>

<style scoped>
.templates { display: flex; flex-direction: column; gap: 14px; }
.head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; }
.head h2 { margin: 0 0 4px; font-size: 18px; }
.head-actions { display: flex; gap: 8px; }
.hidden-file { display: none; }
.table-wrap { overflow-x: auto; }
.template-table, .edit-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.template-table th, .template-table td,
.edit-table th, .edit-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  white-space: nowrap;
}
.template-table th, .edit-table th { color: var(--muted); font-weight: 600; background: var(--surface-alt); }
.row-actions { display: flex; gap: 6px; }
.badge { margin-left: 6px; padding: 1px 8px; border-radius: 999px; font-size: 11px; background: var(--surface-alt); color: var(--muted); }
.badge.primary { background: var(--primary-weak); color: var(--primary); }
.badge.danger { background: var(--surface-alt); color: var(--danger); border: 1px solid var(--danger); }
.btn-sm { padding: 4px 10px; font-size: 12px; border-radius: 6px; }
.danger-text { color: var(--danger); border-color: var(--danger); }
.tabs { display: flex; gap: 8px; align-items: center; }
.tabs button { padding: 6px 16px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text); cursor: pointer; }
.tabs button.active { border-color: var(--primary); color: var(--primary); }
.form-stack { display: flex; flex-direction: column; gap: 14px; }
.form-stack h3 { margin: 0 0 10px; font-size: 15px; }
.section-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.input-sm { width: 100%; min-width: 90px; padding: 5px 8px; font-size: 12px; }
.input-xs { width: 64px; padding: 5px 6px; font-size: 12px; }
.constraint-list { display: flex; flex-direction: column; gap: 10px; }
.dimension-list { display: flex; flex-direction: column; gap: 8px; }
.dimension-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.dimension-name { min-width: 110px; font-size: 12px; color: var(--muted); }
.constraint-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px; border: 1px solid var(--border); border-radius: 8px; }
.constraint-row > select.input { max-width: 220px; }
.constraint-row .level { max-width: 110px; }
.inline-field { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
.notice { margin: 0; color: var(--primary); }
.validation { font-size: 13px; }
.validation.ok { border-left: 3px solid var(--success); }
.validation ul { margin: 8px 0; padding-left: 18px; color: var(--danger); }
.validation p { margin: 0; }
.json-area { min-height: 420px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; line-height: 1.5; }
</style>
