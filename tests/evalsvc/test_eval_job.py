import httpx
import pytest
from httpx import ASGITransport

from ssa.evalsvc.service import app
from ssa.evalsvc.worker import run_once


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_eval_job_runs_and_writes_report(client, session, tmp_path, monkeypatch):
    from ssa.evalsvc import report

    monkeypatch.setattr(report, "ARTIFACT_DIR", tmp_path)
    resp = await client.post(
        "/v1/eval-jobs",
        json={
            "templates": ["call_center"],
            "sizes": [20],
            "seeds": [1],
            "methods": ["greedy", "cp_sat"],
            "include_ablations": True,
        },
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert await run_once(session) is True
    body = (await client.get(f"/v1/eval-jobs/{job_id}")).json()
    assert body["status"] == "succeeded"
    assert body["result"]["summary"]["scenarios"] >= 2
    assert body["result"]["errors"] == []
    required = {
        "scenario_id",
        "template",
        "size",
        "seed",
        "feasible",
        "conflict",
        "method",
        "status",
        "hard_violations",
        "cost",
        "night_variance",
        "solve_time_s",
    }
    assert required <= set(body["result"]["rows"][0])
    assert set((tmp_path).glob(f"{job_id}*"))


async def test_report_download_formats(client, session, tmp_path, monkeypatch):
    from ssa.evalsvc import report

    monkeypatch.setattr(report, "ARTIFACT_DIR", tmp_path)
    job_id = (
        await client.post(
            "/v1/eval-jobs",
            json={
                "templates": ["call_center"],
                "sizes": [20],
                "seeds": [1],
                "methods": ["greedy"],
                "include_ablations": False,
            },
        )
    ).json()["job_id"]
    await run_once(session)
    for fmt in ("json", "csv", "md"):
        resp = await client.get(f"/v1/eval-jobs/{job_id}/report?format={fmt}")
        assert resp.status_code == 200
    missing = await client.get("/v1/eval-jobs/job_missing/report?format=json")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    bad_format = await client.get(f"/v1/eval-jobs/{job_id}/report?format=xml")
    assert bad_format.status_code == 422
    assert bad_format.json()["code"] == "validation_error"
