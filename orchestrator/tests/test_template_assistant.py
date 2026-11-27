import pytest

from common.llm import MockLlm
from constraints.dsl.templates import load_template
from orchestrator.template_assistant import (
    AssistantRequest,
    ChatMessage,
    detect_gaps,
    run_assistant,
)


def test_empty_problem_reports_blocking_gaps():
    gaps = detect_gaps(None)
    blocking = {g.field for g in gaps if g.blocking}
    assert {"horizon", "shifts", "employees"} <= blocking


def test_questions_are_limited_and_deduplicated():
    llm = MockLlm(
        {
            "reply": "请补充信息",
            "questions": [
                {"id": "shifts", "prompt": "几班？", "options": ["两班", "三班"]},
                {"id": "shifts", "prompt": "重复", "options": ["两班"]},
                {"id": "people", "prompt": "几人？", "options": ["5", "8"]},
                {"id": "hours", "prompt": "工时？", "options": ["40"]},
                {"id": "extra", "prompt": "其他？", "options": []},
            ],
            "draft": None,
            "assumptions": [],
        }
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="帮我排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert [q.id for q in response.questions] == ["shifts", "people", "hours"]
    assert response.ready is False
    assert "已知缺口" in llm.calls[0][1]


def test_invalid_llm_draft_is_repaired_once():
    broken = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "oops"}
    good = load_template("call_center").model_dump(mode="json")
    llm = MockLlm(
        [
            {"reply": "先给草稿", "questions": [], "draft": broken, "assumptions": []},
            {"reply": "已修复", "questions": [], "draft": good, "assumptions": ["使用内置呼叫中心数据"]},
        ]
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="呼叫中心排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert len(llm.calls) == 2
    assert response.draft is not None
    assert response.validation is not None and response.validation["ok"] is True
    assert response.assumptions == ["使用内置呼叫中心数据"]


def test_second_invalid_draft_raises_validation_error():
    broken = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "oops"}
    llm = MockLlm(
        [
            {"reply": "坏草稿", "questions": [], "draft": broken, "assumptions": []},
            {"reply": "还是坏", "questions": [], "draft": broken, "assumptions": []},
        ]
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="排班")])
    import asyncio

    from common.errors import ValidationError

    with pytest.raises(ValidationError):
        asyncio.run(run_assistant(request, llm))


def test_none_draft_keeps_previous_draft():
    good = load_template("chain_store").model_dump(mode="json")
    llm = MockLlm({"reply": "已了解", "questions": [], "draft": None, "assumptions": []})
    request = AssistantRequest(
        messages=[ChatMessage(role="user", content="继续")], draft=good
    )
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert response.draft is not None
    assert response.draft["template"] == "chain_store"


def test_ready_requires_no_blocking_gap_and_valid_problem():
    good = load_template("chain_store").model_dump(mode="json")
    llm = MockLlm({"reply": "已完成", "questions": [], "draft": good, "assumptions": []})
    request = AssistantRequest(messages=[ChatMessage(role="user", content="门店排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert response.ready is True
    assert response.validation is not None and response.validation["ok"] is True


def test_null_draft_with_invalid_previous_draft_returns_without_repair():
    bad = load_template("chain_store").model_dump(mode="json")
    for employee in bad["employees"]:
        employee["max_weekly_hours"] = 0
    llm = MockLlm({"reply": "请补充信息", "questions": [], "draft": None, "assumptions": []})
    request = AssistantRequest(
        messages=[ChatMessage(role="user", content="这个能排吗")], draft=bad
    )
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert len(llm.calls) == 1
    assert response.validation is not None and response.validation["ok"] is False
    assert response.ready is False
    assert response.draft == bad


def test_repair_prompt_includes_previous_bad_draft():
    broken = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "oops"}
    good = load_template("call_center").model_dump(mode="json")
    llm = MockLlm(
        [
            {"reply": "先给草稿", "questions": [], "draft": broken, "assumptions": []},
            {"reply": "已修复", "questions": [], "draft": good, "assumptions": []},
        ]
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="呼叫中心排班")])
    import asyncio

    asyncio.run(run_assistant(request, llm))
    assert "你上一次的草稿" in llm.calls[1][1]
    assert "oops" in llm.calls[1][1]


def test_detect_gaps_uses_report_stats_for_capacity():
    problem = load_template("chain_store")
    report = {"ok": True, "stats": {"total_demand_hours": 9999, "total_capacity_hours": 1}}

    gaps = detect_gaps(problem, report)

    capacity = [gap for gap in gaps if gap.field == "capacity"]
    assert capacity and capacity[0].blocking is False
