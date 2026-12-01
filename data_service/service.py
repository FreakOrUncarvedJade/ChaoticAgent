import math
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import NotFoundError, SsaError, ValidationError
from common.logging import setup_logging
from common.trace import TraceMiddleware
from constraints.dsl.models import ScheduleProblem
from constraints.dsl.templates import TEMPLATE_NAMES, load_template
from data_service.demand import import_arrivals_csv, required_agents
from data_service.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios

setup_logging()
app = FastAPI(title="SSA Data Service", version="0.1.0")
app.add_middleware(TraceMiddleware, service="data")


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


class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    template: str
    payload: dict


SessionDep = Annotated[AsyncSession, Depends(get_session)]

# 只读需求曲线只允许读 processed 目录下的相对路径，避免把任意本地文件暴露成接口。
PROCESSED_DIR = Path(__file__).resolve().parents[1] / "data" / "processed"
DEFAULT_DEMAND_FILE = "arrivals_30min.csv"
MIN_INTERVAL_MIN = 5
MAX_INTERVAL_MIN = 24 * 60


def _resolve_demand_source(path: str) -> Path:
    base = PROCESSED_DIR.resolve()
    candidate = Path(path)
    if candidate.is_absolute():
        raise ValidationError("需求数据路径必须是 processed 目录下的相对路径", details={"path": path})
    resolved = (base / candidate).resolve()
    if resolved != base and base not in resolved.parents:
        raise ValidationError("需求数据路径越出 processed 目录", details={"path": path})
    if not resolved.is_file():
        raise NotFoundError("需求数据文件不存在", details={"path": path})
    return resolved


def _bucket_start(interval_start: str, interval_min: int) -> str:
    """把 ``08:30`` / ``2021-01-01 08:30:00`` 归并到 interval_min 分钟粒度的桶起点。"""
    clock = interval_start.strip().split(" ")[-1]
    parts = clock.split(":")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (IndexError, ValueError) as exc:
        raise ValidationError(
            "到达量数据的时间格式不合法", details={"interval_start": interval_start}
        ) from exc
    if not 0 <= hour <= 24 or not 0 <= minute < 60:
        raise ValidationError("到达量数据的时间超出范围", details={"interval_start": interval_start})
    total_minutes = hour * 60 + minute
    bucket = total_minutes // interval_min * interval_min
    return f"{bucket // 60:02d}:{bucket % 60:02d}"


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "data"}


@app.get("/v1/templates")
async def templates() -> dict:
    return {"templates": {name: load_template(name).model_dump(mode="json") for name in TEMPLATE_NAMES}}


@app.get("/v1/demand/curve")
async def demand_curve(
    path: str = DEFAULT_DEMAND_FILE,
    start: date | None = None,
    end: date | None = None,
    interval_min: int = 30,
) -> dict:
    """分时段需求曲线：到达量 → 每时段所需在岗人数（Erlang C），并给出峰值时段。

    `start` / `end` 为闭区间日期过滤；`interval_min` 为输出时段粒度（分钟）。
    """
    if not MIN_INTERVAL_MIN <= interval_min <= MAX_INTERVAL_MIN or (MAX_INTERVAL_MIN % interval_min):
        raise ValidationError(
            f"时段粒度必须是 {MIN_INTERVAL_MIN}..{MAX_INTERVAL_MIN} 且能整除 {MAX_INTERVAL_MIN} 的分钟数",
            details={"interval_min": interval_min},
        )
    if start is not None and end is not None and start > end:
        raise ValidationError(
            "日期范围起点晚于终点",
            details={"start": start.isoformat(), "end": end.isoformat()},
        )
    source = _resolve_demand_source(path)
    try:
        intervals = import_arrivals_csv(source, interval_min=interval_min)
    except ValueError as exc:
        raise ValidationError("到达量数据不合法", details={"reason": str(exc)}) from exc

    start_text = start.isoformat() if start is not None else None
    end_text = end.isoformat() if end is not None else None
    buckets: dict[tuple[str, str], int] = {}
    for row in intervals:
        if start_text is not None and row.date < start_text:
            continue
        if end_text is not None and row.date > end_text:
            continue
        key = (row.date, _bucket_start(row.interval_start, interval_min))
        buckets[key] = buckets.get(key, 0) + row.arrivals
    if not buckets:
        raise NotFoundError(
            "指定日期范围内没有到达量数据",
            details={"path": path, "start": start_text, "end": end_text},
        )

    slots = [
        {
            "date": slot_date,
            "interval_start": slot_start,
            "arrivals": arrivals,
            "required_agents": required_agents(arrivals, interval_min=interval_min),
        }
        for (slot_date, slot_start), arrivals in sorted(buckets.items())
    ]
    peak = slots[0]
    for slot in slots[1:]:
        if slot["required_agents"] > peak["required_agents"]:
            peak = slot
    return {
        "path": source.relative_to(PROCESSED_DIR.resolve()).as_posix(),
        "interval_min": interval_min,
        "start": start_text,
        "end": end_text,
        "slots": slots,
        "peak": peak,
        "peak_required_agents": peak["required_agents"],
    }


