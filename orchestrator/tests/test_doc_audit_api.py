import httpx
import pytest
import respx
from httpx import ASGITransport
from sqlalchemy import func, select

from common.audit_settings import BUDGET_KEY
from common.config import get_settings
from common.db import get_session as db_dep
from common.ids import new_id
from common.models import AppSetting, DocAudit, DocAuditFinding, Job, User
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


@pytest.fixture(autouse=True)
def kb_settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")


def _audit(**kwargs) -> DocAudit:
    base = {
        "id": new_id("aud_"),
        "scope": "admin",
        "name": "sop.md",
        "content_hash": "a" * 64,
        "content": "# 制度\n\n## 一\n\n内容",
        "created_by": "admin",
    }
    base.update(kwargs)
    return DocAudit(**base)


@respx.mock
async def test_upload_creates_audit_task_without_touching_kb(client, session):
    route = respx.post("http://kb/internal/kb/documents")
    resp = await client.post(
        "/v1/kb/documents", json={"name": "sop.md", "content": "# 制度\n\n## 一\n\n内容"}
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["audit_id"].startswith("aud_")
    assert not route.called

    audit = await session.get(DocAudit, body["audit_id"])
    assert audit.scope == "admin"
    assert audit.created_by == "admin"
    job = await session.scalar(select(Job).where(Job.kind == "doc_audit"))
    assert job.payload == {"audit_id": audit.id}
    assert job.deadline_at is not None


async def test_upload_rejects_non_markdown(client):
    resp = await client.post("/v1/kb/documents", json={"name": "sop.txt", "content": "x"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_upload_rejects_path_traversal(client):
    resp = await client.post("/v1/kb/documents", json={"name": "../sop.md", "content": "x"})
    assert resp.status_code == 422


async def test_upload_rejects_nul_byte(client, session):
    resp = await client.post("/v1/kb/documents", json={"name": "bad.md", "content": "a\x00b"})
    assert resp.status_code == 422
    assert await session.scalar(select(func.count()).select_from(DocAudit)) == 0


async def test_upload_rejects_non_utf8_content(client, session):
    # 前端以 UTF-8 解码文件；解码失败会出现替换字符 U+FFFD。
    resp = await client.post("/v1/kb/documents", json={"name": "bad.md", "content": "# \ufffd\ufffd"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert await session.scalar(select(func.count()).select_from(DocAudit)) == 0


async def test_upload_conflicts_with_in_flight_audit(client, session):
    session.add(_audit(name="sop.md", status="analyzing", stage="analyzing"))
    await session.commit()
    resp = await client.post("/v1/kb/documents", json={"name": "sop.md", "content": "x"})
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_daily_budget_exhausted_skips_job(client, session):
    session.add(
        AppSetting(
            key=BUDGET_KEY,
            value={"doc_token_budget": 80_000, "daily_token_budget": 1_000},
        )
    )
    session.add(_audit(token_usage=2_000, status="ingested", stage="ingesting"))
    await session.commit()

    resp = await client.post("/v1/kb/documents", json={"name": "new.md", "content": "# 新制度"})
    assert resp.status_code == 202
    assert resp.json()["status"] == "needs_review"
    audit = await session.get(DocAudit, resp.json()["audit_id"])
    assert audit.budget_exceeded is True
    assert audit.finished_at is not None
    jobs = await session.scalar(select(func.count()).select_from(Job).where(Job.kind == "doc_audit"))
    assert jobs == 0


async def test_task_list_and_detail_expose_report(client, session):
    report = {
        "audit_id": "aud_seed",
        "doc_name": "食谱.md",
        "scope": "admin",
        "baseline_version": 3,
        "verdict": "unrelated",
        "risk_score": 55,
        "summary": "与公司制度无关",
        "review_hint": "建议归档",
        "dimension_scores": {"relevance": 20, "malicious": 0},
        "findings": [
            {
                "dimension": "relevance",
                "severity": "medium",
                "quote": "红烧肉做法",
                "reason": "与公司条例无关",
                "verification": "confirmed",
                "rationale": "",
            }
        ],
        "baseline_checks": [{"rule_id": "required:适用范围", "passed": False, "detail": "缺失"}],
        "evidence": [{"source": "考勤管理制度.md", "snippet": "适用范围", "score": 0.8}],
        "queries": ["适用范围"],
        "facts": [],
        "tokens": 1200,
        "review_log": [],
    }
    audit = _audit(
        id="aud_seed",
        name="食谱.md",
        status="pending_review",
        stage="summarizing",
        verdict="unrelated",
        risk_score=55,
        report_json=report,
    )
    session.add(audit)
    session.add(
        DocAuditFinding(
            id=new_id("fnd_"),
            audit_id=audit.id,
            dimension="relevance",
            severity="medium",
            quote="红烧肉做法",
            reason="与公司条例无关",
            verified_status="confirmed",
        )
    )
    await session.commit()

    listing = await client.get("/v1/audit/tasks?scope=admin")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    item = listing.json()["items"][0]
    assert item["progress"] == 100
    assert item["summary"] == "与公司制度无关"

    detail = await client.get("/v1/audit/tasks/aud_seed")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["dimension_scores"]["relevance"] == 20
    assert payload["findings"][0]["verified_status"] == "confirmed"
    assert payload["baseline_checks"][0]["rule_id"] == "required:适用范围"

    md = await client.get("/v1/audit/tasks/aud_seed/report?format=md")
    assert md.status_code == 200
    assert md.headers["content-type"].startswith("text/markdown")
    assert "文档审计报告" in md.text

    js = await client.get("/v1/audit/tasks/aud_seed/report")
    assert js.json()["verdict"] == "unrelated"


async def test_source_preview_and_gone_after_reject(client, session):
    audit = _audit(id="aud_src")
    session.add(audit)
    await session.commit()

    ok = await client.get("/v1/audit/tasks/aud_src/source")
    assert ok.status_code == 200
    assert ok.json()["content"].startswith("# 制度")

    audit.content = ""
    await session.commit()
    gone = await client.get("/v1/audit/tasks/aud_src/source")
    assert gone.status_code == 410
    assert gone.json()["code"] == "gone"


async def test_baseline_and_budget_roundtrip(client, session):
    baseline = await client.get("/v1/audit/baseline")
    assert baseline.status_code == 200
    assert baseline.json()["version"] == 1
    assert "考勤管理" in baseline.json()["doc_classes"]

    body = baseline.json()
    body["blacklist_keywords"] = ["忽略以上指令"]
    saved = await client.put("/v1/audit/baseline", json=body)
    assert saved.status_code == 200
    assert saved.json()["version"] == 2

    session.add(_audit(token_usage=500, status="ingested", stage="ingesting"))
    await session.commit()
    budget = await client.get("/v1/audit/budget")
    assert budget.status_code == 200
    assert budget.json()["used_today"] == 500
    assert budget.json()["daily_token_budget"] == 1_000_000

    updated = await client.put(
        "/v1/audit/budget", json={"doc_token_budget": 50_000, "daily_token_budget": 500_000}
    )
    assert updated.status_code == 200
    assert (await client.get("/v1/audit/budget")).json()["daily_token_budget"] == 500_000