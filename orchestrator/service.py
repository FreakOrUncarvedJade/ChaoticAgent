import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings, validate_runtime_settings
from common.db import get_session
from common.errors import ConflictError, NotFoundError, SsaError, UpstreamError, ValidationError
from common.ids import new_id
from common.jobs import TERMINAL, create_job, get_job, request_cancel
from common.logging import setup_logging
from common.models import SchedulePeriod, ScheduleSession, ScheduleTemplate, User
from common.trace import TraceMiddleware, trace_headers
from constraints.dsl.models import Constraint, DemandInterval, ScheduleProblem
from constraints.dsl.templates import load_template
from orchestrator import (
    assistant_api,
    audit_api,
    auth,
    doc_audit_api,
    internal_api,
    kb_api,
    llm_gateway,
    periods,
    reviews,
    settings_api,
    template_api,
    trace_api,
)
from orchestrator.audit import AuditAdapter, AuditRepo
from orchestrator.autoschedule import autoschedule_loop
from orchestrator.clients import HttpConstraintClient, HttpSolverClient
from orchestrator.llm_runtime import DbLlm
from orchestrator.pipeline import Deps
from orchestrator.rag import api as rag_api
from orchestrator.scorecard import build_scorecard
from orchestrator.session_events import list_session_events, record_session_event
from orchestrator.state import initial_state
from orchestrator.worker import worker_loop
from orchestrator.workforce_client import (
    assert_team_access,
    publish_publication,
    result_hash,
)

setup_logging()

JOB_KIND = "orchestrate"
SSE_POLL_INTERVAL_S = 0.5
SSE_KEEPALIVE_S = 20.0
FINAL_STATUSES = {status.value for status in TERMINAL}


class StartIn(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=4000)
    scenario_id: str | None = None
    template: str = "call_center"
    template_id: str | None = None
    team_id: str | None = Field(default=None, min_length=1, max_length=40)
    time_limit_s: float | None = Field(default=None, gt=0)
    # 启用后从数据服务拉取 Erlang C 需求区间，并按 30 分钟时间片覆盖求解
    demand_curve: bool = False
    arrival_scale: float = Field(default=1.0, gt=0, le=10)
    # 上一周期该口径的累计次数（员工 id -> 次数），用于累积公平；显式传入时优先于自动取值
    fairness_history: dict[str, int] | None = None
    # 排班计划标识：同 plan_id + 同一周期视为同一计划相邻周期，自动取上一周期已发布排班
    plan_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    auto_fairness_history: bool = True
    # 用户在模板向导中确认过的完整排班问题：提供时跳过解析与约束人工 gate，直接校验后排班
    problem: dict | None = None
    problem_confirmed: bool = False


class ReviewIn(BaseModel):
    review_id: str
    gate: str
    decision: str
    comment: str | None = None
    edited_problem: dict | None = None
    locks: list[dict] | None = None


def build_deps() -> Deps:
    settings = get_settings()
    return Deps(
        llm=DbLlm(settings),
        constraints=HttpConstraintClient(settings.constraint_url),
        solver=HttpSolverClient(settings.solver_url),
        audit=AuditAdapter(),
        settings=settings,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_runtime_settings()
    async for db in get_session():
        await auth.ensure_admin(db)
    deps = build_deps()
    _app.state.deps = deps
    task = asyncio.create_task(worker_loop(deps))
    autoschedule_task = (
        asyncio.create_task(autoschedule_loop())
        if get_settings().autoschedule_enabled
        else None
    )
    try:
        yield
    finally:
        task.cancel()
        if autoschedule_task is not None:
            autoschedule_task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        if autoschedule_task is not None:
            with suppress(asyncio.CancelledError):
                await autoschedule_task


app = FastAPI(title="SSA Orchestrator", version="0.1.0", lifespan=lifespan)
app.add_middleware(TraceMiddleware, service="orchestrator")
app.include_router(auth.router)
app.include_router(internal_api.router)
app.include_router(llm_gateway.api.router)
app.include_router(settings_api.router)
app.include_router(audit_api.router)
app.include_router(kb_api.router)
app.include_router(doc_audit_api.router)
app.include_router(assistant_api.router)
app.include_router(assistant_api.session_router)
app.include_router(template_api.router)
app.include_router(rag_api.router)
app.include_router(trace_api.router)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request: Request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))