@app.get("/v1/demand/intervals")
async def demand_intervals(
    path: str = DEFAULT_DEMAND_FILE,
    interval_min: int = 30,
    arrival_scale: float = 1.0,
) -> dict:
    """按星期几聚合历史到达量，输出可直接写入 DSL 的 30 分钟需求区间（Erlang C）。

    ``arrival_scale`` 是敏感性分析旋钮：默认 1.0 表示直接使用历史均值。
    """
    if interval_min not in (30, 60):
        raise ValidationError(
            "需求区间粒度只支持 30 或 60 分钟（需与班次的 30 分钟网格对齐）",
            details={"interval_min": interval_min},
        )
    if not math.isfinite(arrival_scale) or arrival_scale <= 0 or arrival_scale > 10:
        raise ValidationError("arrival_scale 必须在 (0, 10] 内", details={"arrival_scale": arrival_scale})
    source = _resolve_demand_source(path)
    try:
        rows = import_arrivals_csv(source, interval_min=interval_min)
    except ValueError as exc:
        raise ValidationError("到达量数据不合法", details={"reason": str(exc)}) from exc

    totals: dict[tuple[int, str], int] = {}
    days: dict[int, set[str]] = {}
    for row in rows:
        try:
            weekday = date.fromisoformat(row.date).weekday()
        except ValueError as exc:
            raise ValidationError("到达量数据的日期不合法", details={"date": row.date}) from exc
        slot = _bucket_start(row.interval_start, interval_min)
        start_min = int(slot[:2]) * 60 + int(slot[3:])
        if start_min >= 24 * 60:
            continue
        totals[(weekday, slot)] = totals.get((weekday, slot), 0) + row.arrivals
        days.setdefault(weekday, set()).add(row.date)
    if not totals:
        raise NotFoundError("没有可用的到达量数据", details={"path": path})

    intervals = []
    for (weekday, slot), total in sorted(totals.items()):
        average = total / len(days[weekday])
        start_min = int(slot[:2]) * 60 + int(slot[3:])
        end_min = start_min + interval_min
        end = "00:00" if end_min == 24 * 60 else f"{end_min // 60:02d}:{end_min % 60:02d}"
        intervals.append(
            {
                "weekday": weekday,
                "start": slot,
                "end": end,
                "arrivals": round(average, 2),
                "agents_required": required_agents(average * arrival_scale, interval_min=interval_min),
            }
        )
    peak = max(intervals, key=lambda item: item["agents_required"])
    return {
        "path": source.relative_to(PROCESSED_DIR.resolve()).as_posix(),
        "interval_min": interval_min,
        "arrival_scale": arrival_scale,
        "intervals": intervals,
        "peak": peak,
        "peak_required_agents": peak["agents_required"],
    }


@app.post("/v1/scenarios", status_code=201)
async def create_scenario(body: ScenarioIn, session: SessionDep) -> dict:
    # template 只是场景来源标签：内置模板与外部数据集（如 nsp）都可上传，
    # 但 payload 必须是完整合法的排班问题，且标签与 payload.template 一致。
    try:
        problem = ScheduleProblem.model_validate(body.payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            "场景 payload 不是合法的排班问题",
            details={"errors": exc.errors(include_url=False)},
        ) from exc
    if problem.template != body.template:
        raise ValidationError(
            "场景 payload 的模板与请求模板不一致",
            details={"template": body.template, "payload_template": problem.template},
        )
    sc = await save_scenario(
        session,
        name=body.name,
        template=body.template,
        payload=problem.model_dump(mode="json"),
    )
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "size": sc.size}


@app.get("/v1/scenarios")
async def scenarios(session: SessionDep, template: str | None = None) -> dict:
    rows = await list_scenarios(session, template)
    return {
        "items": [
            {"scenario_id": row.id, "name": row.name, "template": row.template, "size": row.size}
            for row in rows
        ]
    }


@app.get("/v1/scenarios/{scenario_id}")
async def scenario_detail(scenario_id: str, session: SessionDep) -> dict:
    sc = await get_scenario(session, scenario_id)
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "payload": sc.payload}


@app.post("/v1/seed")
async def seed(session: SessionDep) -> dict:
    before = len(await list_scenarios(session))
    rows = await seed_scenarios(session)
    return {"created": len(rows) - before, "total": len(rows)}
