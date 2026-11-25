from collections.abc import Callable
from dataclasses import dataclass, field

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.validators.semantics import validate_problem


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
        return ConflictResult(
            indices=[], messages=[], solver_calls=1, note=CONFLICT_BASE_FEASIBLE_NOTE
        )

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
            "note": "预检即判定不可行，未进入求解",
        }

    result = minimize_conflict(problem, solve_fn, max_checks=max_checks)
    if (
        result.solver_calls == 1
        and result.indices == []
        and result.note == CONFLICT_BASE_FEASIBLE_NOTE
    ):
        return {
            "feasible": True,
            "indices": [],
            "messages": [],
            "precheck_codes": [],
            "note": result.note,
        }
    return {
        "feasible": False,
        "indices": result.indices,
        "messages": result.messages,
        "precheck_codes": [],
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
}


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
