import asyncio
import json

import pytest

from common.errors import AssistantDraftError, ValidationError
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


def test_repair_prompt_lists_schema_and_constraint_rules():
    broken = _broken_draft("grid")
    good = load_template("call_center").model_dump(mode="json")
    llm = MockLlm(
        [
            _turn([], reply="先给草稿", draft=broken),
            _turn([], reply="已修复", draft=good),
        ]
    )
    _run(llm)
    assert "30 分钟网格" in llm.calls[1][1]
    assert "required_skills" in llm.calls[1][1]
    assert "rest_between_shifts" in llm.calls[1][1]


def test_midnight_end_time_is_normalized_without_repair():
    draft = load_template("call_center").model_dump(mode="json")
    draft["shifts"][0]["start"] = "16:00"
    draft["shifts"][0]["end"] = " 24:00 "
    llm = MockLlm(_turn([], reply="已完成", draft=draft))
    response = _run(llm)
    assert len(llm.calls) == 1
    assert response.draft is not None
    assert response.draft["shifts"][0]["end"] == "00:00"
    assert response.validation is not None and response.validation["ok"] is True


def test_capacity_overflow_draft_is_returned_with_gap_not_error():
    draft = load_template("chain_store").model_dump(mode="json")
    draft["employees"] = draft["employees"][:1]
    llm = MockLlm(_turn([], reply="人数不足", draft=draft))
    response = _run(llm)
    assert len(llm.calls) == 1
    assert response.ready is False
    assert any(gap.field == "capacity" and not gap.blocking for gap in response.gaps)
    assert "DEMAND_EXCEEDS_CAPACITY" in json.dumps(response.validation, ensure_ascii=False)


def test_detect_gaps_uses_report_stats_for_capacity():
    problem = load_template("chain_store")
    report = {"ok": True, "stats": {"total_demand_hours": 9999, "total_capacity_hours": 1}}

    gaps = detect_gaps(problem, report)

    capacity = [gap for gap in gaps if gap.field == "capacity"]
    assert capacity and capacity[0].blocking is False


def _turn(questions, reply="请补充信息", draft=None):
    return {"reply": reply, "questions": questions, "draft": draft, "assumptions": []}


def _run(llm: MockLlm, content: str = "帮我排班"):
    request = AssistantRequest(messages=[ChatMessage(role="user", content=content)])
    return asyncio.run(run_assistant(request, llm))


def test_question_with_empty_prompt_is_dropped():
    llm = MockLlm(
        _turn(
            [
                {"id": "shifts", "prompt": "   ", "options": ["两班"]},
                {"id": "people", "prompt": "几人？", "options": ["5", "8"]},
            ]
        )
    )
    response = _run(llm)
    assert [q.id for q in response.questions] == ["people"]


def test_oversized_question_id_and_prompt_are_truncated():
    llm = MockLlm(_turn([{"id": "x" * 60, "prompt": "p" * 300, "options": ["A"]}]))
    response = _run(llm)
    assert len(response.questions) == 1
    assert len(response.questions[0].id) == 40
    assert len(response.questions[0].prompt) == 200


def test_non_string_and_blank_options_are_filtered():
    llm = MockLlm(
        _turn([{"id": "shifts", "prompt": "几班？", "options": ["两班", 8, None, "", "  ", "三班"]}])
    )
    response = _run(llm)
    assert response.questions[0].options == ["两班", "三班"]


def test_duplicate_question_ids_are_deduped_after_normalization():
    llm = MockLlm(
        _turn(
            [
                {"id": "Shifts ", "prompt": "几班？", "options": ["两班"]},
                {"id": "shifts", "prompt": "重复", "options": ["三班"]},
                {"id": "people", "prompt": "几人？", "options": ["5"]},
            ]
        )
    )
    response = _run(llm)
    assert [q.id for q in response.questions] == ["shifts", "people"]


def test_empty_reply_falls_back_to_default_copy():
    llm = MockLlm(_turn([], reply=""))
    response = _run(llm)
    assert response.reply.strip()


def _broken_draft(kind: str) -> dict:
    broken = load_template("call_center").model_dump(mode="json")
    if kind == "grid":
        broken["shifts"][0]["start"] = "09:15"
    else:
        broken["shifts"][1]["id"] = broken["shifts"][0]["id"]
    return broken


@pytest.mark.parametrize("kind", ["grid", "duplicate"])
def test_invalid_draft_repair_path_is_json_safe(kind):
    broken = _broken_draft(kind)
    good = load_template("call_center").model_dump(mode="json")
    llm = MockLlm(
        [
            _turn([], reply="先给草稿", draft=broken),
            _turn([], reply="已修复", draft=good),
        ]
    )
    response = _run(llm)
    assert len(llm.calls) == 2
    assert "你上一次的草稿" in llm.calls[1][1]
    assert response.validation is not None and response.validation["ok"] is True


@pytest.mark.parametrize("kind", ["grid", "duplicate"])
def test_invalid_draft_twice_raises_json_safe_validation_error(kind):
    broken = _broken_draft(kind)
    llm = MockLlm([_turn([], reply="坏草稿", draft=broken), _turn([], reply="还是坏", draft=broken)])
    with pytest.raises(ValidationError) as excinfo:
        _run(llm)
    assert excinfo.value.code == "assistant_draft_invalid"
    # 旧实现对 errors() 直接 json.dumps 会因 ctx 里的 ValueError 抛 TypeError（500）
    json.dumps(excinfo.value.details, ensure_ascii=False)
    assert len(llm.calls) == 2


def test_unknown_base_template_fails_loud():
    llm = MockLlm(_turn([]))
    request = AssistantRequest(
        messages=[ChatMessage(role="user", content="排班")], base_template="not_a_template"
    )
    with pytest.raises(ValidationError) as excinfo:
        asyncio.run(run_assistant(request, llm))
    assert "not_a_template" in excinfo.value.message
    assert llm.calls == []


def test_assistant_draft_error_is_validation_subclass():
    assert issubclass(AssistantDraftError, ValidationError)

