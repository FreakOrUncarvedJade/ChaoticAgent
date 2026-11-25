import httpx
import pytest
from httpx import ASGITransport

from ssa.constraints.dsl.templates import load_template
from ssa.constraints.service import app


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class _FakeResponse:
    def __init__(self, payload) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, handler) -> None:
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        return False

    def post(self, url, *, json, timeout=None):
        return self._handler(url, json, timeout)


def _patch_solver(monkeypatch, handler) -> None:
    monkeypatch.setattr(
        "ssa.constraints.service.httpx.Client", lambda **_kwargs: _FakeClient(handler)
    )


def _inflated_problem() -> dict:
    problem = load_template("call_center").model_dump(mode="json")
    for shift in problem["shifts"]:
        shift["demand"] = 999
    return problem


async def test_validate_endpoint_reports_stats(client):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/validate", json={"problem": problem})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["stats"]["hard_constraints"] >= 5


async def test_conflict_endpoint_short_circuits_on_precheck(client, monkeypatch):
    def handler(*_args, **_kwargs):
        raise AssertionError("预检不可行时不应调用求解服务")

    _patch_solver(monkeypatch, handler)
    resp = await client.post("/v1/conflict", json={"problem": _inflated_problem()})
    body = resp.json()
    assert body["feasible"] is False
    assert "DEMAND_EXCEEDS_CAPACITY" in body["precheck_codes"]
    assert body["indices"] == []


async def test_conflict_endpoint_reports_feasible_with_single_base_solve(client, monkeypatch):
    calls: list[dict] = []

    def handler(url, payload, timeout):
        calls.append({"url": url, "json": payload, "timeout": timeout})
        return _FakeResponse({"status": "optimal"})

    _patch_solver(monkeypatch, handler)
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

    def handler(_url, payload, _timeout):
        calls.append(payload["problem"]["template"])
        return _FakeResponse({"status": "timeout"})

    _patch_solver(monkeypatch, handler)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 504
    assert resp.json()["code"] == "timeout"
    # 确实进入了求解（而非预检短路），且超时不会被当成不可行
    assert len(calls) == 1


async def test_conflict_endpoint_maps_connection_error_to_unified_body(client, monkeypatch):
    def handler(*_args, **_kwargs):
        raise httpx.ConnectError("solver down")

    _patch_solver(monkeypatch, handler)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 500
    assert resp.json()["code"] == "ssa_error"
    assert resp.json()["details"] == {"error": "ConnectError"}


async def test_conflict_endpoint_maps_read_timeout_to_504(client, monkeypatch):
    def handler(*_args, **_kwargs):
        raise httpx.ReadTimeout("solver too slow")

    _patch_solver(monkeypatch, handler)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 504
    assert resp.json()["code"] == "timeout"


class _BadJsonResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self):
        raise ValueError("not json")


async def test_conflict_endpoint_rejects_invalid_json(client, monkeypatch):
    _patch_solver(monkeypatch, lambda *_args, **_kwargs: _BadJsonResponse())
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 500
    assert resp.json()["details"] == {"reason": "invalid_json"}


async def test_conflict_endpoint_rejects_unknown_solver_status(client, monkeypatch):
    _patch_solver(monkeypatch, lambda *_args, **_kwargs: _FakeResponse({"status": "weird"}))
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 500
    assert resp.json()["code"] == "ssa_error"


async def test_conflict_endpoint_rejects_non_object_solver_payload(client, monkeypatch):
    _patch_solver(monkeypatch, lambda *_args, **_kwargs: _FakeResponse(["not", "an", "object"]))
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/conflict", json={"problem": problem})
    assert resp.status_code == 500
    assert resp.json()["details"] == {"reason": "not_an_object"}


async def test_unknown_template_detail_returns_404(client):
    resp = await client.get("/v1/templates/not_a_template")
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "not_found"
    assert "call_center" in body["details"]["allowed"]
