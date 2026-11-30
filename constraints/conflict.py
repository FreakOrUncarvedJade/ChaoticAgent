from collections.abc import Callable
from dataclasses import dataclass, field

from constraints.dsl.models import ScheduleProblem
from constraints.validators.semantics import validate_problem


@dataclass
class FeasibilityVerdict:
    feasible: bool
    reasons: list[str] = field(default_factory=list)
    precheck_codes: list[str] = field(default_factory=list)


@dataclass
class ConflictResult:
    indices: list[int]
    messages: list[str]
    solver_calls: int
    note: str = ""


CONFLICT_BASE_FEASIBLE_NOTE = "该问题实际可行"


def precheck(problem: ScheduleProblem) -> FeasibilityVerdict:
    report = validate_problem(problem)
    errors = [i for i in report.issues if i.severity == "error"]
    return FeasibilityVerdict(
        feasible=not errors,
        reasons=[i.message for i in errors],
        precheck_codes=[i.code for i in errors],
    )


def minimize_conflict(
    problem: ScheduleProblem,
    solve_fn: Callable[[ScheduleProblem], bool],
    max_checks: int = 24,
) -> ConflictResult:
    """单遍删除式筛选，定位不可约冲突集（IIS）。

    契约：
    - ``solve_fn`` 必须确定，且只有在其“证明不可行”时才返回 False；超时、取消或
      其他未得到结论的情形不得当作不可行，否则会误删约束。
    - 单遍筛选依赖单调性：删除约束不会把可行变为不可行，因此一遍即可得到 IIS。
    """
    if max_checks < 1:
        raise ValueError("max_checks 必须为正整数")

    base_ok = solve_fn(problem)
    if base_ok:
        return ConflictResult(indices=[], messages=[], solver_calls=1, note=CONFLICT_BASE_FEASIBLE_NOTE)

    keep = list(range(len(problem.constraints)))
    calls = 1
    converged = False
    for idx in list(keep):
        if calls >= max_checks:
            break
        trial_constraints = [c for i, c in enumerate(problem.constraints) if i in keep and i != idx]
        trial = problem.model_copy(update={"constraints": trial_constraints})
        calls += 1
        if not solve_fn(trial):
            keep.remove(idx)
    else:
        converged = True

    if not keep:
        note = "移除全部约束后仍不可行：问题在数据层面不可行（与约束参数无关）"
    elif not converged:
        note = f"已达求解预算 {max_checks} 次，冲突集未收敛"
    else:
        note = ""
    # 预算耗尽时 keep 只是“尚未验证的候选集”，不能逐条声称为冲突，否则会误导调用方。
    return ConflictResult(
        indices=keep,
        messages=describe_conflict(problem, keep) if converged else [],
        solver_calls=calls,
        note=note,
    )


def localize(
    problem: ScheduleProblem,
    solve_fn: Callable[[ScheduleProblem], bool],
    max_checks: int = 24,
) -> dict:
    """定位导致不可行的约束，返回统一的冲突结构。

    ``solve_fn`` 契约与 :func:`minimize_conflict` 一致：只有证明问题不可行时才返回 False；
    超时、取消、调用失败等未得到结论的情形必须抛异常，不得返回 False，否则会误删约束。
    预检不可行时不进入求解；预检可行时只做一次基准求解（由 ``minimize_conflict`` 内部完成）。
    """
    verdict = precheck(problem)
    if not verdict.feasible:
        return {
            "feasible": False,
            "indices": [],
            "messages": verdict.reasons,
            "precheck_codes": verdict.precheck_codes,
            "impacts": [],
            "note": "预检即判定不可行，未进入求解",
        }

    result = minimize_conflict(problem, solve_fn, max_checks=max_checks)
    if result.solver_calls == 1 and result.indices == [] and result.note == CONFLICT_BASE_FEASIBLE_NOTE:
        return {
            "feasible": True,
            "indices": [],
            "messages": [],
            "precheck_codes": [],
            "impacts": [],
            "note": result.note,
        }
    return {
        "feasible": False,
        "indices": result.indices,
        "messages": result.messages,
        "precheck_codes": [],
        "impacts": describe_conflict_impacts(problem, result.indices),
        "note": result.note,
    }


_LABELS = {
    "coverage": "覆盖要求（每班次在岗人数）",
    "rest_between_shifts": "班间休息要求",
    "max_weekly_hours": "周工时上限",
    "min_weekly_hours": "周工时下限",
    "max_consecutive_days": "最大连续工作天数",
    "max_one_shift_per_day": "每日最多一个班次",
    "skill_match": "技能/资质匹配",
    "fairness": "公平性偏好",
    "preference_satisfaction": "员工偏好",
    "required_day_off": "指定休息日",
    "cost_budget": "人力成本预算",
}

