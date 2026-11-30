from orchestrator.llm_gateway.purposes import PURPOSE_NAMES, get_purpose
from orchestrator.llm_gateway.schemas import AssistantTurn, DailyBrief, HandoverNote, NoticeDraft


def test_all_purposes_are_registered():
    assert PURPOSE_NAMES == {
        "supervisor_turn",
        "supervisor_brief",
        "supervisor_handover",
        "supervisor_notice",
    }


def test_unknown_purpose_returns_none():
    assert get_purpose("nope") is None


def test_schemas_accept_minimal_payloads():
    assert AssistantTurn.model_validate({"say": "好的"}).tool_call is None
    assert DailyBrief.model_validate({"title": "t", "summary": "s"}).actions == []
    assert HandoverNote.model_validate({"summary": "s"}).checklist == []
    assert NoticeDraft.model_validate({"title": "t", "body": "b"}).body == "b"


def test_prompt_versions_are_stable():
    first = get_purpose("supervisor_turn").prompt.version
    second = get_purpose("supervisor_turn").prompt.version
    assert first == second
    assert len(first) == 8


def test_brief_prompt_requires_empty_citations_without_hits():
    text = get_purpose("supervisor_brief").prompt.text
    assert "citation_ids" in text
    assert "空数组" in text