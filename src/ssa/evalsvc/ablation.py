from collections.abc import Callable

from ssa.evalsvc.scenarios import ScenarioSpec, generate_scenario
from ssa.solver.solve import solve


def _row(base: dict, compute: Callable[[], dict]) -> dict:
    """消融对比逐场景容错：单场景失败只产生只有 error 的行，不写假数值。"""
    try:
        return {**base, **compute()}
    except Exception as exc:  # noqa: BLE001 - 评测需要对单场景失败保持可观测
        return {**base, "error": f"{type(exc).__name__}: {exc}"[:300]}


def _solve_metrics(spec: ScenarioSpec, time_limit_s: float) -> dict:
    problem = generate_scenario(spec)
    result = solve(problem, time_limit_s=time_limit_s)
    return {
        "hard_violations": len(result.violations),
        "cost": result.metrics.get("cost", 0.0),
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


def run_ablations(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    rows: list[dict] = []
    feasible_specs = [s for s in specs if s.feasible]
    infeasible_specs = [s for s in specs if not s.feasible]

    for spec in feasible_specs:
        rows.append(
            _row(
                {"variant": "no_llm_extraction", "scenario_id": spec.scenario_id},
                lambda spec=spec: _solve_metrics(spec, time_limit_s),
            )
        )
    for spec in feasible_specs:
        rows.append(
            _row(
                {
                    "variant": "no_incremental_resolve",
                    "scenario_id": spec.scenario_id,
                    "note": "每次全量重算，耗时对照见增量重排行",
                },
                lambda spec=spec: _solve_metrics(spec, time_limit_s),
            )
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
