import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.models import ScheduleSession, User
from common.security import hash_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _payload(client: httpx.AsyncClient) -> dict:
    return (await client.get("/v1/templates/call_center")).json()["payload"]


async def test_confirmed_problem_starts_without_parse(client, session):
    payload = await _payload(client)
    # 与内置模板拉开差异，证明落库的是请求里的已确认问题，而不是重新加载的模板
    changed_demand = payload["shifts"][0]["demand"] + 3
    payload["shifts"][0]["demand"] = changed_demand
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
        },
    )
    assert resp.status_code in {200, 201, 202}
    session_id = resp.json()["session_id"]
    record = await session.get(ScheduleSession, session_id)
    assert record is not None
    assert record.base_problem["shifts"] == payload["shifts"]
    assert record.base_problem["shifts"][0]["demand"] == changed_demand


async def test_confirmed_problem_requires_problem(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "AI 生成模板", "problem_confirmed": True},
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_template_id(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "template_id": "tpl_x",
        },
    )
    assert resp.status_code == 422


async def test_problem_without_confirmation_is_rejected(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "AI 生成模板", "problem": payload},
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_scenario_id(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "scenario_id": "scn_x",
        },
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_explicit_template(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "template": "call_center",
        },
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_demand_curve(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "demand_curve": True,
        },
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_invalid_payload(client):
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "bad"},
            "problem_confirmed": True,
        },
    )
    assert resp.status_code == 422


def test_confirmed_problem_skips_parse_and_constraint_gate():
    from orchestrator.pipeline import _route_after_intake, _route_after_validate

    assert _route_after_intake({"problem_confirmed": True}) == "validate"
    assert _route_after_intake({"problem_confirmed": False}) == "parse"
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": True}) == "solve"
    )
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": False})
        == "gate_constraints"
    )
    assert (
        _route_after_validate({"validation": {"ok": False}, "problem_confirmed": True})
        == "validation_failed"
    )


def test_result_gate_rejection_keeps_confirmed_problem_out_of_parse():
    from orchestrator.pipeline import Deps, _route_after_result_gate

    deps = Deps(llm=None, constraints=None, solver=None, audit=None, settings=None)
    confirmed = {"review": {"decision": "reject"}, "problem_confirmed": True, "revision_round": 0}
    assert _route_after_result_gate(confirmed, deps=deps) == "confirmed_rejection"
    unconfirmed = {"review": {"decision": "reject"}, "revision_round": 0}
    assert _route_after_result_gate(unconfirmed, deps=deps) == "parse"
    locked = {
        "review": {"decision": "reject", "locks": [{"employee": "E01", "date": "2026-12-07"}]},
        "problem_confirmed": True,
        "revision_round": 0,
    }
    assert _route_after_result_gate(locked, deps=deps) == "solve"


async def test_confirmed_result_rejection_fails_fast_with_actionable_message():
    from langgraph.types import Command

    from common.errors import ReviewRoundsExceeded
    from common.llm import MockLlm
    from constraints.dsl.templates import load_template
    from orchestrator.clients import FakeConstraintClient, FakeSolverClient
    from orchestrator.pipeline import Deps, build_graph
    from orchestrator.state import initial_state

    deps = Deps(
        llm=MockLlm({"note": "unused"}),
        constraints=FakeConstraintClient(),
        solver=FakeSolverClient(),
        audit=None,
        settings=None,
    )
    graph = build_graph(deps)
    config = {"configurable": {"thread_id": "ses_confirmed_reject"}}
    state = initial_state(
        session_id="ses_confirmed_reject",
        requirement_text="AI 生成模板",
        base_problem=load_template("call_center"),
        problem_confirmed=True,
    )
    result = await graph.ainvoke(state, config)
    assert result["__interrupt__"][0].value["gate"] == "result"
    with pytest.raises(ReviewRoundsExceeded) as excinfo:
        await graph.ainvoke(Command(resume={"decision": "reject"}), config)
    # 已确认模板没有解析回退路径：必须立即失败并提示用户回到 AI 面板/手动编辑改模板
    assert "AI 助手" in excinfo.value.message
    assert "手动编辑" in excinfo.value.message
