from datetime import date

from sqlalchemy import select

from common.errors import ValidationError
from common.models import AutoScheduleRun
from orchestrator.autoschedule import build_problem, plan_next_period, run_once, sync_team

PROBLEM = {
    "template": "call_center",
    "horizon": {"start": "2026-12-07", "days": 7},
    "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
    "employees": [{"id": "E1", "skills": []}],
    "constraints": [{"type": "coverage", "level": "hard"}],
}

TEAM = {
    "team_id": "team_test",
    "name": "测试门店",
    "schedule_lead_days": 3,
    "last_publication": {"period_start": "2026-12-07", "days": 7, "problem": PROBLEM},
}


class _Starter:
    def __init__(self, result: dict | None = None, error: Exception | None = None):
        self.calls: list = []
        self.result = result or {"session_id": "ses_auto"}
        self.error = error

    async def __call__(self, body, session):
        self.calls.append(body)
        if self.error is not None:
            raise self.error
        return self.result


def test_plan_next_period_respects_lead_days():
    assert plan_next_period(date(2026, 12, 7), 7, 3, date(2026, 12, 10)) is None
    assert plan_next_period(date(2026, 12, 7), 7, 3, date(2026, 12, 11)) == date(2026, 12, 14)


def test_build_problem_moves_horizon_only():
    updated = build_problem(PROBLEM, date(2026, 12, 14), 7)
    assert updated["horizon"] == {"start": "2026-12-14", "days": 7}
    assert updated["shifts"] == PROBLEM["shifts"]
    # 不修改上一周期的原始对象
    assert PROBLEM["horizon"]["start"] == "2026-12-07"


async def test_sync_team_creates_once_and_is_idempotent(session):
    starter = _Starter()
    first = await sync_team(session, TEAM, date(2026, 12, 11), starter=starter)
    assert first == {
        "team_id": "team_test",
        "period_start": "2026-12-14",
        "status": "created",
        "session_id": "ses_auto",
    }
    assert len(starter.calls) == 1
    body = starter.calls[0]
    assert body.problem_confirmed is True
    assert body.problem["horizon"]["start"] == "2026-12-14"
    assert body.plan_id == "auto_team_test"

    rows = (await session.scalars(select(AutoScheduleRun))).all()
    assert len(rows) == 1
    assert rows[0].status == "created"
    assert rows[0].session_id == "ses_auto"

    second = await sync_team(session, TEAM, date(2026, 12, 11), starter=starter)
    assert second is None
    assert len(starter.calls) == 1


async def test_sync_team_waits_until_due(session):
    starter = _Starter()
    assert await sync_team(session, TEAM, date(2026, 12, 1), starter=starter) is None
    assert starter.calls == []
    assert (await session.scalars(select(AutoScheduleRun))).all() == []


async def test_sync_team_records_failure_without_retry(session):
    starter = _Starter(error=ValidationError("boom"))
    result = await sync_team(session, TEAM, date(2026, 12, 11), starter=starter)
    assert result == {
        "team_id": "team_test",
        "period_start": "2026-12-14",
        "status": "failed",
    }
    rows = (await session.scalars(select(AutoScheduleRun))).all()
    assert rows[0].status == "failed"
    assert "boom" in (rows[0].message or "")

    again = await sync_team(session, TEAM, date(2026, 12, 11), starter=starter)
    assert again is None
    assert len(starter.calls) == 1


async def test_run_once_skips_when_workforce_unavailable():
    from orchestrator.workforce_client import WorkforceUnavailable

    async def loader():
        raise WorkforceUnavailable("down")

    assert await run_once(today=date(2026, 12, 11), loader=loader) == []