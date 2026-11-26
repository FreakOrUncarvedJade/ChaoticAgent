from collections.abc import Callable

from constraints.dsl.models import ScheduleProblem
from constraints.policy.citations import attach_citations, verify_citations
from evalsvc.metrics import compute_metrics
from evalsvc.scenarios import ScenarioSpec, generate_scenario
from solver.objective import ObjectiveWeights, fairness_counts, fairness_metric
from solver.solve import solve


def _row(base: dict, compute: Callable[[], dict]) -> dict:
    """消融对比逐场景容错：单场景失败只产生只有 error 的行，不写假数值。"""
    try:
        return {**base, **compute()}
    except Exception as exc:  # noqa: BLE001 - 评测需要对单场景失败保持可观测
        return {**base, "error": f"{type(exc).__name__}: {exc}"[:300]}


def _solve_metrics(spec: ScenarioSpec, time_limit_s: float) -> dict:
    problem = generate_scenario(spec)
    result = solve(problem, time_limit_s=time_limit_s)
    # 与主表同源复核：timeout 等无解结果不回读 result.violations（会得到 0 违规的假象）。
    metrics = compute_metrics(problem, result.assignments)
    return {
        "hard_violations": metrics["hard_violations"],
        "cost": metrics["cost"],
        "solve_time_s": result.solve_time_s,
    }


def _detected_infeasible(spec: ScenarioSpec, time_limit_s: float) -> dict:
    problem = generate_scenario(spec)
    result = solve(problem, time_limit_s=time_limit_s)
    return {
        "detected": result.status == "infeasible",
        "localized": 0,
        "solve_time_s": result.solve_time_s,
    }


def _assignment_keys(assignments) -> set[tuple[str, object, str]]:
    return {(a.employee_id, a.date, a.shift_id) for a in assignments}


def _incremental_pair(spec: ScenarioSpec, time_limit_s: float) -> list[dict]:
    """先排一版，再制造一处扰动（基线里第一个被排班的人当天不可用），对比是否启用改动最小化。

    两个 variant 都从同一基线出发，唯一变量是 ``stability`` 软目标，
    因而是可归因的消融：changed_assignments 越小，说明增量重排越“不折腾”。
    """
    problem = generate_scenario(spec)
    base = solve(problem, time_limit_s=time_limit_s)
    if base.status not in {"optimal", "feasible"} or not base.assignments:
        raise RuntimeError(f"基线未产出可行解: {base.status}")
    # 必须扰动一个真实被排班的人，否则重排无需任何改动，消融会失去意义
    anchor = base.assignments[0]
    employees = [
        (
            emp.model_copy(update={"unavailable": sorted({*emp.unavailable, anchor.date})})
            if emp.id == anchor.employee_id
            else emp
        )
        for emp in problem.employees
    ]
    perturbed = problem.model_copy(update={"employees": employees})
    reference = _assignment_keys(base.assignments)
    off = solve(perturbed, time_limit_s=time_limit_s, weights=ObjectiveWeights(stability=0.0))
    on = solve(perturbed, time_limit_s=time_limit_s, reference=base.assignments)
    rows: list[dict] = []
    for variant, result in (("incremental_off", off), ("incremental_on", on)):
        metrics = compute_metrics(perturbed, result.assignments)
        rows.append(
            {
                "variant": variant,
                "status": result.status,
                "hard_violations": metrics["hard_violations"],
                "cost": metrics["cost"],
                "changed_assignments": len(reference ^ _assignment_keys(result.assignments)),
                "solve_time_s": result.solve_time_s,
            }
        )
    return rows


def _with_history(problem: ScheduleProblem, history: dict[str, int]) -> ScheduleProblem:
    constraints = []
    for c in problem.constraints:
        if c.type == "fairness" and c.level == "soft":
            c = c.model_copy(update={"params": {**c.params, "history": dict(history)}})
        constraints.append(c)
    return problem.model_copy(update={"constraints": constraints})


