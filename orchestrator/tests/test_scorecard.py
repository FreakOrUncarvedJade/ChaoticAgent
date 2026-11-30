import httpx
import pytest
from httpx import ASGITransport

from common.models import ScheduleSession
from orchestrator.scorecard import build_scorecard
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


def _solution(
    *,
    hours: dict[str, float] | None = None,
    night: dict[str, int] | None = None,
    weekend: dict[str, int] | None = None,
    violations: list[dict] | None = None,
) -> dict:
    hours = hours if hours is not None else {"e1": 8.0, "e2": 8.0}
    night = night if night is not None else {"e1": 0, "e2": 0}
    weekend = weekend if weekend is not None else {"e1": 0, "e2": 0}
    return {
        "status": "optimal",
        "assignments": [{"employee_id": eid, "date": "2026-12-07", "shift_id": "morning"} for eid in hours],
        "metrics": {
            "cost": 320.0,
            "total_hours": sum(hours.values()),
            "night_counts": night,
            "weekend_counts": weekend,
            "hours_by_employee": hours,
        },
        "violations": violations or [],
    }


def test_scorecard_perfect_solution_is_grade_a():
    card = build_scorecard(_solution())
    assert card["overall"] == 100
    assert card["grade"] == "A"
    assert card["metrics"]["coverage_shortfall"] == 0
    assert card["metrics"]["hard_violations"] == 0


def test_scorecard_penalizes_coverage_shortfall():
    card = build_scorecard(
        _solution(
            violations=[
                {"constraint_type": "coverage", "details": {"demand": 3, "assigned": 2}},
                {"constraint_type": "coverage", "details": {"demand": 4, "assigned": 3}},
            ]
        )
    )
    # 缺口 2：覆盖分 100-20*2=60；硬约束分 100-10*2=80
    assert card["metrics"]["coverage_shortfall"] == 2
    assert card["items"]["coverage"]["score"] == 60
    assert card["items"]["hard_constraints"]["score"] == 80
    assert card["grade"] == "C"
    assert card["review_required"] is True


def test_scorecard_penalizes_unfair_night_distribution():
    card = build_scorecard(
        _solution(hours={"e1": 24.0, "e2": 0.0}, night={"e1": 3, "e2": 0})
    )
    # gini_hours = gini_night = 0.5 → 公平性 50
    assert card["metrics"]["gini_hours"] == 0.5
    assert card["metrics"]["gini_night"] == 0.5
    assert card["items"]["fairness"]["score"] == 50
    assert card["grade"] == "B"


def test_scorecard_empty_solution_is_grade_d():
    card = build_scorecard({"status": "feasible", "assignments": [], "metrics": {}, "violations": []})
    assert card["overall"] == 0
    assert card["grade"] == "D"


async def test_scorecard_api_reads_pending_result_gate(client, session):
    session.add(
        ScheduleSession(
            id="ses_score",
            requirement_text="下周排班",
            stage="explained",
            pending_gate={"gate": "result", "solution": _solution(), "explanation": {}},
        )
    )
    await session.commit()

    resp = await client.get("/v1/sessions/ses_score/scorecard")
    assert resp.status_code == 200
    assert resp.json()["grade"] == "A"


async def test_scorecard_api_requires_available_result(client, session):
    session.add(ScheduleSession(id="ses_wait", requirement_text="下周排班", stage="created"))
    await session.commit()

    resp = await client.get("/v1/sessions/ses_wait/scorecard")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_scorecard_api_unknown_session(client):
    resp = await client.get("/v1/sessions/ses_missing/scorecard")
    assert resp.status_code == 404