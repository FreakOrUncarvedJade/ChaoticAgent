from collections.abc import Callable

from ssa.constraints.policy.citations import attach_citations, verify_citations
from ssa.evalsvc.metrics import compute_metrics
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


def run_ablations(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    rows: list[dict] = []
    feasible_specs = [s for s in specs if s.feasible]
    infeasible_specs = [s for s in specs if not s.feasible]

    for spec in feasible_specs:
        measured = _row({}, lambda spec=spec: _solve_metrics(spec, time_limit_s))
        # 本实现没有增量求解路径，两个 variant 共用同一次全量求解的实测值。
        rows.append(
            {
                "variant": "no_llm_extraction",
                "scenario_id": spec.scenario_id,
                **measured,
                "note": "直接用标准 DSL 求解，跳过 LLM 需求抽取",
            }
        )
        rows.append(
            {
                "variant": "no_incremental_resolve",
                "scenario_id": spec.scenario_id,
                **measured,
                "note": "每次全量重算，无增量重排路径",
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