_SUGGESTIONS = {
    "coverage": "增加可排班员工，或下调相关班次的最低人数 / 放宽技能要求",
    "rest_between_shifts": "放宽班间最小休息时间，或调整相邻班次的开始时间",
    "max_weekly_hours": "提高相关员工的周工时上限，或增加兼职/临时人员",
    "min_weekly_hours": "下调最低周工时，或给相关员工补充更多班次",
    "max_consecutive_days": "放宽最大连续工作天数，或增加轮换人员",
    "max_one_shift_per_day": "放宽每日单班限制，或将需求拆到其他日期",
    "skill_match": "放宽岗位技能要求，或增补具备所需技能的员工",
    "fairness": "放宽公平性要求，或接受更大的工时差异",
    "preference_satisfaction": "把员工偏好改为软约束，或与员工协商调整",
    "required_day_off": "调整指定休息日，或由其他员工覆盖该日期",
    "cost_budget": "提高预算上限，或减少高成本员工的班次",
}

_MAX_IMPACTED_EMPLOYEES = 20
_MAX_IMPACTED_DATES = 14


def _cap(items: list, limit: int) -> list:
    return items[:limit]


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _coverage_dates(problem: ScheduleProblem) -> list:
    dates = [day for day in problem.dates() if any(problem.demand_for(s, day) > 0 for s in problem.shifts)]
    return _cap(dates, _MAX_IMPACTED_DATES)


def _coverage_candidates(problem: ScheduleProblem) -> list[str]:
    needed = {
        skill
        for shift in problem.shifts
        if shift.demand > 0 or shift.demand_by_weekday
        for skill in shift.required_skills
    }
    if not needed:
        return _cap([e.id for e in problem.employees], _MAX_IMPACTED_EMPLOYEES)
    matched = [
        e.id for e in problem.employees if needed.issubset(set(e.skills))
    ] or [e.id for e in problem.employees if set(e.skills) & needed]
    return _cap(matched, _MAX_IMPACTED_EMPLOYEES)


def _impacted_employees(problem: ScheduleProblem, constraint, dates: list) -> list[str]:
    if constraint.type == "coverage":
        return _coverage_candidates(problem)
    if constraint.type == "cost_budget":
        ordered = sorted(problem.employees, key=lambda e: -e.hourly_cost)
        return _cap([e.id for e in ordered], 3)
    if constraint.type == "min_weekly_hours":
        return _cap(
            [e.id for e in problem.employees if e.min_weekly_hours > 0],
            _MAX_IMPACTED_EMPLOYEES,
        )
    if constraint.type == "max_weekly_hours":
        ordered = sorted(problem.employees, key=lambda e: e.max_weekly_hours)
        return _cap([e.id for e in ordered if e.max_weekly_hours < 40] or [e.id for e in ordered],
                    _MAX_IMPACTED_EMPLOYEES)
    if constraint.type == "required_day_off":
        listed = [str(item) for item in _as_list(constraint.params.get("employee_ids"))]
        listed += [str(item) for item in _as_list(constraint.params.get("employee_id"))]
        if listed:
            return _cap(listed, _MAX_IMPACTED_EMPLOYEES)
    return _cap([e.id for e in problem.employees], _MAX_IMPACTED_EMPLOYEES)


def describe_conflict_impacts(problem: ScheduleProblem, indices: list[int]) -> list[dict]:
    """把冲突约束映射为受影响的员工/日期与可执行建议。

    员工与日期是“可能相关”的范围提示，不声称精确责任；列表都做了截断，避免
    大团队/长周期把响应体撑大。索引越界与 :func:`describe_conflict` 保持同样契约。
    """
    all_dates = _cap(problem.dates(), _MAX_IMPACTED_DATES)
    impacts: list[dict] = []
    for idx in indices:
        if not 0 <= idx < len(problem.constraints):
            raise ValueError(f"约束索引越界: {idx}")
        constraint = problem.constraints[idx]
        if constraint.type == "coverage":
            dates = _coverage_dates(problem)
        elif constraint.type == "required_day_off":
            listed = [str(item) for item in _as_list(constraint.params.get("dates"))]
            listed += [str(item) for item in _as_list(constraint.params.get("date"))]
            dates = _cap(listed, _MAX_IMPACTED_DATES) if listed else all_dates
        else:
            dates = all_dates
        impacts.append(
            {
                "index": idx,
                "type": constraint.type,
                "label": _LABELS.get(constraint.type, constraint.type),
                "level": constraint.level,
                "employee_ids": _impacted_employees(problem, constraint, dates),
                "dates": dates,
                "suggestion": _SUGGESTIONS.get(constraint.type, "放宽该约束或补充可用人力"),
            }
        )
    return impacts


def describe_conflict(problem: ScheduleProblem, indices: list[int]) -> list[str]:
    lines: list[str] = []
    for idx in indices:
        if not 0 <= idx < len(problem.constraints):
            raise ValueError(f"约束索引越界: {idx}")
        c = problem.constraints[idx]
        label = _LABELS.get(c.type, c.type)
        params = "，".join(f"{k}={v}" for k, v in c.params.items()) or "无参数"
        lines.append(f"约束 #{idx} {label}（{params}）与当前人力条件冲突，无法同时满足")
    return lines
