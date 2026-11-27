from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from ortools.sat.python import cp_model

from constraints.dsl.models import Employee, ScheduleProblem, Shift, parse_hhmm


@dataclass
class Assignment:
    employee_id: str
    date: date
    shift_id: str


def is_night_shift(shift: Shift) -> bool:
    """开始时间 ≥ 20:00 或早于 06:00 视为夜班。"""
    start = parse_hhmm(shift.start)
    return start >= 20 * 60 or start < 6 * 60


@dataclass
class SolveContext:
    problem: ScheduleProblem
    model: cp_model.CpModel
    x: dict[tuple[str, date, str], cp_model.IntVar]
    dates: list[date]
    employee_by_id: dict[str, Employee]
    shift_by_id: dict[str, Shift]
    # 建模索引：避免约束构造阶段以 O(员工数 × 变量数) 反复扫描全部变量。
    by_employee: dict[str, dict[tuple[date, str], cp_model.IntVar]] = field(default_factory=dict)
    by_day_shift: dict[tuple[date, str], list[cp_model.IntVar]] = field(default_factory=dict)

    def allowed(self, emp_id: str, day: date, shift_id: str) -> bool:
        return (emp_id, day, shift_id) in self.x

    def var(self, emp_id: str, day: date, shift_id: str) -> cp_model.IntVar:
        return self.x[(emp_id, day, shift_id)]

    def employee_vars(self, emp_id: str) -> dict[tuple[date, str], cp_model.IntVar]:
        return self.by_employee.get(emp_id, {})

    def shift_vars(self, day: date, shift_id: str) -> list[cp_model.IntVar]:
        return self.by_day_shift.get((day, shift_id), [])


def attribute_mismatch(employee: Employee, shift: Shift) -> bool:
    """班次的每条自定义维度要求都需与员工属性完全一致。"""
    return any(employee.attributes.get(key) != value for key, value in shift.requirements.items())


def build_model(problem: ScheduleProblem) -> SolveContext:
    """只为“当天可用且具备班次资质”的员工建变量：两类硬约束在建模阶段即过滤。"""
    model = cp_model.CpModel()
    dates = problem.dates()
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    x: dict[tuple[str, date, str], cp_model.IntVar] = {}
    by_employee: dict[str, dict[tuple[date, str], cp_model.IntVar]] = defaultdict(dict)
    by_day_shift: dict[tuple[date, str], list[cp_model.IntVar]] = defaultdict(list)
    hard_attribute = any(
        c.type == "attribute_match" and c.level == "hard" for c in problem.constraints
    )
    for emp in problem.employees:
        unavailable = set(emp.unavailable)
        for day in dates:
            if day in unavailable:
                continue
            for shift in problem.shifts:
                if shift.required_skills and not set(shift.required_skills).issubset(set(emp.skills)):
                    continue
                if hard_attribute and attribute_mismatch(emp, shift):
                    continue
                var = model.NewBoolVar(f"x_{emp.id}_{day.isoformat()}_{shift.id}")
                x[(emp.id, day, shift.id)] = var
                by_employee[emp.id][(day, shift.id)] = var
                by_day_shift[(day, shift.id)].append(var)
    return SolveContext(problem, model, x, dates, employees, shifts, dict(by_employee), dict(by_day_shift))


def collect_assignments(ctx: SolveContext, solver: cp_model.CpSolver) -> list[Assignment]:
    out: list[Assignment] = []
    for (emp_id, day, shift_id), var in ctx.x.items():
        if solver.Value(var) == 1:
            out.append(Assignment(emp_id, day, shift_id))
    return sorted(out, key=lambda a: (a.date, a.shift_id, a.employee_id))