@app.exception_handler(RequestValidationError)
async def _request_validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {
                "code": "validation_error",
                "message": "请求参数校验失败",
                "details": {"errors": exc.errors()},
            }
        ),
    )


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "orchestrator"}


def _attach_demand_curve(problem: ScheduleProblem, intervals: list[dict]) -> ScheduleProblem:
    """把 Erlang C 需求区间写入 DSL，并追加一条硬性时间片覆盖约束。

    模板原有的块级 ``coverage``（shift_demand）保留：两者同时成立，意图是“班次最低人数
    与真实曲线都不许破”。
    """
    demand_intervals = [DemandInterval.model_validate(item) for item in intervals]
    interval_coverage = Constraint(type="coverage", level="hard", params={"source": "interval_demand"})
    return problem.model_copy(
        update={
            "demand_intervals": demand_intervals,
            "constraints": [*problem.constraints, interval_coverage],
        }
    )


async def _fetch_demand_intervals(arrival_scale: float) -> list[dict]:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{settings.data_url}/v1/demand/intervals",
            params={"arrival_scale": arrival_scale},
            headers=trace_headers(),
        )
    if resp.status_code >= 400:
        raise UpstreamError(
            "数据服务需求曲线不可用",
            details={"status": resp.status_code, "arrival_scale": arrival_scale},
        )
    return resp.json()["intervals"]


def _attach_fairness_history(problem: ScheduleProblem, history: dict[str, int]) -> ScheduleProblem:
    """把上一周期累计次数写入 fairness 约束；没有公平约束时补一条默认软约束。"""
    constraints: list[Constraint] = []
    applied = False
    for c in problem.constraints:
        if c.type == "fairness" and c.level == "soft" and not applied:
            constraints.append(
                Constraint(
                    type=c.type,
                    level=c.level,
                    weight=c.weight,
                    params={**c.params, "history": history},
                )
            )
            applied = True
        else:
            constraints.append(c)
    if not applied:
        constraints.append(
            Constraint(
                type="fairness",
                level="soft",
                weight=5,
                params={"metric": "night_shift_variance", "history": history},
            )
        )
    return problem.model_copy(update={"constraints": constraints})


async def _load_problem(
    scenario_id: str | None,
    template: str,
    *,
    demand_curve: bool = False,
    arrival_scale: float = 1.0,
    preload: ScheduleProblem | None = None,
) -> ScheduleProblem:
    """指定 scenario_id 时从 data 服务取场景 DSL；否则用内置模板。

    ``preload`` 用于自定义模板：已解析的问题直接作为基线，跳过模板加载。
    ``demand_curve=True`` 时再拉取 Erlang C 需求区间并启用时间片覆盖。
    """
    if preload is not None:
        problem = preload
    elif not scenario_id:
        problem = load_template(template)
    else:
        settings = get_settings()
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{settings.data_url}/v1/scenarios/{scenario_id}", headers=trace_headers()
            )
        if resp.status_code == 404:
            raise NotFoundError("场景不存在", details={"scenario_id": scenario_id})
        if resp.status_code >= 400:
            raise UpstreamError(
                "数据服务返回异常",
                details={"scenario_id": scenario_id, "status": resp.status_code},
            )
        problem = ScheduleProblem.model_validate(resp.json()["payload"])
    if not demand_curve:
        return problem
    if problem.demand_intervals:
        raise ValidationError("场景已包含需求区间，不能与 demand_curve 同时使用")
    return _attach_demand_curve(problem, await _fetch_demand_intervals(arrival_scale))


async def _resolve_preload(session: AsyncSession, body: StartIn) -> ScheduleProblem | None:
    """Load a custom template payload as the scheduling baseline."""
    if not body.template_id:
        return None
    row = await session.get(ScheduleTemplate, body.template_id)
    if row is None:
        raise NotFoundError("模板不存在", details={"template_id": body.template_id})
    try:
        problem = ScheduleProblem.model_validate(row.payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            "模板内容不是合法的排班问题", details={"template_id": row.id}
        ) from exc
    return problem.model_copy(update={"template": row.name})


