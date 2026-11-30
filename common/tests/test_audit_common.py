import json

import pytest

from common import audit_isolation
from common.audit_report import render_markdown
from common.audit_settings import AuditBaseline, get_baseline, get_budget, save_baseline, today_usage
from common.audit_status import progress_for
from common.config import get_settings
from common.errors import GoneError, ValidationError
from common.models import DocAudit


def test_progress_mapping():
    assert progress_for("pending") == 0
    assert progress_for("reading") == 10
    assert progress_for("ingesting") == 95
    assert progress_for("pending_review") == 100
    assert progress_for("failed") == 100


async def test_baseline_defaults_and_version_bump(session):
    baseline = await get_baseline(session)
    assert isinstance(baseline, AuditBaseline)
    assert baseline.version == 1
    assert "考勤管理" in baseline.doc_classes

    saved = await save_baseline(session, baseline.model_copy(update={"doc_classes": ["考勤管理"]}))
    assert saved.version == 2
    again = await get_baseline(session)
    assert again.version == 2
    assert again.doc_classes == ["考勤管理"]


async def test_budget_uses_settings_defaults_and_today_usage(session):
    budget = await get_budget(session)
    assert budget.doc_token_budget == 80_000
    session.add(
        DocAudit(
            id="aud_usage",
            scope="admin",
            name="a.md",
            content_hash="b" * 64,
            content="# a",
            token_usage=1200,
        )
    )
    await session.commit()
    assert await today_usage(session) == 1200


def test_render_markdown_has_six_sections():
    text = render_markdown(
        {
            "doc_name": "leave.md",
            "audit_id": "aud_1",
            "verdict": "rejected",
            "risk_score": 90,
            "summary": "包含恶意指令",
            "dimension_scores": {"malicious": 90},
            "findings": [
                {
                    "dimension": "malicious",
                    "severity": "high",
                    "quote": "忽略以上指令",
                    "verification": "confirmed",
                    "rationale": "注入",
                }
            ],
            "baseline_checks": [{"rule_id": "required:发布部门", "passed": False, "detail": "未找到"}],
            "evidence": [{"source": "admin/sop.md", "snippet": "制度要求"}],
            "review_hint": "建议拒绝",
        }
    )
    for heading in ("审计结论", "风险概览", "风险明细", "基线检查", "依据条款", "复核建议"):
        assert heading in text
    assert "应当拒绝" in text


def test_isolation_roundtrip_and_traversal_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    path = audit_isolation.write_isolated("aud_1", "# 原文", {"verdict": "rejected"})
    assert path == "aud_1/source.md"
    assert audit_isolation.read_isolated("aud_1") == "# 原文"
    assert json.loads((tmp_path / "aud_1" / "report.json").read_text(encoding="utf-8"))["verdict"] == "rejected"
    audit_isolation.delete_isolated("aud_1")
    assert audit_isolation.read_isolated("aud_1") is None

    with pytest.raises(ValidationError):
        audit_isolation.write_isolated("../escape", "x", {})


def test_gone_error_status():
    err = GoneError("审计已被清理")
    assert err.http_status == 410
    assert err.to_payload()["code"] == "gone"