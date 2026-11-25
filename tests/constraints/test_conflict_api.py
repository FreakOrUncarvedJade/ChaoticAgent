import httpx
import pytest
from httpx import ASGITransport

from ssa.constraints.dsl.templates import load_template
from ssa.constraints.service import app


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_validate_endpoint_reports_stats(client):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/validate", json={"problem": problem})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["stats"]["hard_constraints"] >= 5


async def test_conflict_endpoint_short_circuits_on_precheck(client):
    problem = load_template("call_center").model_dump(mode="json")
    for shift in problem["shifts"]:
        shift["demand"] = 999
    resp = await client.post("/v1/conflict", json={"problem": problem})
    body = resp.json()
    assert body["feasible"] is False
    assert "DEMAND_EXCEEDS_CAPACITY" in body["precheck_codes"]
    assert body["indices"] == []


class _FakeResponse:
    def __init__(self, status: str) -> None:
        self._status = status

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"status": self._status}


async def test_conflict_endpoint_reports_feasible_with_single_base_solve(client, monkeypatch):
    calls: list[dict] = []

    def fake_post(url, *, json, timeout):
        calls.append({"url": url, "json": json, "timeout": timeout})
        return _FakeResponse("optimal")

    monkeypatch.setattr("ssa.constraints.service.httpx.post", fake_post)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    body = resp.json()
    assert resp.status_code == 200
    assert body["feasible"] is True
    assert body["indices"] == []
    assert body["messages"] == []
    # 只做一次基准求解：进入求解后不再重复跑一次 solve_fn(problem)
    assert len(calls) == 1
    assert calls[0]["url"].endswith("/v1/solve-now")


async def test_conflict_endpoint_maps_solver_timeout_to_504(client, monkeypatch):
    calls: list[str] = []

    def fake_post(_url, *, json, timeout):
        calls.append(json["problem"]["template"])
        return _FakeResponse("timeout")

    monkeypatch.setattr("ssa.constraints.service.httpx.post", fake_post)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 504
    assert resp.json()["code"] == "timeout"
    # 确实进入了求解（而非预检短路），且超时不会被当成不可行
    assert len(calls) == 1


async def test_unknown_template_detail_returns_404(client):
    resp = await client.get("/v1/templates/not_a_template")
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "not_found"
    assert "call_center" in body["details"]["allowed"]