def _fairness_pair(spec: ScenarioSpec, time_limit_s: float) -> list[dict]:
    """把第一期的排班当作“上一周期”，对比是否启用累积公平。

    两个 variant 使用同一问题与同一时间上限，唯一变量是公平目标是否累加历史计数；
    ``cumulative_spread`` 为历史 + 本期口径下的最忙与最闲之差，越小说明跨周期越均衡。
    """
    problem = generate_scenario(spec)
    base = solve(problem, time_limit_s=time_limit_s)
    if base.status not in {"optimal", "feasible"} or not base.assignments:
        raise RuntimeError(f"基线未产出可行解: {base.status}")
    metric = fairness_metric(problem)
    history = fairness_counts(problem, base.assignments, metric)
    off = solve(problem, time_limit_s=time_limit_s)
    on = solve(_with_history(problem, history), time_limit_s=time_limit_s)
    rows: list[dict] = []
    for variant, result in (("fairness_off", off), ("fairness_on", on)):
        metrics = compute_metrics(problem, result.assignments)
        current = fairness_counts(problem, result.assignments, metric) if result.assignments else {}
        cumulative = {eid: history.get(eid, 0) + current.get(eid, 0) for eid in {*history, *current}}
        rows.append(
            {
                "variant": variant,
                "status": result.status,
                "hard_violations": metrics["hard_violations"],
                "cost": metrics["cost"],
                "cumulative_spread": max(cumulative.values()) - min(cumulative.values()) if cumulative else 0,
                "displaced_employees": sum(1 for eid, n in history.items() if n and current.get(eid, 0) < n),
                "solve_time_s": result.solve_time_s,
            }
        )
    return rows


def run_ablations(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    rows: list[dict] = []
    feasible_specs = [s for s in specs if s.feasible]
    infeasible_specs = [s for s in specs if not s.feasible]

    for spec in feasible_specs:
        measured = _row({}, lambda spec=spec: _solve_metrics(spec, time_limit_s))
        rows.append(
            {
                "variant": "no_llm_extraction",
                "scenario_id": spec.scenario_id,
                **measured,
                "note": "直接用标准 DSL 求解，跳过 LLM 需求抽取",
            }
        )
        try:
            for row in _incremental_pair(spec, time_limit_s):
                rows.append(
                    {
                        "scenario_id": spec.scenario_id,
                        **row,
                        "note": "同一扰动重排：off=关闭改动最小化，on=启用；changed_assignments 为与基线表的汉明距离",
                    }
                )
        except Exception as exc:  # noqa: BLE001 - 单场景失败不影响其它消融行
            for variant in ("incremental_off", "incremental_on"):
                rows.append(
                    {
                        "variant": variant,
                        "scenario_id": spec.scenario_id,
                        "error": f"{type(exc).__name__}: {exc}"[:300],
                    }
                )
        try:
            for row in _fairness_pair(spec, time_limit_s):
                rows.append(
                    {
                        "scenario_id": spec.scenario_id,
                        **row,
                        "note": "跨周期公平：off=忽略上一周期，on=历史计入；cumulative_spread 越小越均衡",
                    }
                )
        except Exception as exc:  # noqa: BLE001 - 单场景失败不影响其它消融行
            for variant in ("fairness_off", "fairness_on"):
                rows.append(
                    {
                        "variant": variant,
                        "scenario_id": spec.scenario_id,
                        "error": f"{type(exc).__name__}: {exc}"[:300],
                    }
                )
    for spec in infeasible_specs:
        rows.append(
            _row(
                {
                    "variant": "no_conflict_mining",
                    "scenario_id": spec.scenario_id,
                    "note": "只返回 INFEASIBLE，不给冲突约束",
                },
                lambda spec=spec: _detected_infeasible(spec, time_limit_s),
            )
        )
    return rows


def _rag_measure(spec: ScenarioSpec, time_limit_s: float) -> dict:
    problem = generate_scenario(spec)
    baseline = solve(problem, time_limit_s=time_limit_s)
    # 与主表同源复核：timeout 无解时 result.violations/metrics 会是空值，不能当真值用。
    metrics = compute_metrics(problem, baseline.assignments)
    citations = attach_citations(problem)
    report = verify_citations(problem, citations)
    return {
        "status": baseline.status,
        "hard_violations": metrics["hard_violations"],
        "cost": metrics["cost"],
        "citation_precision": report["precision"],
        "explanation_citations": sum(len(ids) for ids in citations.values()),
    }


def run_rag_ablation(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    """rag_on 只增加引用与溯源信息，求解输入完全相同，因此质量指标应当逐项相等。"""
    rows: list[dict] = []
    for spec in [s for s in specs if s.feasible][:3]:
        try:
            measured = _rag_measure(spec, time_limit_s)
        except Exception as exc:  # noqa: BLE001 - 单场景失败不拖垮整份评测报告
            error = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            rows.append(
                {
                    "variant": "rag_off",
                    "scenario_id": spec.scenario_id,
                    "citation_precision": None,
                    "explanation_citations": 0,
                    **error,
                }
            )
            rows.append({"variant": "rag_on", "scenario_id": spec.scenario_id, **error})
            continue
        rows.append(
            {
                "variant": "rag_off",
                "scenario_id": spec.scenario_id,
                "status": measured["status"],
                "hard_violations": measured["hard_violations"],
                "cost": measured["cost"],
                "citation_precision": None,
                "explanation_citations": 0,
            }
        )
        rows.append({"variant": "rag_on", "scenario_id": spec.scenario_id, **measured})
    return rows
