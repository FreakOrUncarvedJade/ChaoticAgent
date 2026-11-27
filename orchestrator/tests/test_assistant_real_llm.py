import pytest

from common.config import get_settings
from common.llm import OpenAiLlm
from constraints.dsl.models import ScheduleProblem
from constraints.validators.semantics import validate_problem
from orchestrator.template_assistant import AssistantRequest, ChatMessage, run_assistant

pytestmark = pytest.mark.llm


def _llm() -> OpenAiLlm:
    cfg = get_settings()
    if not cfg.llm_api_key:
        pytest.skip("missing SSA_LLM_API_KEY / DASHSCOPE_API_KEY")
    return OpenAiLlm(
        base_url=cfg.llm_base_url,
        api_key=cfg.llm_api_key,
        model=cfg.llm_model,
        timeout_s=cfg.llm_timeout_s,
        provider=cfg.llm_provider,
    )


def _request(text: str, **kwargs) -> AssistantRequest:
    return AssistantRequest(messages=[ChatMessage(role="user", content=text)], **kwargs)


@pytest.mark.asyncio
async def test_real_llm_novice_asks_questions():
    response = await run_assistant(_request("我们是一家咖啡店，想给店员排班"), _llm())
    assert 1 <= len(response.questions) <= 3
    assert response.ready is False
    assert all(question.prompt.strip() for question in response.questions)
    assert all(question.options or question.allow_free_text for question in response.questions)


@pytest.mark.asyncio
async def test_real_llm_expert_produces_valid_draft():
    text = (
        "连锁门店，2026-12-07 起 7 天，两班：早班 09:00-17:00、晚班 13:00-21:00，"
        "每班 2 人，周末晚班 3 人；8 名员工，每人每周最多 40 小时，班间至少休息 12 小时。"
    )
    response = await run_assistant(_request(text, base_template="chain_store"), _llm())
    assert response.draft is not None
    problem = ScheduleProblem.model_validate(response.draft)
    assert validate_problem(problem).model_dump()["ok"] is True
    assert len(problem.shifts) >= 2
    assert len(problem.employees) >= 2
    assert len(response.questions) <= 1


@pytest.mark.asyncio
async def test_real_llm_headcount_only_creates_placeholder_employees():
    response = await run_assistant(
        _request("咖啡店有 8 名员工，两班，每班 2 人", base_template="chain_store"),
        _llm(),
    )
    assert response.draft is not None
    assert len(response.draft["employees"]) >= 8
    employee_ids = [employee["id"] for employee in response.draft["employees"]]
    assert all(employee_id.startswith("E") for employee_id in employee_ids), employee_ids
    assert any(
        keyword in assumption
        for assumption in response.assumptions
        for keyword in ("占位", "默认员工", "默认时薪")
    ), response.assumptions


@pytest.mark.asyncio
async def test_real_llm_multiturn_reduces_gaps():
    llm = _llm()
    first = await run_assistant(_request("帮我给门店排班"), llm)
    assert not first.ready
    assert first.questions, "first turn must ask at least one clarifying question"
    answer = first.questions[0].options[0] if first.questions[0].options else "每天两班，每班 2 人"
    messages = [
        ChatMessage(role="user", content="帮我给门店排班"),
        ChatMessage(role="assistant", content=first.reply),
        ChatMessage(role="user", content=answer),
    ]
    second = await run_assistant(
        AssistantRequest(messages=messages, draft=first.draft, base_template="chain_store"), llm
    )
    assert second.draft is not None
    assert second.ready or len(second.gaps) <= len(first.gaps)


@pytest.mark.asyncio
async def test_real_llm_edits_evening_demand():
    llm = _llm()
    first = await run_assistant(
        _request("连锁门店两班，早班 09:00-17:00、晚班 13:00-21:00，每班 2 人", base_template="chain_store"),
        llm,
    )
    assert first.draft is not None
    messages = [
        ChatMessage(role="user", content="连锁门店两班，每班 2 人"),
        ChatMessage(role="assistant", content=first.reply),
        ChatMessage(role="user", content="把晚班人数改成 3 人"),
    ]
    second = await run_assistant(
        AssistantRequest(messages=messages, draft=first.draft), llm
    )
    assert second.draft is not None
    matches = [
        shift
        for shift in second.draft["shifts"]
        if shift["id"] == "evening" or shift["start"] == "13:00"
    ]
    assert matches, second.draft["shifts"]
    evening = matches[0]
    weekday_demands = list((evening.get("demand_by_weekday") or {}).values())
    assert evening.get("demand") == 3 or (
        weekday_demands and all(demand == 3 for demand in weekday_demands)
    ), evening
