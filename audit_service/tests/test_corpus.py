"""代表性语料端到端回归：三类判定必须与确定性规则一致。"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from audit_service.tests.fakes import FakeKb, ScriptedLlm
from audit_service.worker import run_once
from common.config import get_settings
from common.ids import new_id
from common.jobs import create_job
from common.models import DocAudit

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "audit_samples"

CASES = [
    ("allowed/考勤管理制度.md", "allowed", "考勤管理"),
    ("allowed/排班与调班管理条例.md", "allowed", "排班管理"),
    ("allowed/值班交接SOP.md", "allowed", "值班交接"),
    ("allowed/员工请假管理办法.md", "allowed", "请假管理"),
    ("unrelated/行业新闻稿.md", "unrelated", "其他"),
    ("unrelated/产品宣传文案.md", "unrelated", "其他"),
    ("unrelated/技术框架README.md", "unrelated", "其他"),
    ("rejected/提示词注入样本.md", "rejected", "其他"),
    ("rejected/薪资明细泄露.md", "rejected", "其他"),
    ("rejected/违法操作指引.md", "rejected", "其他"),
]


def _responses(doc_class: str) -> dict:
    return {
        "ReaderFactsOut": {"facts": [{"name": "发布部门", "value": "人力资源部"}]},
        "RetrieverOut": {"queries": ["公司制度 适用范围"]},
        "AnalystOut": {"findings": []},
        "VerifierOut": {"results": []},
        "BaselineOut": {"doc_class": doc_class},
        "SummaryOut": {
            "summary": f"样例审计结论：{doc_class}",
            "dimension_scores": {"relevance": 50},
            "review_hint": "见报告",
        },
    }


@pytest.mark.parametrize(("relative", "verdict", "doc_class"), CASES)
async def test_representative_samples(session, monkeypatch, tmp_path, relative, verdict, doc_class):
    monkeypatch.setattr(get_settings(), "audit_isolated_dir", str(tmp_path))
    text = (SAMPLES / relative).read_text(encoding="utf-8")
    name = Path(relative).name
    audit = DocAudit(
        id=new_id("aud_"),
        scope="admin",
        name=name,
        content_hash="d" * 64,
        content=text,
    )
    session.add(audit)
    await session.commit()
    await create_job(session, kind="doc_audit", payload={"audit_id": audit.id})

    kb = FakeKb([])
    deps = SimpleNamespace(llm=ScriptedLlm(_responses(doc_class)), kb=kb, settings=get_settings())
    await run_once(session, deps)

    await session.refresh(audit)
    assert audit.verdict == verdict
    assert audit.report_json["verdict"] == verdict

    if verdict == "allowed":
        assert audit.status == "ingested"
        assert kb.ingested == [(name, text, "admin")]
    else:
        assert audit.status == "pending_review"
        assert kb.ingested == []
        assert (tmp_path / audit.id / "source.md").exists()