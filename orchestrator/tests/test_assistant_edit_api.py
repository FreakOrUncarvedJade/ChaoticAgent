import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.llm import MockLlm
from common.models import ScheduleSession, User
from common.security import hash_password
from orchestrator import auth
from orchestrator.assistant_api import reset_assistant_rate_limit
from orchestrator.service import app

PASSWORD = "secret-pass"
START = "2026-12-07"

PROBLEM = {
    "version": "1.0",
    "template": "call_center",
    "horizon": {"start": START, "days": 2},
    "shifts": [
        {"id": "morning", "start": "08:00", "end": "16:00"},
        {"id": "night", "start": "22:00", "end": "06:00"},
    ],
    "employees": [{"id": "e1"}, {"id": "e2"}],
    "constraints": [],
}

ASSIGNMENTS = [
    {"employee_id": "e1", "date": "2026-12-07", "shift_id": "morning"},
    {"employee_id": "e2", "date": "2026-12-07", "shift_id": "night"},
    {"employee_id": "e1", "date": "2026-12-08", "shift_id": "night"},
    {"employee_id": "e2", "date": "2026-12-08", "shift_id": "morning"},
]

MOVE_OK = {
    "op": "move",
    "employee_id": "e1",
    "date": "2026-12-07",
    "shift_id": "morning",
    "target_shift_id": "night",
}

MOVE_CONFLICT = {
    "op": "move",
    "employee_id": "e1",
    "date": "2026-12-07",
    "shift_id": "morning",
    "target_employee_id": "e2",
    "target_shift_id": "morning",
}


def _solution() -> dict:
    return {
        "status": "optimal",
        "assignments": [dict(item) for item in ASSIGNMENTS],
        "objective": 0.0,
        "optimal": True,
        "solve_time_s": 0.1,
        "metrics": {},
        "violations": [],
    }


async def _make_session(session, *, gate: str = "result") -> str:
    session_id = new_id("ses_")
    session.add(
        ScheduleSession(
            id=session_id,
            requirement_text="测试改班",
            base_problem=PROBLEM,
            pending_gate={
                "gate": gate,
                "problem": PROBLEM,
                "solution": _solution(),
                "explanation": {},
                "locks": [],
                "revision_round": 0,
            },
        )
    )
    await session.commit()
    return session_id


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    original_deps = getattr(app.state, "deps", None)
    app.state.deps = type("Deps", (), {"llm": MockLlm({"reply": "未识别", "ops": []})})()
    auth.reset_login_rate_limit()
    reset_assistant_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    app.state.deps = original_deps
    reset_assistant_rate_limit()


async def test_propose_and_confirm_applies_edit(client, session):
    session_id = await _make_session(session)
    app.state.deps.llm = MockLlm({"reply": "已把 e1 的早班改为夜班", "ops": [MOVE_OK]})

    resp = await client.post(
        f"/v1/sessions/{session_id}/edits", json={"instruction": "把 e1 早班改夜班"}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["changes"][0]["op"] == "move"
    assert body["violations"] == []
    assert {"employee_id": "e1", "date": START, "shift_id": "night"} in body["preview"]

    confirm = await client.post(f"/v1/sessions/{session_id}/edits/{body['draft_id']}/confirm")

    assert confirm.status_code == 200
    assert confirm.json()["status"] == "applied"
    saved = await session.get(ScheduleSession, session_id)
    assert saved is not None
    assert saved.edited_solution is not None
    assignment_items = saved.pending_gate["solution"]["assignments"]
    assert {"employee_id": "e1", "date": START, "shift_id": "night"} in assignment_items


async def test_confirm_blocks_on_hard_violation(client, session):
    session_id = await _make_session(session)
    app.state.deps.llm = MockLlm({"reply": "已调整", "ops": [MOVE_CONFLICT]})

    resp = await client.post(f"/v1/sessions/{session_id}/edits", json={"instruction": "把早班给 e2"})
    body = resp.json()
    assert body["violations"]

    confirm = await client.post(f"/v1/sessions/{session_id}/edits/{body['draft_id']}/confirm")

    assert confirm.status_code == 409
    assert confirm.json()["code"] == "conflict"
    saved = await session.get(ScheduleSession, session_id)
    assert saved is not None
    assert saved.edited_solution is None


async def test_discard_marks_draft(client, session):
    session_id = await _make_session(session)
    app.state.deps.llm = MockLlm({"reply": "已调整", "ops": [MOVE_OK]})
    resp = await client.post(f"/v1/sessions/{session_id}/edits", json={"instruction": "把 e1 早班改夜班"})
    draft_id = resp.json()["draft_id"]

    discard = await client.post(f"/v1/sessions/{session_id}/edits/{draft_id}/discard")

    assert discard.status_code == 200
    assert discard.json()["status"] == "discarded"


async def test_edit_requires_result_gate(client, session):
    session_id = await _make_session(session, gate="constraints")

    resp = await client.post(f"/v1/sessions/{session_id}/edits", json={"instruction": "改一下"})

    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_edit_requires_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/v1/sessions/ses_missing/edits", json={"instruction": "改一下"})
    app.dependency_overrides.clear()
    assert resp.status_code == 401