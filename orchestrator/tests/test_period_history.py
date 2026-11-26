from datetime import date

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from common.models import SchedulePeriod, ScheduleSession
from constraints.dsl.templates import load_template
from orchestrator import periods
from orchestrator.service import app


@pytest.fixture
async def client(session):
    from common.db import get_session as db_dep

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


def _problem_at(start: date):
    base = load_template("call_center")
    return base.model_copy(update={"horizon": base.horizon.model_copy(update={"start": start})})


def _night(employee_id: str, day: str) -> dict:
    return {"employee_id": employee_id, "date": day, "shift_id": "night"}


async def _seed(
    session, *, plan_id: str, start: date, session_id: str, history_used, assignments, publish=True
):
    problem = _problem_at(start)
    session.add(
        ScheduleSession(
            id=session_id,
            requirement_text="seed",
            base_problem=problem.model_dump(mode="json"),
            stage="published" if publish else "created",
        )
    )
    periods.register_period(
        session,
        plan_id=plan_id,
        problem=problem,
        session_id=session_id,
        history_used=history_used,
        source={"mode": "seed"},
    )
    await session.commit()
    if publish:
        await periods.advance_after_publish(session, session_id, problem, {"assignments": assignments}, 1)


async def _start(client, **overrides):
    payload = {"requirement_text": "夜班尽量平均", "template": "call_center", **overrides}
    return await client.post("/v1/sessions", json=payload)


def _history_of(record) -> dict:
    fairness = [c for c in record["base_problem"]["constraints"] if c["type"] == "fairness"]
    return (fairness[0]["params"].get("history") if fairness else None) or {}


async def test_auto_history_uses_previous_published_period(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 30),
        session_id="ses_prev",
        history_used={},
        assignments=[_night("E01", "2026-11-30"), _night("E01", "2026-12-01"), _night("E02", "2026-12-02")],
    )
    resp = await _start(client, plan_id="cc-week")
    assert resp.status_code == 202
    body = resp.json()
    assert body["fairness_history_source"]["mode"] == "auto"
    assert body["fairness_history_source"]["previous_session_id"] == "ses_prev"
    assert body["fairness_history_source"]["previous_version"] == 1
    record = await session.get(ScheduleSession, body["session_id"])
    assert _history_of({"base_problem": record.base_problem}) == {"E01": 2, "E02": 1}


async def test_unpublished_previous_period_is_ignored(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 30),
        session_id="ses_draft",
        history_used={},
        assignments=[_night("E01", "2026-11-30")],
        publish=False,
    )
    resp = await _start(client, plan_id="cc-week")
    assert resp.status_code == 202
    assert resp.json()["fairness_history_source"]["reason"] == "no_previous_period"
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert _history_of({"base_problem": record.base_problem}) == {}


async def test_other_plan_is_not_mixed_in(client, session):
    await _seed(
        session,
        plan_id="other-plan",
        start=date(2026, 11, 30),
        session_id="ses_other",
        history_used={},
        assignments=[_night("E01", "2026-11-30")],
    )
    resp = await _start(client, plan_id="cc-week")
    assert resp.status_code == 202
    assert resp.json()["fairness_history_source"]["mode"] == "auto"
    assert resp.json()["fairness_history_source"]["reason"] == "no_previous_period"


async def test_explicit_history_wins_and_is_recorded(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 30),
        session_id="ses_prev",
        history_used={},
        assignments=[_night("E01", "2026-11-30"), _night("E01", "2026-12-01")],
    )
    resp = await _start(client, plan_id="cc-week", fairness_history={"E01": 7})
    assert resp.status_code == 202
    assert resp.json()["fairness_history_source"] == {"mode": "explicit", "employees": 1}
    period = await session.scalar(
        select(SchedulePeriod).where(SchedulePeriod.session_id == resp.json()["session_id"])
    )
    assert period.history_used == {"E01": 7}
    assert period.published_version is None


async def test_history_accumulates_across_periods(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 16),
        session_id="ses_p1",
        history_used={},
        assignments=[_night("E01", "2026-11-16")],
    )
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 23),
        session_id="ses_p2",
        history_used={"E01": 1},
        assignments=[_night("E01", "2026-11-23"), _night("E01", "2026-11-24")],
    )
    resp = await _start(client, plan_id="cc-week")
    assert resp.status_code == 202
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert _history_of({"base_problem": record.base_problem}) == {"E01": 3}


async def test_weekend_metric_counts_weekend_days():
    problem = load_template("call_center")
    assignments = [
        {"employee_id": "E01", "date": "2026-12-12", "shift_id": "morning"},  # Saturday
        {"employee_id": "E01", "date": "2026-12-13", "shift_id": "evening"},  # Sunday
        {"employee_id": "E02", "date": "2026-12-07", "shift_id": "night"},  # Monday
    ]
    counts = periods.count_by_metric(problem, assignments, "weekend_shift_variance")
    assert counts == {"E01": 2}
    night = periods.count_by_metric(problem, assignments, "night_shift_variance")
    assert night == {"E02": 1}


async def test_duplicate_plan_period_is_conflict(client):
    first = await _start(client, plan_id="cc-dup")
    assert first.status_code == 202
    second = await _start(client, plan_id="cc-dup")
    assert second.status_code == 409
    assert second.json()["code"] == "conflict"


async def test_no_plan_id_keeps_old_behaviour(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 30),
        session_id="ses_prev",
        history_used={},
        assignments=[_night("E01", "2026-11-30")],
    )
    resp = await _start(client)
    assert resp.status_code == 202
    assert resp.json()["plan_id"] is None
    assert resp.json()["fairness_history_source"] == {"mode": "none"}
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert _history_of({"base_problem": record.base_problem}) == {}
    period = await session.scalar(
        select(SchedulePeriod).where(SchedulePeriod.session_id == resp.json()["session_id"])
    )
    assert period is None


async def test_auto_history_can_be_disabled(client, session):
    await _seed(
        session,
        plan_id="cc-week",
        start=date(2026, 11, 30),
        session_id="ses_prev",
        history_used={},
        assignments=[_night("E01", "2026-11-30")],
    )
    resp = await _start(client, plan_id="cc-week", auto_fairness_history=False)
    assert resp.status_code == 202
    assert resp.json()["fairness_history_source"] == {"mode": "disabled", "plan_id": "cc-week"}
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert _history_of({"base_problem": record.base_problem}) == {}
