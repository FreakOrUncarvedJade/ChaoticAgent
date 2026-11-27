<script setup lang="ts">
import type { AssistantResponse, ScheduleProblemPayload } from "../types";

defineProps<{
  draft: ScheduleProblemPayload | null;
  gaps: AssistantResponse["gaps"];
  validation: AssistantResponse["validation"];
  assumptions: string[];
}>();
</script>

<template>
  <div v-if="draft" class="preview">
    <div class="row">
      <span>周期</span>
      <strong>{{ draft.horizon.start }} · {{ draft.horizon.days }} 天</strong>
    </div>
    <div class="row">
      <span>班次 / 人员</span>
      <strong>{{ draft.shifts.length }} 班 / {{ draft.employees.length }} 人</strong>
    </div>
    <div class="row">
      <span>约束</span>
      <strong>{{ draft.constraints.length }} 条</strong>
    </div>
    <ul v-if="gaps.length" class="gaps">
      <li v-for="gap in gaps" :key="gap.field" :class="{ blocking: gap.blocking }">
        {{ gap.label }}{{ gap.blocking ? "（必须补充）" : "（建议调整）" }}
      </li>
    </ul>
    <ul v-if="assumptions.length" class="assumptions">
      <li v-for="item in assumptions" :key="item">{{ item }}</li>
    </ul>
    <p v-if="validation && !validation.ok" class="error">
      模板校验未通过，请继续补充或转手动编辑。
    </p>
  </div>
  <p v-else class="empty">描述业务后，这里会出现模板预览。</p>
</template>

<style scoped>
.preview { display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.row { display: flex; justify-content: space-between; gap: 12px; }
.gaps, .assumptions { margin: 0; padding-left: 18px; color: #b45309; }
.gaps .blocking { color: #b91c1c; }
.error { color: #b91c1c; }
.empty { color: var(--muted); font-size: 13px; }
</style>
