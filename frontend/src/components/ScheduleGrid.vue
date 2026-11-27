<script setup lang="ts">
import { computed, ref } from "vue";
import type { Assignment } from "../types";
import { buildScheduleMatrix } from "../utils/schedule";

const props = defineProps<{
  employees: string[];
  dates: string[];
  assignments: Assignment[];
  locked: Assignment[];
}>();

const emit = defineEmits<{
  (e: "toggle-lock", value: Assignment): void;
  (e: "move", value: { from: Assignment; to: Assignment }): void;
}>();

const matrix = computed(() => buildScheduleMatrix(props.employees, props.dates, props.assignments));

const dragging = ref<Assignment | null>(null);

function cellShift(employeeId: string, date: string): string | null {
  const cell = matrix.value.rows.find((r) => r.employeeId === employeeId)?.cells[date];
  return cell ? cell.split("+")[0] : null;
}

function isLocked(employeeId: string, date: string): boolean {
  return props.locked.some((a) => a.employee_id === employeeId && a.date === date);
}

function isDropTarget(employeeId: string, date: string): boolean {
  const source = dragging.value;
  if (!source) return false;
  return !(source.employee_id === employeeId && source.date === date);
}

function onCellClick(employeeId: string, date: string) {
  const shiftId = cellShift(employeeId, date);
  if (shiftId) {
    emit("toggle-lock", { employee_id: employeeId, date, shift_id: shiftId });
    return;
  }
  // 拖拽后源格会被清空但仍带锁定标记，点击应能解除，避免残留锁被提交。
  const locked = props.locked.find((a) => a.employee_id === employeeId && a.date === date);
  if (locked) emit("toggle-lock", locked);
}

function onDragStart(event: DragEvent, employeeId: string, date: string) {
  const shiftId = cellShift(employeeId, date);
  if (!shiftId) {
    event.preventDefault();
    return;
  }
  const from: Assignment = { employee_id: employeeId, date, shift_id: shiftId };
  dragging.value = from;
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", JSON.stringify(from));
  }
}

function onDragOver(event: DragEvent, employeeId: string, date: string) {
  // 非法目标（同一格或非本表）不阻止默认行为，浏览器自动回退。
  if (!isDropTarget(employeeId, date)) return;
  event.preventDefault();
  if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
}

function onDrop(event: DragEvent, employeeId: string, date: string) {
  const source = dragging.value;
  if (!source || !isDropTarget(employeeId, date)) {
    dragging.value = null;
    return;
  }
  event.preventDefault();
  dragging.value = null;
  const shiftId = cellShift(employeeId, date) ?? source.shift_id;
  emit("move", { from: source, to: { employee_id: employeeId, date, shift_id: shiftId } });
}
</script>

<template>
  <table class="schedule-grid">
    <thead>
      <tr>
        <th>员工</th>
        <th v-for="date in dates" :key="date">{{ date }}</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="row in matrix.rows" :key="row.employeeId">
        <td>{{ row.employeeId }}</td>
        <td
          v-for="date in dates"
          :key="date"
          :draggable="!!cellShift(row.employeeId, date)"
          :class="{
            locked: isLocked(row.employeeId, date),
            conflict: (row.cells[date] ?? '').includes('+'),
            'drop-target': isDropTarget(row.employeeId, date),
          }"
          @click="onCellClick(row.employeeId, date)"
          @dragstart="onDragStart($event, row.employeeId, date)"
          @dragover="onDragOver($event, row.employeeId, date)"
          @drop="onDrop($event, row.employeeId, date)"
          @dragend="dragging = null"
        >
          {{ row.cells[date] ?? "—" }}
          <span v-if="isLocked(row.employeeId, date)">🔒</span>
        </td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.schedule-grid { width: 100%; border-collapse: collapse; font-size: 13px; }
.schedule-grid th, .schedule-grid td { border: 1px solid var(--border); padding: 6px 8px; text-align: center; }
.schedule-grid td { cursor: pointer; }
.schedule-grid td[draggable="true"] { cursor: grab; }
.schedule-grid td.locked { background: #eff6ff; }
.schedule-grid td.conflict { background: #fef2f2; color: #b91c1c; }
.schedule-grid td.drop-target { outline: 2px dashed #93c5fd; outline-offset: -2px; }
</style>
