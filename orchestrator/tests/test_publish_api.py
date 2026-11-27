import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.models import ArtifactVersion, Job, ScheduleSession
from orchestrator.service import app

PROBLEM = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": [{"id": "morning"}]}
SOLUTION = {"assignments": [{"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"}]}


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _published_session(session) -> None:
    session.add(
        ScheduleSession(
            id="ses_1",
            requirement_text="x",
            stage="published",
            team_id="t1",
            base_problem=PROBLEM,
            latest_job_id="job_1",
        )
    )
    session.add(
        Job(
            id="job_1",
            kind="orchestrate",
            status="succeeded",
            session_id="ses_1",
            result={"version": 1},
        )
    )
    session.add(
        ArtifactVersion(
            id="ver_1",
            session_id="ses_1",
            version=1,
            kind="schedule",
            payload={"problem": PROBLEM, "solution": SOLUTION, "explanation": {}},
        )
    )
    await session.commit()


async def test_publish_requires_team_session(client, session):
    session.add(ScheduleSession(id="ses_1", requirement_text="x", stage="published"))
    await session.commit()
    resp = await client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_publish_forwards_to_workforce(client, session, monkeypatch):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        route = respx.post("http://wf/internal/publications").mock(
            return_value=httpx.Response(201, json={"publication_id": "pub_1", "version": 1})
        )
        resp = await client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 200
    assert resp.json()["publication_id"] == "pub_1"
    assert route.called
    posted = route.calls[0].request.content.decode()
    assert "2026-12-07" in posted
    assert "emp_1" in posted
