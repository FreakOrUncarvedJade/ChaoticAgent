from audit_service.agents.reader import read_document
from audit_service.schemas import Section
from audit_service.split import split_sections
from audit_service.tests.fakes import ScriptedLlm


def test_split_markdown_headings():
    sections = split_sections("# 请假制度\n\n## 发布部门\n\n人力资源部\n\n## 生效日期\n\n2026-01-01")
    assert [s.heading for s in sections] == ["发布部门", "生效日期"]
    assert sections[0].kind == "chapter"
    assert sections[0].text == "人力资源部"


def test_split_long_paragraph_respects_limit():
    sections = split_sections("制度" * 2000)
    assert len(sections) >= 2
    assert all(len(s.text) <= 3000 for s in sections)


def test_split_plain_text_returns_single_section():
    sections = split_sections("这是一段没有标题的制度正文。")
    assert len(sections) == 1
    assert sections[0].kind == "paragraph"


async def test_reader_extracts_facts_per_section():
    llm = ScriptedLlm({"ReaderFactsOut": {"facts": [{"name": "发布部门", "value": "人力资源部"}]}})
    sections, facts = await read_document(
        llm, "# 请假制度\n\n## 发布部门\n\n人力资源部\n\n## 生效日期\n\n2026-01-01"
    )
    assert len(sections) == 2
    assert [f.section_order for f in facts] == [1, 2]
    assert "章节标题：发布部门" in llm.calls[0]["user"]


def test_section_schema_rejects_unknown_kind():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Section(order=1, text="x", kind="unknown")
