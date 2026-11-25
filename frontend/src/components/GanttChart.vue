<script setup lang="ts">
import { computed } from "vue";
import type { Assignment, Shift } from "../types";
import { layoutGantt } from "../utils/gantt";

const props = defineProps<{
  employees: string[];
  dates: string[];
  assignments: Assignment[];
  shifts: Shift[];
  zoom: 20 | 40 | 80;
}>();

const svgWidth = computed(() => 24 * props.zoom);
const bars = computed(() => layoutGantt(props.assignments, props.shifts, props.zoom));
const hours = Array.from({ length: 25 }, (_, i) => i);

function barsFor(employeeId: string, date: string) {
  return bars.value.filter((bar) => bar.employeeId === employeeId && bar.date === date);
}

function hasConflict(employeeId: string, date: string): boolean {
  return barsFor(employeeId, date).length > 1;
}

function laneCount(employeeId: string, date: string): number {
  const lanes = barsFor(employeeId, date).map((bar) => bar.lane);
  return lanes.length ? Math.max(...lanes) + 1 : 1;
}

function hasOvernight(employeeId: string, date: string): boolean {
  return barsFor(employeeId, date).some((bar) => bar.overnight);
}

function rowHeight(employeeId: string, date: string): number {
  return laneCount(employeeId, date) * 18 + 8 + (hasOvernight(employeeId, date) ? 18 : 0);
}
</script>

<template>
  <div class="gantt-chart">
    <div v-for="employeeId in employees" :key="employeeId" class="employee-block">
      <h4>{{ employeeId }}</h4>
      <div v-for="date in dates" :key="date" class="gantt-row">
        <span class="row-label">{{ date }}</span>
        <svg :width="svgWidth" :height="rowHeight(employeeId, date)">
          <line
            v-for="hour in hours"
            :key="hour"
            :x1="hour * zoom"
            :x2="hour * zoom"
            y1="0"
            :y2="rowHeight(employeeId, date)"
            stroke="#e5e7eb"
          />
          <template v-for="(bar, index) in barsFor(employeeId, date)" :key="index">
            <rect
              :x="bar.x"
              :y="bar.lane * 18 + 4"
              :width="Math.min(bar.width, svgWidth - bar.x)"
              height="16"
              rx="3"
              :fill="hasConflict(employeeId, date) ? '#ef4444' : '#3b82f6'"
            />
            <rect
              v-if="bar.overnight"
              x="0"
              :y="laneCount(employeeId, date) * 18 + 4"
              :width="Math.max(0, bar.x + bar.width - svgWidth)"
              height="16"
              rx="3"
              fill="#bfdbfe"
            />
            <text :x="bar.x + 4" :y="bar.lane * 18 + 16" font-size="10" fill="#ffffff">
              {{ bar.shiftId }}
            </text>
          </template>
        </svg>
      </div>
    </div>
  </div>
</template>

<style scoped>
.gantt-chart { display: flex; flex-direction: column; gap: 12px; }
.employee-block h4 { margin: 0 0 4px; font-size: 13px; }
.gantt-row { display: flex; align-items: flex-start; gap: 8px; }
.row-label { width: 92px; flex: none; font-size: 12px; color: #475569; line-height: 24px; }
svg { background: #fff; border: 1px solid #e5e7eb; border-radius: 4px; }
</style>
