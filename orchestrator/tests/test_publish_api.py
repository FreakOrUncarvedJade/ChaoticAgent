import json

import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.models import ArtifactVersion, Job, ScheduleSession, User
from common.security import hash_password
from orchestrator import auth as auth_module
from orchestrator.service import app

PROBLEM = {
    "horizon": {"start": "2026-12-07", "days": 7},
    "shifts": [{"id": "morning", "start": "08:00", "end": "16:00"}],
}
SOLUTION = {"assignments": [{"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"}]}


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _login(client, session) -> None:
    session.add(
        User(
            id="usr_mgr",
            username="mgr",
            password_hash=hash_password("secret123"),
            must_change_password=False,
        )
    )
    await session.commit()
    auth_module.reset_login_rate_limit()
    resp = await client.post(
        "/v1/auth/login", json={"username": "mgr", "password": "secret123"}
    )
    assert resp.status_code == 204


@pytest.fixture
async def auth_client(client, session):
    await _login(client, session)
    return client


@pytest.fixture
def authorize(monkeypatch):
    """Skip the workforce profile round-trip; dedicated tests exercise it with respx."""
    from orchestrator import service

    async def allow(team_id: str, cookie: str) -> None:
        return None

    monkeypatch.setattr(service, "assert_team_access", allow)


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


async def test_publish_requires_login(client, session):
    await _published_session(session)
    resp = await client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 401


async def test_publish_requires_team_session(auth_client, session, authorize):
    session.add(ScheduleSession(id="ses_1", requirement_text="x", stage="published"))
    await session.commit()
    resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_publish_unknown_session(auth_client, authorize):
    resp = await auth_client.post("/v1/sessions/ses_missing/publish")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_publish_rejects_unpublished_stage(auth_client, session, authorize):
    session.add(
        ScheduleSession(
            id="ses_1", requirement_text="x", stage="awaiting_review", team_id="t1"
        )
    )
    await session.commit()
    resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_publish_rejects_job_without_version(auth_client, session, authorize):
    session.add(
        ScheduleSession(
            id="ses_1", requirement_text="x", stage="published", team_id="t1", latest_job_id="job_1"
        )
    )
    session.add(
        Job(
            id="job_1",
            kind="orchestrate",
            status="succeeded",
            session_id="ses_1",
            result={},
        )
    )
    await session.commit()
    resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_publish_rejects_missing_horizon(auth_client, session, monkeypatch, authorize):
    session.add(
        ScheduleSession(
            id="ses_1",
            requirement_text="x",
            stage="published",
            team_id="t1",
            base_problem={"shifts": []},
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
            payload={"problem": {"shifts": []}, "solution": SOLUTION, "explanation": {}},
        )
    )
    await session.commit()
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_publish_forwards_to_workforce(auth_client, session, monkeypatch, authorize):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        route = respx.post("http://wf/internal/publications").mock(
            return_value=httpx.Response(201, json={"publication_id": "pub_1", "version": 1})
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 200
    assert resp.json()["publication_id"] == "pub_1"
    assert route.called
    request = route.calls[0].request
    posted = request.content.decode()
    assert "2026-12-07" in posted
    assert "emp_1" in posted
    assert request.headers["X-SSA-Service-Token"] == "tok"
    body = json.loads(posted)
    assert body["team_id"] == "t1"
    assert body["session_id"] == "ses_1"
    assert body["period_start"] == "2026-12-07"
    assert body["days"] == 7
    assert len(body["result_hash"]) == 64
    assert body["published_by"] == "usr_mgr"


async def test_publish_upstream_failure_is_502(auth_client, session, monkeypatch, authorize):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        respx.post("http://wf/internal/publications").mock(
            return_value=httpx.Response(500, json={"detail": "boom"})
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 502
    assert resp.json()["code"] == "workforce_publish_failed"


async def test_publish_workforce_down_is_503(auth_client, session, monkeypatch, authorize):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        respx.post("http://wf/internal/publications").mock(side_effect=httpx.ConnectError("down"))
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 503
    assert resp.json()["code"] == "workforce_unavailable"


async def test_publish_without_workforce_url_is_503(
    auth_client, session, monkeypatch, authorize
):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "")
    resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 503
    assert resp.json()["code"] == "workforce_unavailable"


async def test_publish_rejects_other_team_manager(auth_client, session, monkeypatch):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    with respx.mock:
        respx.get("http://wf/workforce/api/me/profile").mock(
            return_value=httpx.Response(
                200, json={"role": "manager", "teams": [{"id": "t2", "name": "B店"}]}
            )
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_publish_rejects_team_employee(auth_client, session, monkeypatch):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    with respx.mock:
        respx.get("http://wf/workforce/api/me/profile").mock(
            return_value=httpx.Response(
                200, json={"role": "employee", "teams": [{"id": "t1", "name": "A店"}]}
            )
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 404


async def test_publish_allows_team_manager_and_forwards_cookie(
    auth_client, session, monkeypatch
):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        profile = respx.get("http://wf/workforce/api/me/profile").mock(
            return_value=httpx.Response(
                200, json={"role": "manager", "teams": [{"id": "t1", "name": "A店"}]}
            )
        )
        respx.post("http://wf/internal/publications").mock(
            return_value=httpx.Response(201, json={"publication_id": "pub_1", "version": 1})
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 200
    assert profile.called
    assert "ssa_session=" in profile.calls[0].request.headers["cookie"]


async def test_publish_profile_failure_is_503(auth_client, session, monkeypatch):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    with respx.mock:
        respx.get("http://wf/workforce/api/me/profile").mock(
            side_effect=httpx.ConnectError("down")
        )
        resp = await auth_client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 503
    assert resp.json()["code"] == "workforce_unavailable"
