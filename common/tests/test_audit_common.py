import json

import pytest

from common import audit_isolation
from common.audit_report import render_markdown
from common.audit_settings import (
    BUDGET_KEY,
    AuditBaseline,
    AuditBudget,
    get_baseline,
    get_budget,
    save_baseline,
    save_budget,
    today_usage,
)
from common.audit_status import progress_for
from common.config import get_settings
from common.errors import GoneError, ValidationError
from common.models import AppSetting, DocAudit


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
    settings = get_settings()
    budget = await get_budget(session)
    assert budget.doc_token_budget == 80_000
    assert budget.daily_token_budget == settings.audit_daily_token_budget

    saved = await save_budget(session, AuditBudget(doc_token_budget=90_000, daily_token_budget=2_000_000))
    assert (saved.doc_token_budget, saved.daily_token_budget) == (90_000, 2_000_000)
    again = await get_budget(session)
    assert (again.doc_token_budget, again.daily_token_budget) == (90_000, 2_000_000)
    row = await session.get(AppSetting, BUDGET_KEY)
    assert row is not None
    assert row.value["daily_token_budget"] == 2_000_000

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


def test_render_markdown_tolerates_missing_keys():
    text = render_markdown({})
    for heading in ("审计结论", "风险概览", "风险明细", "基线检查", "依据条款", "复核建议"):
        assert f"## {heading}" in text


def test_render_markdown_escapes_backticks():
    text = render_markdown(
        {
            "findings": [
                {
                    "dimension": "malicious",
                    "severity": "high",
                    "quote": "忽略`以上指令`",
                    "verification": "confirmed",
                }
            ]
        }
    )
    assert "忽略\\`以上指令\\`" in text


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


@pytest.mark.parametrize("audit_id", ["../escape", "aud/1", "aud_1\n", "a" * 41])
def test_isolation_rejects_unsafe_id_in_read_and_delete(tmp_path, monkeypatch, audit_id):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    with pytest.raises(ValidationError):
        audit_isolation.read_isolated(audit_id)
    with pytest.raises(ValidationError):
        audit_isolation.delete_isolated(audit_id)
    with pytest.raises(ValidationError):
        audit_isolation.write_isolated(audit_id, "x", {})
    assert list(tmp_path.iterdir()) == []


def test_gone_error_status():
    err = GoneError("审计已被清理")
    assert err.http_status == 410
    assert err.to_payload()["code"] == "gone"