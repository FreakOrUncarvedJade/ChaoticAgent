<script setup lang="ts">
import { computed } from "vue";
import type { Assignment } from "../types";
import { buildScheduleMatrix } from "../utils/schedule";

const props = defineProps<{
  employees: string[];
  dates: string[];
  assignments: Assignment[];
  locked: Assignment[];
}>();

const emit = defineEmits<{ (e: "toggle-lock", value: Assignment): void }>();

const matrix = computed(() => buildScheduleMatrix(props.employees, props.dates, props.assignments));

function isLocked(employeeId: string, date: string): boolean {
  return props.locked.some((a) => a.employee_id === employeeId && a.date === date);
}

function onCellClick(employeeId: string, date: string) {
  const cell = matrix.value.rows.find((r) => r.employeeId === employeeId)?.cells[date];
  if (!cell) return;
  const shiftId = cell.split("+")[0];
  emit("toggle-lock", { employee_id: employeeId, date, shift_id: shiftId });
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
          :class="{ locked: isLocked(row.employeeId, date), conflict: (row.cells[date] ?? '').includes('+') }"
          @click="onCellClick(row.employeeId, date)"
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
.schedule-grid th, .schedule-grid td { border: 1px solid #e5e7eb; padding: 6px 8px; text-align: center; }
.schedule-grid td { cursor: pointer; }
.schedule-grid td.locked { background: #eff6ff; }
.schedule-grid td.conflict { background: #fef2f2; color: #b91c1c; }
</style>
