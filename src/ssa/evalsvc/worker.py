import asyncio
import logging
import time

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.jobs import claim_job, fail_job, finish_job, pending_job_ids, set_progress
from ssa.common.llm import build_llm
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.evalsvc.ablation import run_ablations
from ssa.evalsvc.baselines import greedy_schedule, llm_schedule
from ssa.evalsvc.metrics import compute_metrics
from ssa.evalsvc.report import write_report
from ssa.evalsvc.scenarios import ScenarioSpec, generate_scenario, generate_suite
from ssa.solver.model import Assignment
from ssa.solver.solve import solve

logger = logging.getLogger(__name__)

JOB_KIND = "eval"
IDLE_POLL_INTERVAL_S = 0.5
# 计划要求：size=500 的 cp_sat 放宽到 30s，其余方法/规模沿用调用方限制。
LARGE_SCENARIO_SIZE = 500
LARGE_SCENARIO_TIME_LIMIT_S = 30.0


class EvalRequest(BaseModel):
    templates: list[str] = Field(default_factory=lambda: ["call_center", "chain_store", "hospital"])
    sizes: list[int] = Field(default_factory=lambda: [20, 100])
    seeds: list[int] = Field(default_factory=lambda: [1, 2])
    methods: list[str] = Field(default_factory=lambda: ["greedy", "cp_sat", "llm_direct"])
    include_ablations: bool = True


def _run_method(
    problem: ScheduleProblem, method: str, *, llm, time_limit_s: float
) -> dict:
    start = time.perf_counter()
    if method == "greedy":
        assignments: list[Assignment] = greedy_schedule(problem)
        status = "ok"
    elif method == "cp_sat":
        result = solve(problem, time_limit_s=time_limit_s)
        assignments, status = result.assignments, result.status
    elif method == "llm_direct":
        if llm is None:
            raise RuntimeError("llm_direct 需要可用的 LLM 客户端")
        assignments, status = llm_schedule(problem, llm), "ok"
    else:
        raise ValueError(f"未知评测方法 {method}")
    return {
        "method": method,
        "status": status,
        "solve_time_s": round(time.perf_counter() - start, 3),
        **compute_metrics(problem, assignments),
    }


def _error_entry(spec: ScenarioSpec, method: str | None, exc: Exception) -> dict:
    return {
        "scenario_id": spec.scenario_id,
        "template": spec.template,
        "size": spec.size,
        "seed": spec.seed,
        "feasible": spec.feasible,
        "conflict": spec.conflict,
        "method": method,
        "error": f"{type(exc).__name__}: {exc}"[:300],
    }


def _summarize(rows: list[dict], errors: list[dict]) -> dict:
    summary: dict = {
        "scenarios": len({r["scenario_id"] for r in rows}),
        "rows": len(rows),
        "errors": len(errors),
    }
    for method in sorted({r["method"] for r in rows}):
        subset = [r for r in rows if r["method"] == method]
        n = len(subset)
        summary[method] = {
            "avg_hard_violations": round(sum(r["hard_violations"] for r in subset) / n, 3),
            "avg_cost": round(sum(r["cost"] for r in subset) / n, 2),
            "avg_solve_time_s": round(sum(r["solve_time_s"] for r in subset) / n, 3),
        }
    return summary


def run_evaluation(request: EvalRequest, *, time_limit_s: float = 10.0) -> dict:
    """同步实现：内部会调用 asyncio.run（llm_schedule），因此必须放到子线程执行。"""
    specs = generate_suite(
        templates=tuple(request.templates),
        sizes=tuple(request.sizes),
        seeds=tuple(request.seeds),
    )
    llm = build_llm() if "llm_direct" in request.methods else None
    rows: list[dict] = []
    errors: list[dict] = []
    for spec in specs:
        try:
            problem = generate_scenario(spec)
        except Exception as exc:  # noqa: BLE001 - 单场景生成失败不拖垮整份报告
            errors.append(_error_entry(spec, None, exc))
            continue
        for method in request.methods:
            limit = (
                LARGE_SCENARIO_TIME_LIMIT_S
                if method == "cp_sat" and spec.size >= LARGE_SCENARIO_SIZE
                else time_limit_s
            )
            # 按 scenario/method 隔离异常：失败只进 errors，不污染 rows 的数值汇总。
            try:
                row = _run_method(problem, method, llm=llm, time_limit_s=limit)
            except Exception as exc:  # noqa: BLE001 - 单个方法失败不应中断整轮评测
                errors.append(_error_entry(spec, method, exc))
                continue
            rows.append(
                {
                    "scenario_id": spec.scenario_id,
                    "template": spec.template,
                    "size": spec.size,
                    "seed": spec.seed,
                    "feasible": spec.feasible,
                    "conflict": spec.conflict,
                    **row,
                }
            )
    ablations = run_ablations(specs, time_limit_s=time_limit_s) if request.include_ablations else []
    return {"rows": rows, "summary": _summarize(rows, errors), "ablations": ablations, "errors": errors}


async def run_eval_job(session: AsyncSession, job_id: str) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    request = EvalRequest.model_validate(job.payload["request"])
    await set_progress(session, job_id, 5, "生成评测场景")
    try:
        # run_evaluation 是同步函数且内部有 asyncio.run，直接 await 会阻塞事件循环并报错
        payload = await asyncio.to_thread(run_evaluation, request)
    except Exception:  # 评测失败必须落成 failed，不能卡在 running
        logger.exception("eval job failed job_id=%s", job_id)
        await fail_job(session, job_id, "eval_failed", "评测执行异常")
        return
    await set_progress(session, job_id, 90, "写出报告")
    payload["artifacts"] = write_report(job_id, payload)
    await finish_job(session, job_id, payload)


async def run_once(session: AsyncSession) -> bool:
    ids = await pending_job_ids(session, JOB_KIND, limit=1)
    if not ids:
        return False
    await run_eval_job(session, ids[0])
    return True


async def worker_loop(poll_interval: float = IDLE_POLL_INTERVAL_S) -> None:
    while True:
        processed = False
        try:
            async for session in get_session():
                processed = await run_once(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("eval worker poll failed")
        if not processed:
            await asyncio.sleep(poll_interval)
