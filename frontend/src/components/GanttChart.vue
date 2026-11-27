<script setup lang="ts">
import { computed } from "vue";
import type { Assignment, Shift } from "../types";
import { layoutGantt, layoutGanttWeek, type GanttBar, type GanttWeekBar } from "../utils/gantt";

const props = defineProps<{
  employees: string[];
  dates: string[];
  assignments: Assignment[];
  shifts: Shift[];
  zoom: 20 | 40 | 80;
  granularity: "day" | "week";
}>();

type ChartBar = GanttBar | GanttWeekBar;

const HOUR_TICKS = [0, 6, 12, 18, 24];
const LANE_HEIGHT = 18;
const BAR_TEXT_MIN_WIDTH = 40;

const pxPerHour = computed(() =>
  props.granularity === "week" ? Math.max(2, Math.round(props.zoom / 8)) : props.zoom,
);
const columnWidth = computed(() => 24 * pxPerHour.value);
const svgWidth = computed(() =>
  props.granularity === "week" ? columnWidth.value * Math.max(props.dates.length, 1) : columnWidth.value,
);

const bars = computed<ChartBar[]>(() =>
  props.granularity === "week"
    ? layoutGanttWeek(props.assignments, props.shifts, props.dates, pxPerHour.value)
    : layoutGantt(props.assignments, props.shifts, pxPerHour.value, props.dates),
);

// 按 employeeId:date 预分组，模板里不再对每个 bar 扫全表。
const barsByCell = computed(() => {
  const map = new Map<string, ChartBar[]>();
  for (const bar of bars.value) {
    const key = `${bar.employeeId}:${bar.date}`;
    const list = map.get(key);
    if (list) list.push(bar);
    else map.set(key, [bar]);
  }
  return map;
});

const barsByEmployee = computed(() => {
  const map = new Map<string, ChartBar[]>();
  for (const bar of bars.value) {
    const list = map.get(bar.employeeId);
    if (list) list.push(bar);
    else map.set(bar.employeeId, [bar]);
  }
  return map;
});

function barsFor(employeeId: string, date: string): ChartBar[] {
  return barsByCell.value.get(`${employeeId}:${date}`) ?? [];
}

function employeeBars(employeeId: string): ChartBar[] {
  return barsByEmployee.value.get(employeeId) ?? [];
}

function laneCount(employeeId: string, date: string): number {
  const lanes = barsFor(employeeId, date).map((bar) => bar.lane);
  return lanes.length ? Math.max(...lanes) + 1 : 1;
}

function weekLaneCount(employeeId: string): number {
  const lanes = employeeBars(employeeId).map((bar) => bar.lane);
  return lanes.length ? Math.max(...lanes) + 1 : 1;
}

function isConflict(employeeId: string, date: string): boolean {
  return barsFor(employeeId, date).length > 1;
}

function hasOvernight(employeeId: string, date: string): boolean {
  // 只有真正越过 24:00 的班次才需要尾行；16:00-00:00 恰好收尾，不占空行。
  return barsFor(employeeId, date).some((bar) => bar.x + bar.width > svgWidth.value);
}

function dayOverhang(bar: ChartBar): number {
  return Math.max(0, bar.x + bar.width - svgWidth.value);
}

function weekOverhang(bar: ChartBar): number {
  return Math.max(0, bar.x + bar.width - columnWidth.value);
}

function dayRowHeight(employeeId: string, date: string): number {
  return laneCount(employeeId, date) * LANE_HEIGHT + 8 + (hasOvernight(employeeId, date) ? LANE_HEIGHT : 0);
}

function weekRowHeight(employeeId: string): number {
  return weekLaneCount(employeeId) * LANE_HEIGHT + 8;
}

function barX(bar: ChartBar): number {
  return "column" in bar ? bar.column * columnWidth.value + bar.x : bar.x;
}

function weekTailX(bar: ChartBar): number {
  return ("column" in bar ? bar.column + 1 : 0) * columnWidth.value;
}

function weekTailWidth(bar: ChartBar): number {
  if (!("column" in bar) || bar.column + 1 >= props.dates.length) return 0;
  return Math.min(weekOverhang(bar), columnWidth.value);
}

function barFill(bar: ChartBar): string {
  return isConflict(bar.employeeId, bar.date) ? "#ef4444" : "#3b82f6";
}
</script>

