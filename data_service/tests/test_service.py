import copy

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from common.db import get_session
from data_service import service as data_service
from data_service.demand import required_agents
from data_service.service import app

PAYLOAD = {
    "version": "1.0",
    "template": "call_center",
    "horizon": {"start": "2026-12-07", "days": 7},
    "shifts": [{"id": "morning", "start": "08:00", "end": "16:00", "demand": 1}],
    "employees": [{"id": "E01", "skills": ["L1"]}],
    "constraints": [],
}

DEMAND_CSV = """interval_start,date,arrivals
2021-01-01 08:00:00,2021-01-01,10
2021-01-01 08:30:00,2021-01-01,6
2021-01-01 09:00:00,2021-01-01,26
2021-01-01 09:30:00,2021-01-01,2
2021-01-02 08:00:00,2021-01-02,5
"""


@pytest.fixture
async def client(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _override():
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def test_create_scenario_and_read_detail(client):
    resp = await client.post(
        "/v1/scenarios", json={"name": "demo", "template": "call_center", "payload": PAYLOAD}
    )
    assert resp.status_code == 201
    scenario_id = resp.json()["scenario_id"]

    detail = await client.get(f"/v1/scenarios/{scenario_id}")
    assert detail.status_code == 200
    assert detail.json()["payload"]["horizon"]["days"] == 7


async def test_unknown_template_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    resp = await client.post("/v1/scenarios", json={"name": "x", "template": "unknown", "payload": payload})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_external_template_matching_payload_is_accepted(client):
    """外部数据集（NSPLib 等）用自有模板标签上传；payload 自身仍是完整合法问题。"""
    payload = copy.deepcopy(PAYLOAD)
    payload["template"] = "nsp"
    resp = await client.post(
        "/v1/scenarios", json={"name": "nsp-demo", "template": "nsp", "payload": payload}
    )
    assert resp.status_code == 201
    assert resp.json()["template"] == "nsp"


async def test_invalid_payload_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    payload.pop("shifts")
    resp = await client.post(
        "/v1/scenarios", json={"name": "y", "template": "call_center", "payload": payload}
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_payload_template_mismatch_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    resp = await client.post("/v1/scenarios", json={"name": "z", "template": "hospital", "payload": payload})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_missing_name_returns_unified_error_body(client):
    resp = await client.post("/v1/scenarios", json={"template": "call_center", "payload": PAYLOAD})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert "detail" not in body


@pytest.fixture
def demand_dir(tmp_path, monkeypatch):
    (tmp_path / "arrivals.csv").write_text(DEMAND_CSV, encoding="utf-8")
    monkeypatch.setattr(data_service, "PROCESSED_DIR", tmp_path)
    return tmp_path


def test_processed_dir_points_into_repo_root():
    # 结构扁平化后包深度只有一层：PROCESSED_DIR 必须落在含 pyproject.toml 的仓库根下
    assert (data_service.PROCESSED_DIR.parents[1] / "pyproject.toml").is_file()


async def test_demand_curve_aggregates_slots_and_peak(client, demand_dir):
    resp = await client.get(
        "/v1/demand/curve",
        params={
            "path": "arrivals.csv",
            "start": "2021-01-01",
            "end": "2021-01-01",
            "interval_min": 60,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["path"] == "arrivals.csv"
    assert body["interval_min"] == 60
    slots = body["slots"]
    assert [slot["interval_start"] for slot in slots] == ["08:00", "09:00"]
    assert [slot["arrivals"] for slot in slots] == [16, 28]
    assert slots[1]["required_agents"] == required_agents(28, interval_min=60)
    assert body["peak"] == slots[1]
    assert body["peak_required_agents"] == slots[1]["required_agents"]


async def test_demand_curve_rejects_bad_granularity(client, demand_dir):
    resp = await client.get("/v1/demand/curve", params={"path": "arrivals.csv", "interval_min": 7})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert body["details"]["interval_min"] == 7


async def test_demand_curve_rejects_path_outside_processed_dir(client, demand_dir):
    resp = await client.get("/v1/demand/curve", params={"path": "../arrivals.csv"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_demand_intervals_aggregate_by_weekday(client, demand_dir):
    resp = await client.get("/v1/demand/intervals", params={"path": "arrivals.csv"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["interval_min"] == 30
    assert body["arrival_scale"] == 1.0
    friday = [item for item in body["intervals"] if item["weekday"] == 4]
    assert {item["start"] for item in friday} == {"08:00", "08:30", "09:00", "09:30"}
    first = next(item for item in friday if item["start"] == "08:00")
    assert first["arrivals"] == 10
    assert first["agents_required"] == required_agents(10)
    saturday = [item for item in body["intervals"] if item["weekday"] == 5]
    assert [item["start"] for item in saturday] == ["08:00"]
    assert saturday[0]["arrivals"] == 5
    assert saturday[0]["agents_required"] == required_agents(5)
    assert body["peak_required_agents"] == max(item["agents_required"] for item in body["intervals"])


async def test_demand_intervals_scale_never_lowers_requirement(client, demand_dir):
    base = (await client.get("/v1/demand/intervals", params={"path": "arrivals.csv"})).json()
    scaled = (
        await client.get("/v1/demand/intervals", params={"path": "arrivals.csv", "arrival_scale": 2.0})
    ).json()
    assert [item["agents_required"] for item in scaled["intervals"]] != [
        item["agents_required"] for item in base["intervals"]
    ]
    for before, after in zip(base["intervals"], scaled["intervals"], strict=True):
        assert after["agents_required"] >= before["agents_required"]
        # arrivals 是原始到达量（溯源字段），不随缩放改变
        assert after["arrivals"] == before["arrivals"]


async def test_demand_intervals_reject_bad_scale(client, demand_dir):
    resp = await client.get("/v1/demand/intervals", params={"path": "arrivals.csv", "arrival_scale": 0})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert body["details"]["arrival_scale"] == 0


async def test_demand_intervals_reject_bad_granularity(client, demand_dir):
    resp = await client.get("/v1/demand/intervals", params={"path": "arrivals.csv", "interval_min": 15})
    assert resp.status_code == 422
    assert resp.json()["details"]["interval_min"] == 15


async def test_demand_curve_rejects_reversed_date_range(client, demand_dir):
    resp = await client.get(
        "/v1/demand/curve",
        params={"path": "arrivals.csv", "start": "2021-01-02", "end": "2021-01-01"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_demand_curve_empty_range_is_not_found(client, demand_dir):
    resp = await client.get(
        "/v1/demand/curve",
        params={"path": "arrivals.csv", "start": "2030-01-01", "end": "2030-01-02"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_demand_curve_missing_file_is_not_found(client, demand_dir):
    resp = await client.get("/v1/demand/curve", params={"path": "nope.csv"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