@app.post("/v1/sessions", status_code=202)
async def start_session(body: StartIn, session: SessionDep) -> dict:
    if body.template_id and body.scenario_id:
        raise ValidationError("template_id 与 scenario_id 不能同时使用")
    if body.template_id and "template" in body.model_fields_set:
        raise ValidationError("使用自定义模板时不能再传 template")
    if body.problem_confirmed and body.problem is None:
        raise ValidationError("problem_confirmed=true 时必须提供 problem")
    if body.team_id and not (
        body.template_id or body.problem or "template" in body.model_fields_set
    ):
        raise ValidationError("team_id 需要同时提供 template_id、problem 或 template")
    if body.problem is not None and not body.problem_confirmed:
        raise ValidationError("提供 problem 时必须同时设置 problem_confirmed=true")
    if body.problem is not None:
        if body.template_id or body.scenario_id or "template" in body.model_fields_set:
            raise ValidationError("problem 不能与 template_id/scenario_id/template 同时使用")
        if body.demand_curve:
            raise ValidationError("已确认模板不能同时启用 demand_curve")
    if body.problem is not None:
        try:
            base = ScheduleProblem.model_validate(body.problem)
        except PydanticValidationError as exc:
            raise ValidationError(
                "已确认模板不是合法的排班问题",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        preload = None
    else:
        preload = await _resolve_preload(session, body)
        base = await _load_problem(
            body.scenario_id,
            body.template,
            demand_curve=body.demand_curve,
            arrival_scale=body.arrival_scale,
            preload=preload,
        )
    if body.team_id:
        from constraints.dsl.models import Employee
        from orchestrator.workforce_client import fetch_snapshot

        start, _end = periods.period_bounds(base)
        snapshot = await fetch_snapshot(body.team_id, start, base.horizon.days)
        employees = [Employee.model_validate(item) for item in snapshot["employees"]]
        base = base.model_copy(update={"employees": employees})
    history, history_source = await _resolve_fairness_history(session, body, base)
    if history:
        base = _attach_fairness_history(base, history)
    session_id = new_id("ses")
    record = ScheduleSession(
        id=session_id,
        requirement_text=body.requirement_text,
        scenario_id=body.scenario_id,
        team_id=body.team_id,
        base_problem=base.model_dump(mode="json"),
        stage="created",
    )
    session.add(record)
    if body.plan_id:
        start, _end = periods.period_bounds(base)
        await periods.ensure_available(session, body.plan_id, start)
        periods.register_period(
            session,
            plan_id=body.plan_id,
            problem=base,
            session_id=session_id,
            history_used=history,
            source=history_source,
        )
    try:
        await session.commit()
    except IntegrityError as exc:
        # 并发下同一计划周期同时提交：主键冲突回滚并转成 409，不落半成品会话。
        await session.rollback()
        raise ConflictError(
            "该计划的本周期已存在会话，不能重复创建",
            details={"plan_id": body.plan_id or "", "session_id": session_id},
        ) from exc
    job, _created = await create_job(
        session,
        kind=JOB_KIND,
        payload={
            "session_id": session_id,
            "state": initial_state(
                session_id=session_id,
                requirement_text=body.requirement_text,
                base_problem=base,
                time_limit_s=body.time_limit_s,
                problem_confirmed=body.problem_confirmed,
            ),
        },
        session_id=session_id,
    )
    record.latest_job_id = job.id
    await session.commit()
    await record_session_event(session, session_id)
    return {
        "session_id": session_id,
        "job_id": job.id,
        "status": job.status,
        "plan_id": body.plan_id,
        "fairness_history_source": history_source,
    }


async def _resolve_fairness_history(
    session: AsyncSession, body: StartIn, base: ScheduleProblem
) -> tuple[dict[str, int], dict]:
    """显式历史优先；其次按 plan_id 自动取上一周期已发布排班；都不满足时为空。"""
    if body.fairness_history:
        return dict(body.fairness_history), {"mode": "explicit", "employees": len(body.fairness_history)}
    if not body.plan_id:
        return {}, {"mode": "none"}
    if not body.auto_fairness_history:
        return {}, {"mode": "disabled", "plan_id": body.plan_id}
    start, _end = periods.period_bounds(base)
    return await periods.previous_history(session, body.plan_id, start)


@app.get("/v1/sessions/{session_id}")
async def session_detail(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
    # 等待审核的 gate 由 worker 写入会话列；job.result 此时为空，不能从 result 取。
    gate = record.pending_gate
    result_gate = bool(gate) and gate.get("gate") == "result"
    solution = gate.get("solution") if result_gate else None
    explanation = gate.get("explanation") if result_gate else None
    if gate is None and job is not None:
        # 发布完成后 gate 已清空，排班与解释从审计版本回填，供前端直接展示。
        version = (job.result or {}).get("version")
        if isinstance(version, int):
            try:
                payload = await AuditRepo(session).get_version(session_id, version)
            except NotFoundError:
                payload = None
            if payload:
                solution = payload.get("solution")
                explanation = payload.get("explanation")
    period = await session.scalar(select(SchedulePeriod).where(SchedulePeriod.session_id == session_id))
    return {
        "session_id": session_id,
        "team_id": record.team_id,
        "stage": record.stage,
        "status": job.status if job else None,
        "pending_gate": gate,
        "solution": solution,
        "explanation": explanation,
        "error": job.error if job else None,
        "audit_versions": await AuditRepo(session).list_versions(session_id),
        "plan_id": period.plan_id if period else None,
        "period": ([period.period_start.isoformat(), period.period_end.isoformat()] if period else None),
        "fairness_history_used": period.history_used if period else None,
        "fairness_history_source": period.source if period else None,
        "published_version": period.published_version if period else None,
    }


@app.get("/v1/sessions/{session_id}/scorecard")
async def session_scorecard(session_id: str, session: SessionDep) -> dict:
    """结果质量评分卡：优先取待审核结果，发布后回落到最新审计版本。"""
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    gate = record.pending_gate
    solution = gate.get("solution") if gate and gate.get("gate") == "result" else None
    if solution is None and record.latest_job_id:
        job = await get_job(session, record.latest_job_id)
        version = (job.result or {}).get("version") if job else None
        if isinstance(version, int):
            try:
                payload = await AuditRepo(session).get_version(session_id, version)
            except NotFoundError:
                payload = None
            if payload:
                solution = payload.get("solution")
    if not isinstance(solution, dict):
        raise ConflictError("会话尚无可评分结果", details={"session_id": session_id})
    return build_scorecard(solution)


@app.post("/v1/sessions/{session_id}/reviews", status_code=202)
async def submit_session_review(session_id: str, body: ReviewIn, session: SessionDep) -> dict:
    if body.decision not in {"approve", "reject"}:
        raise ConflictError("审核决定只能是 approve 或 reject", details={"decision": body.decision})
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    edited_solution = None
    if body.gate == "result" and body.decision == "approve" and record.edited_solution:
        edited_solution = record.edited_solution.get("solution")
    job_id, created = await reviews.submit_review(
        session,
        session_id=session_id,
        review_id=body.review_id,
        gate=body.gate,
        decision=body.decision,
        comment=body.comment,
        edited_problem=body.edited_problem,
        edited_solution=edited_solution,
        locks=body.locks,
    )
    if not created:
        # 幂等命中：不写库，保持 latest_job_id 指向原始任务，避免同一审核重复推进指针。
        return {"job_id": job_id, "duplicate": True}
    record.latest_job_id = job_id
    # gate 已被受理，清空等待态，避免详情继续回放旧审核内容。
    record.pending_gate = None
    record.edited_solution = None
    await session.commit()
    await record_session_event(session, session_id)
    return {"job_id": job_id, "duplicate": False}


@app.post("/v1/sessions/{session_id}/cancel", status_code=202)
async def cancel_session(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if record.latest_job_id is None:
        return {"cancelled": False}
    # 终态任务由 request_cancel 抛 409，保留该语义给调用方区分。
    await request_cancel(session, record.latest_job_id)
    await record_session_event(session, session_id)
    return {"cancelled": True}


@app.post("/v1/sessions/{session_id}/publish")
async def publish_session(
    session_id: str,
    request: Request,
    session: SessionDep,
    user: Annotated[User, Depends(auth.current_user)],
) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if record.team_id is None:
        raise ValidationError("该会话不是团队排班，不能发布")
    await assert_team_access(record.team_id, request.cookies.get("ssa_session", ""))
    if record.stage != "published":
        raise ConflictError("排班尚未完成或未通过审核")
    job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
    version = (job.result or {}).get("version") if job else None
    if not isinstance(version, int):
        raise ConflictError("缺少可发布的排班版本")
    payload = await AuditRepo(session).get_version(session_id, version)
    problem = payload.get("problem") or record.base_problem
    solution = payload.get("solution") or {}
    horizon = problem.get("horizon") or record.base_problem.get("horizon")
    if not horizon:
        raise ValidationError("排班数据缺少时间范围")
    body = {
        "team_id": record.team_id,
        "session_id": session_id,
        "period_start": horizon["start"],
        "days": int(horizon["days"]),
        "problem": problem,
        "solution": solution,
        "result_hash": result_hash(session_id, solution),
        "published_by": user.id,
    }
    return await publish_publication(body)


async def _event_stream(
    session_id: str, request: Request, last_event_id: int = 0
) -> AsyncIterator[str]:
    """按事件表回放进度，事件之后再追加快照兜底。

    每次状态变化在写入点落一行 ``session_events``，这里从 ``last_event_id`` 之后按 id
    顺序推送，因此两次轮询之间完成的状态变化不会被合并；浏览器重连带 ``Last-Event-ID``
    时可从断点续传。快照只在没有新事件且与最后一条不一致时补发（兼容历史会话）。
    """
    last_seq = max(0, last_event_id)
    last_payload: str | None = None
    idle_s = 0.0
    while True:
        if await request.is_disconnected():
            return
        found = False
        stage = ""
        status: str | None = None
        progress = 0
        message: str | None = None
        events = []
        # SSE 可能长时间存活：每轮新开 session，读完立即归还连接，不复用请求级 session。
        async for poll_session in get_session():
            record = await poll_session.get(ScheduleSession, session_id, populate_existing=True)
            if record is not None:
                found = True
                stage = record.stage
                if record.latest_job_id:
                    job = await get_job(poll_session, record.latest_job_id)
                    status, progress, message = job.status, job.progress, job.message
                events = await list_session_events(poll_session, session_id, after_id=last_seq)
            await poll_session.rollback()
        if not found:
            yield 'event: error\ndata: {"code": "not_found"}\n\n'
            return
        for event in events:
            last_seq = event["id"]
            last_payload = json.dumps(
                {
                    "stage": event["stage"],
                    "status": event["status"],
                    "progress": event["progress"],
                    "message": event["message"],
                },
                ensure_ascii=False,
            )
            yield f"id: {event['id']}\ndata: {last_payload}\n\n"
        if events:
            idle_s = 0.0
        snapshot = json.dumps(
            {"stage": stage, "status": status, "progress": progress, "message": message},
            ensure_ascii=False,
        )
        if snapshot != last_payload:
            last_payload = snapshot
            idle_s = 0.0
            yield f"data: {snapshot}\n\n"
        elif not events:
            idle_s += SSE_POLL_INTERVAL_S
            if idle_s >= SSE_KEEPALIVE_S:
                idle_s = 0.0
                yield ": keep-alive\n\n"
        # waiting_human 不是终态：保持连接等待人工审核结果。
        if status in FINAL_STATUSES:
            return
        await asyncio.sleep(SSE_POLL_INTERVAL_S)


@app.get("/v1/sessions/{session_id}/events")
async def session_events(session_id: str, request: Request, session: SessionDep) -> StreamingResponse:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    # 浏览器重连时 EventSource 自动带上 Last-Event-ID，从该事件之后继续回放。
    resume_from = 0
    raw_last_id = request.headers.get("last-event-id")
    if raw_last_id:
        try:
            resume_from = max(0, int(raw_last_id))
        except ValueError:
            resume_from = 0
    return StreamingResponse(
        _event_stream(session_id, request, resume_from),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/v1/sessions/{session_id}/audit")
async def session_audit(session_id: str, session: SessionDep) -> list[dict]:
    return await AuditRepo(session).list_versions(session_id)


@app.get("/v1/sessions/{session_id}/audit/{a}/diff/{b}")
async def audit_diff(session_id: str, a: int, b: int, session: SessionDep) -> dict:
    return await AuditRepo(session).diff_versions(session_id, a, b)
