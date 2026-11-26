import asyncio
import logging
import time
from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.config import get_settings
from ssa.common.db import get_session
from ssa.common.jobs import (
    TERMINAL,
    cancel_requested,
    claim_job,
    fail_job,
    finish_job,
    get_job,
    mark_cancelled,
    mark_timeout,
    pending_job_ids,
    requeue_job,
    set_progress,
)
from ssa.common.llm import build_llm
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.evalsvc.ablation import run_ablations, run_rag_ablation
from ssa.evalsvc.baselines import greedy_schedule, llm_schedule
from ssa.evalsvc.metrics import compute_metrics, feasibility_detection_rate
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
EVAL_ERROR_MESSAGE = "评测执行异常"


class EvalRequest(BaseModel):
    templates: list[str] = Field(default_factory=lambda: ["call_center", "chain_store", "hospital"])
    sizes: list[int] = Field(default_factory=lambda: [20, 100])
    seeds: list[int] = Field(default_factory=lambda: [1, 2])
    methods: list[str] = Field(default_factory=lambda: ["greedy", "cp_sat", "llm_direct"])
    include_ablations: bool = True


def _run_method(problem: ScheduleProblem, method: str, *, llm, time_limit_s: float) -> dict:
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


def _summarize(rows: list[dict], errors: list[dict], *, provider: str = "mock") -> dict:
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
    detection = feasibility_detection_rate(rows)
    summary["feasibility_detection_rate"] = detection
    # 场景生成只保留“按设计不可行 + 冲突类型”，未保存注入约束的索引，无法计算命中率。
    summary["conflict_localization_accuracy"] = None
    # 本次评测没有自然语言需求与标准 DSL 的成对抽取集，任何实数都会是编造。
    summary["extraction_prf"] = None
    notes: list[str] = []
    if detection is None:
        notes.append("未包含 cp_sat 结果，无法计算不可行场景检出率")
    notes.append("场景生成未保存注入约束索引，无法计算冲突定位准确率")
    if provider == "mock":
        notes.append("mock 无法评估抽取")
    else:
        notes.append("抽取评测集未纳入本次评测，extraction_prf 暂为 null")
    summary["notes"] = notes
    return summary


def run_evaluation(
    request: EvalRequest, *, time_limit_s: float = 10.0, budget_s: float | None = None
) -> dict:
    """同步实现：内部会调用 asyncio.run（llm_schedule），因此必须放到子线程执行。

    budget_s 为整轮评测的剩余时长（任务 deadline 换算），耗尽时抛 TimeoutError，
    对应计划“单次评测总时长上限 20 分钟”。
    """
    deadline = None if budget_s is None else time.monotonic() + budget_s
    specs = generate_suite(
        templates=tuple(request.templates),
        sizes=tuple(request.sizes),
        seeds=tuple(request.seeds),
    )
    llm = build_llm() if "llm_direct" in request.methods else None
    rows: list[dict] = []
    errors: list[dict] = []
    for spec in specs:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("评测超出总时长上限")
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
    ablations: list[dict] = []
    if request.include_ablations:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("评测超出总时长上限")
        ablations = run_ablations(specs, time_limit_s=time_limit_s) + run_rag_ablation(
            specs, time_limit_s=time_limit_s
        )
    return {
        "rows": rows,
        "summary": _summarize(rows, errors, provider=get_settings().llm_provider),
        "ablations": ablations,
        "errors": errors,
    }


def _remaining_budget_s(deadline_at: datetime | None) -> float | None:
    if deadline_at is None:
        return None
    deadline = deadline_at if deadline_at.tzinfo is not None else deadline_at.replace(tzinfo=UTC)
    return max(0.0, (deadline - datetime.now(UTC)).total_seconds())


async def run_eval_job(session: AsyncSession, job_id: str) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return
    try:
        request = EvalRequest.model_validate(job.payload["request"])
        await set_progress(session, job_id, 5, "生成评测场景")
        # run_evaluation 是同步函数且内部有 asyncio.run，直接 await 会阻塞事件循环并报错
        payload = await asyncio.to_thread(
            run_evaluation,
            request,
            budget_s=_remaining_budget_s(job.deadline_at),
        )
        await set_progress(session, job_id, 90, "写出报告")
        payload["artifacts"] = write_report(job_id, payload)
    except asyncio.CancelledError:
        # 服务关停：把任务退回队列而不是永久停在 running；已落终态或用户已取消则保持原状。
        current = await get_job(session, job_id)
        if current.status in {s.value for s in TERMINAL}:
            pass
        elif current.cancel_requested:
            await mark_cancelled(session, job_id)
        else:
            await requeue_job(session, job_id)
        raise
    except TimeoutError:
        await mark_timeout(session, job_id)
        return
    except Exception as exc:
        # 不把异常文本回显给调用方，避免泄露路径等内部细节；traceback 仅入日志。
        logger.exception("eval job failed job_id=%s error_type=%s", job_id, type(exc).__name__)
        await fail_job(session, job_id, "eval_failed", EVAL_ERROR_MESSAGE, {"type": type(exc).__name__})
        return
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return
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
