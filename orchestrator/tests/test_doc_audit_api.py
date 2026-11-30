import hashlib
import json

import httpx
import pytest
import respx
from httpx import ASGITransport
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from common import audit_isolation
from common.audit_isolation import delete_isolated, write_isolated
from common.audit_settings import BUDGET_KEY
from common.config import get_settings
from common.db import get_session as db_dep
from common.ids import new_id
from common.models import AppSetting, DocAudit, DocAuditFinding, Job, User, utcnow
from common.security import hash_password
from orchestrator import auth, kb_api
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


async def _reviewable(session, **kwargs) -> DocAudit:
    audit = _audit(status="pending_review", stage="summarizing", verdict="unrelated", **kwargs)
    session.add(audit)
    await session.commit()
    return audit


@respx.mock
async def test_review_allow_ingests_to_kb(client, session):
    audit = await _reviewable(session)
    route = respx.post("http://kb/internal/kb/documents").mock(
        return_value=httpx.Response(200, json={"name": "sop.md", "chunks": 2, "corpus_version": "v2"})
    )
    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review",
        json={"action": "allow", "comment": "人工确认可入库"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ingested"
    assert body["verdict"] == "allowed"
    assert body["reviewed_by"] == "admin"
    assert body["review_action"] == "allow"

    payload = json.loads(route.calls.last.request.content)
    assert payload["name"] == "sop.md"
    assert payload["content"].startswith("# 制度")

    stored = await session.get(DocAudit, audit.id)
    assert stored.review_comment == "人工确认可入库"
    assert stored.reviewed_at is not None
    assert stored.report_json["review_log"][-1]["action"] == "allow"


@respx.mock
async def test_review_allow_uses_employee_scope(client, session):
    audit = await _reviewable(session, scope="employee")
    route = respx.post("http://kb/internal/kb/documents").mock(
        return_value=httpx.Response(200, json={"name": "sop.md", "chunks": 1, "corpus_version": "v3"})
    )
    resp = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow"})
    assert resp.status_code == 200
    assert route.calls.last.request.url.params["scope"] == "employee"


@respx.mock
async def test_review_allow_keeps_status_when_kb_fails(client, session):
    audit = await _reviewable(session)
    respx.post("http://kb/internal/kb/documents").mock(return_value=httpx.Response(500))
    resp = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow"})
    assert resp.status_code == 502
    assert resp.json()["code"] == "kb_upstream_error"
    stored = await session.get(DocAudit, audit.id)
    assert stored.status == "pending_review"
    assert stored.review_action is None


async def test_review_reject_clears_content_and_isolation(client, session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    audit = await _reviewable(session)
    audit_isolation.write_isolated(audit.id, audit.content, {"verdict": "unrelated"})
    assert audit_isolation.read_isolated(audit.id) is not None

    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review",
        json={"action": "reject", "comment": "恶意内容"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected_final"
    stored = await session.get(DocAudit, audit.id)
    assert stored.content == ""
    assert stored.verdict == "rejected"
    assert audit_isolation.read_isolated(audit.id) is None


async def test_review_reject_prunes_report_but_keeps_review_log(client, session):
    report = {
        "verdict": "rejected",
        "risk_score": 80,
        "summary": "含注入指令",
        "review_hint": "建议驳回",
        "dimension_scores": {"malicious": 90},
        "findings": [{"quote": "忽略以上指令"}],
        "review_log": [
            {"action": "archive", "comment": "旧记录", "by": "admin", "at": "2026-01-01T00:00:00+00:00"}
        ],
    }
    audit = _audit(
        status="pending_review", stage="summarizing", verdict="rejected", report_json=report
    )
    session.add(audit)
    await session.commit()

    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review", json={"action": "reject", "comment": "二次复核"}
    )
    assert resp.status_code == 200
    stored = await session.get(DocAudit, audit.id)
    assert stored.report_json["summary"] == "含注入指令"
    assert "findings" not in stored.report_json
    assert "dimension_scores" not in stored.report_json
    assert [item["action"] for item in stored.report_json["review_log"]] == ["archive", "reject"]


async def test_review_archive_keeps_report_drops_isolation(client, session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    audit = await _reviewable(session)
    audit_isolation.write_isolated(audit.id, audit.content, {"verdict": "unrelated"})
    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review", json={"action": "archive"}
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "archived"
    stored = await session.get(DocAudit, audit.id)
    assert stored.report_json is not None
    assert audit_isolation.read_isolated(audit.id) is None


async def test_review_rejects_non_reviewable_status(client, session):
    audit = _audit(status="analyzing", stage="analyzing")
    session.add(audit)
    await session.commit()
    resp = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow"})
    assert resp.status_code == 409


async def test_retry_only_for_failed(client, session):
    audit = _audit(status="failed", stage="summarizing", token_usage=900, risk_score=30)
    session.add(audit)
    await session.commit()

    resp = await client.post(f"/v1/audit/tasks/{audit.id}/retry")
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending"
    stored = await session.get(DocAudit, audit.id)
    assert stored.stage == "pending"
    assert stored.token_usage == 900
    assert stored.risk_score == 0
    job = await session.scalar(
        select(Job).where(Job.kind == "doc_audit", Job.payload["audit_id"].as_string() == audit.id)
    )
    assert job is not None

    again = await client.post(f"/v1/audit/tasks/{audit.id}/retry")
    assert again.status_code == 409


async def test_review_reject_deletes_findings(client, session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    pii = "110101199001011234"
    report = {
        "audit_id": "aud_pii",
        "doc_name": "pii.md",
        "scope": "admin",
        "verdict": "rejected",
        "risk_score": 95,
        "summary": "含身份证号与注入指令",
        "review_hint": "建议驳回",
        "dimension_scores": {"malicious": 95},
        "findings": [{"dimension": "malicious", "severity": "high", "quote": pii}],
        "review_log": [],
    }
    audit = _audit(
        id="aud_pii",
        name="pii.md",
        status="pending_review",
        stage="summarizing",
        verdict="rejected",
        report_json=report,
    )
    session.add(audit)
    session.add(
        DocAuditFinding(
            id=new_id("fnd_"),
            audit_id=audit.id,
            dimension="malicious",
            severity="high",
            quote=pii,
            reason="身份证号泄漏",
            verified_status="confirmed",
        )
    )
    audit_isolation.write_isolated(audit.id, audit.content, report)
    await session.commit()

    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review", json={"action": "reject", "comment": "含隐私信息"}
    )
    assert resp.status_code == 200
    assert (
        await session.scalar(
            select(func.count())
            .select_from(DocAuditFinding)
            .where(DocAuditFinding.audit_id == audit.id)
        )
        == 0
    )

    detail = await client.get(f"/v1/audit/tasks/{audit.id}")
    assert detail.status_code == 200
    assert detail.json()["findings"] == []
    assert pii not in detail.text

    report_resp = await client.get(f"/v1/audit/tasks/{audit.id}/report")
    assert report_resp.status_code == 200
    assert pii not in report_resp.text
    stored = await session.get(DocAudit, audit.id)
    assert stored.report_json["summary"] == "含身份证号与注入指令"
    assert stored.report_json["review_log"][-1]["action"] == "reject"


@respx.mock
async def test_review_second_call_conflicts(client, session):
    audit = await _reviewable(session)
    respx.post("http://kb/internal/kb/documents").mock(return_value=httpx.Response(200, json={}))
    first = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow"})
    assert first.status_code == 200
    second = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "archive"})
    assert second.status_code == 409


@respx.mock
async def test_review_allow_deletes_isolation_copy(client, session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    audit = await _reviewable(session)
    audit_isolation.write_isolated(audit.id, audit.content, {"verdict": "unrelated"})
    respx.post("http://kb/internal/kb/documents").mock(
        return_value=httpx.Response(200, json={"name": "sop.md", "chunks": 1, "corpus_version": "v4"})
    )
    resp = await client.post(f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow"})
    assert resp.status_code == 200
    assert audit_isolation.read_isolated(audit.id) is None


@respx.mock
async def test_review_allow_appends_review_log(client, session):
    report = {
        "verdict": "unrelated",
        "review_log": [
            {"action": "archive", "comment": "旧记录", "by": "admin", "at": "2026-01-01T00:00:00+00:00"}
        ],
    }
    audit = await _reviewable(session, report_json=report)
    respx.post("http://kb/internal/kb/documents").mock(return_value=httpx.Response(200, json={}))
    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review", json={"action": "allow", "comment": "确认入库"}
    )
    assert resp.status_code == 200
    stored = await session.get(DocAudit, audit.id)
    assert [item["action"] for item in stored.report_json["review_log"]] == ["archive", "allow"]


async def test_review_archive_appends_review_log(client, session):
    report = {
        "verdict": "unrelated",
        "review_log": [
            {"action": "reject", "comment": "旧记录", "by": "admin", "at": "2026-01-01T00:00:00+00:00"}
        ],
    }
    audit = await _reviewable(session, report_json=report)
    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review", json={"action": "archive", "comment": "归档"}
    )
    assert resp.status_code == 200
    stored = await session.get(DocAudit, audit.id)
    assert [item["action"] for item in stored.report_json["review_log"]] == ["reject", "archive"]


async def test_review_rejects_too_long_comment(client, session):
    audit = await _reviewable(session)
    resp = await client.post(
        f"/v1/audit/tasks/{audit.id}/review",
        json={"action": "archive", "comment": "长" * 1001},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_review_and_retry_missing_audit_return_404(client):
    review = await client.post("/v1/audit/tasks/aud_nope/review", json={"action": "allow"})
    assert review.status_code == 404
    assert review.json()["code"] == "not_found"
    retry = await client.post("/v1/audit/tasks/aud_nope/retry")
    assert retry.status_code == 404
    assert retry.json()["code"] == "not_found"


async def test_review_and_retry_require_admin(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_username", "someone-else")
    review = await client.post("/v1/audit/tasks/aud_any/review", json={"action": "allow"})
    assert review.status_code == 403
    retry = await client.post("/v1/audit/tasks/aud_any/retry")
    assert retry.status_code == 403


async def test_retry_resets_fields_and_creates_job(client, session):
    audit = _audit(
        status="failed",
        stage="summarizing",
        verdict="rejected",
        risk_score=90,
        budget_exceeded=True,
        report_json={"verdict": "rejected", "review_log": []},
        finished_at=utcnow(),
        token_usage=700,
    )
    session.add(audit)
    await session.commit()

    resp = await client.post(f"/v1/audit/tasks/{audit.id}/retry")
    assert resp.status_code == 200
    stored = await session.get(DocAudit, audit.id)
    assert stored.report_json is None
    assert stored.verdict is None
    assert stored.budget_exceeded is False
    assert stored.finished_at is None
    assert stored.token_usage == 700
    job = await session.scalar(select(Job).where(Job.kind == "doc_audit"))
    assert job.payload["audit_id"] == audit.id


@respx.mock
async def test_upload_creates_audit_task_without_touching_kb(client, session):
    route = respx.post("http://kb/internal/kb/documents")
    content = "# 制度\n\n## 一\n\n内容"
    resp = await client.post("/v1/kb/documents", json={"name": "sop.md", "content": content})
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["audit_id"].startswith("aud_")
    assert not route.called

    audit = await session.get(DocAudit, body["audit_id"])
    assert audit.scope == "admin"
    assert audit.created_by == "admin"
    assert audit.status == "pending"
    assert audit.stage == "pending"
    assert audit.content_hash == hashlib.sha256(content.encode("utf-8")).hexdigest()
    job = await session.scalar(select(Job).where(Job.kind == "doc_audit"))
    assert job.payload == {"audit_id": audit.id}
    assert job.deadline_at is not None


async def test_upload_records_employee_scope(client, session):
    resp = await client.post(
        "/v1/kb/documents?scope=employee", json={"name": "员工手册.md", "content": "# 手册"}
    )
    assert resp.status_code == 202
    audit = await session.get(DocAudit, resp.json()["audit_id"])
    assert audit.scope == "employee"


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


async def test_upload_rejects_nul_in_name(client, session):
    resp = await client.post("/v1/kb/documents", json={"name": "bad\x00.md", "content": "x"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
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


async def test_in_flight_unique_index_rejects_duplicate_name(session):
    session.add(_audit(scope="admin", name="dup.md", status="pending"))
    await session.commit()

    session.add(_audit(scope="admin", name="dup.md", status="reading"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


async def test_upload_allowed_when_previous_audit_is_terminal(client, session):
    session.add(_audit(name="sop.md", status="ingested", stage="ingesting"))
    await session.commit()

    resp = await client.post("/v1/kb/documents", json={"name": "sop.md", "content": "# 新版制度"})
    assert resp.status_code == 202
    assert resp.json()["status"] == "pending"


async def test_upload_maps_unique_violation_to_conflict(client, session, monkeypatch):
    # 模拟并发竞态：预检放行，但写入时被数据库局部唯一索引拦下。
    session.add(_audit(name="sop.md", status="analyzing"))
    await session.commit()

    async def never_exists(_session, _scope, _name):
        return False

    monkeypatch.setattr(kb_api, "_in_flight_exists", never_exists)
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


async def test_report_format_query_keeps_public_alias(client, session):
    report = {
        "audit_id": "aud_fmt",
        "doc_name": "制度.md",
        "scope": "admin",
        "baseline_version": 1,
        "verdict": "pass",
        "risk_score": 0,
        "summary": "合规",
        "review_hint": "",
        "dimension_scores": {},
        "findings": [],
        "baseline_checks": [],
        "evidence": [],
        "queries": [],
        "facts": [],
        "tokens": 10,
        "review_log": [],
    }
    session.add(_audit(id="aud_fmt", name="制度.md", status="pending_review", report_json=report))
    await session.commit()

    md = await client.get("/v1/audit/tasks/aud_fmt/report?format=md")
    assert md.status_code == 200
    assert md.headers["content-type"].startswith("text/markdown")
    assert "文档审计报告" in md.text

    js = await client.get("/v1/audit/tasks/aud_fmt/report?format=json")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("application/json")
    assert js.json()["verdict"] == "pass"

    default = await client.get("/v1/audit/tasks/aud_fmt/report")
    assert default.headers["content-type"].startswith("application/json")
    assert default.json()["verdict"] == "pass"


async def test_audit_api_requires_login(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/audit/tasks")).status_code == 401
    app.dependency_overrides.clear()


async def test_audit_api_requires_admin(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_username", "someone-else")
    resp = await client.get("/v1/audit/tasks")
    assert resp.status_code == 403


async def test_missing_audit_returns_404(client):
    for path in (
        "/v1/audit/tasks/aud_nope",
        "/v1/audit/tasks/aud_nope/report",
        "/v1/audit/tasks/aud_nope/source",
    ):
        resp = await client.get(path)
        assert resp.status_code == 404, path
        assert resp.json()["code"] == "not_found"


async def test_report_not_ready_returns_conflict(client, session):
    session.add(_audit(id="aud_noreport"))
    await session.commit()

    resp = await client.get("/v1/audit/tasks/aud_noreport/report")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


async def test_source_preview_and_gone_after_reject(client, session, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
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


async def test_source_falls_back_to_isolated_copy(client, session, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    audit = _audit(id="aud_disk", content="")
    session.add(audit)
    await session.commit()
    write_isolated(audit.id, "# 隔离原文", {"verdict": "rejected"})

    ok = await client.get("/v1/audit/tasks/aud_disk/source")
    assert ok.status_code == 200
    assert ok.json()["content"] == "# 隔离原文"

    delete_isolated(audit.id)
    gone = await client.get("/v1/audit/tasks/aud_disk/source")
    assert gone.status_code == 410


async def test_source_rejects_path_traversal(client):
    resp = await client.get("/v1/audit/tasks/..%2F..%2Fx/source")
    assert 400 <= resp.status_code < 500


async def test_source_rejects_unsafe_audit_id_after_load(client, session, monkeypatch, tmp_path):
    # 路由能匹配的单段非法 id 会先命中记录，再由 read_isolated 的白名单拦下。
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    session.add(_audit(id="..evil", content=""))
    await session.commit()

    resp = await client.get("/v1/audit/tasks/..evil/source")
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert not (tmp_path.parent / "evil").exists()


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