<template>
  <div class="gantt-chart">
    <div class="gantt-scroll">
      <div class="gantt-head">
        <span class="row-label" />
        <svg :width="svgWidth" height="18">
          <template v-if="granularity === 'day'">
            <text
              v-for="tick in HOUR_TICKS"
              :key="tick"
              :x="tick === 24 ? tick * pxPerHour - 2 : tick * pxPerHour + 2"
              y="13"
              font-size="10"
              fill="#64748b"
              :text-anchor="tick === 24 ? 'end' : 'start'"
            >
              {{ tick }}:00
            </text>
          </template>
          <template v-else>
            <text
              v-for="(date, index) in dates"
              :key="date"
              :x="index * columnWidth + 4"
              y="13"
              font-size="10"
              fill="#475569"
            >
              {{ date }}
            </text>
          </template>
        </svg>
      </div>

      <div v-for="employeeId in employees" :key="employeeId" class="employee-block">
        <h4>{{ employeeId }}</h4>

        <template v-if="granularity === 'day'">
          <div v-for="date in dates" :key="date" class="gantt-row">
            <span class="row-label">{{ date }}</span>
            <svg :width="svgWidth" :height="dayRowHeight(employeeId, date)">
              <line
                v-for="tick in HOUR_TICKS"
                :key="tick"
                :x1="tick * pxPerHour"
                :x2="tick * pxPerHour"
                y1="0"
                :y2="dayRowHeight(employeeId, date)"
                stroke="#e5e7eb"
              />
              <template v-for="(bar, index) in barsFor(employeeId, date)" :key="index">
                <rect
                  :x="bar.x"
                  :y="bar.lane * LANE_HEIGHT + 4"
                  :width="Math.min(bar.width, svgWidth - bar.x)"
                  height="16"
                  rx="3"
                  :fill="barFill(bar)"
                />
                <rect
                  v-if="dayOverhang(bar) > 0"
                  x="0"
                  :y="laneCount(employeeId, date) * LANE_HEIGHT + 4"
                  :width="dayOverhang(bar)"
                  height="16"
                  rx="3"
                  fill="#bfdbfe"
                />
                <text
                  v-if="bar.width >= BAR_TEXT_MIN_WIDTH"
                  :x="bar.x + 4"
                  :y="bar.lane * LANE_HEIGHT + 16"
                  font-size="10"
                  fill="#ffffff"
                >
                  {{ bar.shiftId }}
                </text>
              </template>
            </svg>
          </div>
        </template>

        <template v-else>
          <div class="gantt-row">
            <span class="row-label" />
            <svg :width="svgWidth" :height="weekRowHeight(employeeId)">
              <line
                v-for="(_date, index) in dates"
                :key="`grid-${index}`"
                :x1="index * columnWidth"
                :x2="index * columnWidth"
                y1="0"
                :y2="weekRowHeight(employeeId)"
                stroke="#e5e7eb"
              />
              <template v-for="(bar, index) in employeeBars(employeeId)" :key="index">
                <rect
                  :x="barX(bar)"
                  :y="bar.lane * LANE_HEIGHT + 4"
                  :width="Math.min(bar.width, columnWidth - bar.x)"
                  height="16"
                  rx="3"
                  :fill="barFill(bar)"
                />
                <rect
                  v-if="weekTailWidth(bar) > 0"
                  :x="weekTailX(bar)"
                  :y="bar.lane * LANE_HEIGHT + 4"
                  :width="weekTailWidth(bar)"
                  height="16"
                  rx="3"
                  fill="#bfdbfe"
                />
                <text
                  v-if="bar.width >= BAR_TEXT_MIN_WIDTH"
                  :x="barX(bar) + 4"
                  :y="bar.lane * LANE_HEIGHT + 16"
                  font-size="10"
                  fill="#ffffff"
                >
                  {{ bar.shiftId }}
                </text>
              </template>
            </svg>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.gantt-chart { display: flex; flex-direction: column; gap: 12px; }
.gantt-scroll { overflow-x: auto; }
.gantt-head { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 4px; }
.employee-block h4 { margin: 0 0 4px; font-size: 13px; }
.gantt-row { display: flex; align-items: flex-start; gap: 8px; }
.row-label {
  width: 92px;
  flex: none;
  box-sizing: border-box;
  padding-right: 4px;
  text-align: right;
  font-size: 12px;
  color: var(--muted);
  line-height: 24px;
}
svg { display: block; background: var(--surface); border: 1px solid var(--border); border-radius: 4px; }
</style>
