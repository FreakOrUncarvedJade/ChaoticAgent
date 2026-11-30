import json
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from common.errors import AssistantDraftError, AssistantUpstreamError, LlmError, ValidationError
from common.llm import LlmClient
from common.prompts import load_prompt
from constraints.dsl.models import ScheduleProblem
from constraints.dsl.registry import PARAM_MODELS
from constraints.dsl.templates import TEMPLATE_NAMES, load_template
from constraints.validators.semantics import validate_problem

_SYSTEM = load_prompt("template_assistant.system")
_MAX_QUESTIONS = 3
_MAX_QUESTION_ID = 40
_MAX_QUESTION_PROMPT = 200
_MAX_REPLY = 1000
_MAX_DRAFT_BYTES = 64 * 1024
_EMPTY_REPLY_FALLBACK = "请继续补充排班信息，我会据此生成模板。"


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AssistantRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)
    draft: dict | None = None
    base_template: str | None = None


class AssistantQuestion(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    prompt: str = Field(min_length=1, max_length=200)
    options: list[str] = Field(default_factory=list)
    allow_free_text: bool = True


class AssistantGap(BaseModel):
    field: str
    label: str
    blocking: bool


class AssistantTurn(BaseModel):
    """LLM 输出模型：字段尽量宽松，脏数据由服务端收敛，避免单条脏问题拖垮整轮。"""

    reply: str = ""
    questions: list[Any] = Field(default_factory=list)
    draft: dict | None = None
    assumptions: list[str] = Field(default_factory=list)


class AssistantResponse(BaseModel):
    reply: str
    questions: list[AssistantQuestion]
    draft: dict | None
    gaps: list[AssistantGap]
    assumptions: list[str]
    ready: bool
    validation: dict | None
    assistant_version: str


def _covers(employee, shift) -> bool:
    if set(shift.required_skills) - set(employee.skills):
        return False
    return all(employee.attributes.get(key) == value for key, value in shift.requirements.items())


def _capacity_stats(problem: ScheduleProblem, report: dict | None) -> tuple[float, float]:
    stats = (report or {}).get("stats")
    if not stats:
        stats = validate_problem(problem).model_dump(mode="json").get("stats") or {}
    return float(stats.get("total_demand_hours", 0)), float(stats.get("total_capacity_hours", 0))


def detect_gaps(problem: ScheduleProblem | None, report: dict | None = None) -> list[AssistantGap]:
    if problem is None:
        return [
            AssistantGap(field="horizon", label="排班周期", blocking=True),
            AssistantGap(field="shifts", label="班次", blocking=True),
            AssistantGap(field="employees", label="人员", blocking=True),
        ]
    gaps: list[AssistantGap] = []
    if problem.horizon.days < 1:
        gaps.append(AssistantGap(field="horizon", label="排班天数", blocking=True))
    if not problem.shifts:
        gaps.append(AssistantGap(field="shifts", label="班次", blocking=True))
    if not problem.employees:
        gaps.append(AssistantGap(field="employees", label="人员", blocking=True))
    for shift in problem.shifts:
        demand = sum(problem.demand_for(shift, day) for day in problem.dates())
        if demand <= 0:
            gaps.append(AssistantGap(field=f"demand:{shift.id}", label=f"班次 {shift.id} 需求人数", blocking=True))
        if problem.employees and not any(_covers(employee, shift) for employee in problem.employees):
            gaps.append(
                AssistantGap(field=f"coverage:{shift.id}", label=f"班次 {shift.id} 无人满足技能/维度", blocking=True)
            )
    demand_hours, capacity = _capacity_stats(problem, report)
    if problem.employees and demand_hours > capacity:
        gaps.append(AssistantGap(field="capacity", label="总工时超过人员容量", blocking=False))
    return gaps


def _draft_report(draft: dict | None) -> tuple[dict | None, ScheduleProblem | None]:
    if draft is None:
        return None, None
    if len(json.dumps(draft, ensure_ascii=False).encode("utf-8")) > _MAX_DRAFT_BYTES:
        raise AssistantDraftError("模板草稿超过 64KB，请精简后重试")
    try:
        problem = ScheduleProblem.model_validate(draft)
    except PydanticValidationError as exc:
        return (
            {
                "ok": False,
                "issues": [
                    {
                        "code": "invalid_schema",
                        "message": "模板结构不合法",
                        # include_context=False：自定义校验器会把 ValueError 放进 ctx，
                        # 直接 json.dumps 会抛 TypeError（表现为 500），这里必须保持可序列化。
                        "errors": exc.errors(include_url=False, include_context=False),
                    }
                ],
            },
            None,
        )
    report = validate_problem(problem).model_dump(mode="json")
    return report, problem


def _normalize_draft(draft: dict | None) -> dict | None:
    """收敛 LLM 输出中语义无歧义的写法，猜测性修复仍交给校验与 repair 提示。"""
    if not isinstance(draft, dict):
        return draft
    normalized = json.loads(json.dumps(draft))
    for key in ("shifts", "demand_intervals"):
        items = normalized.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            for field in ("start", "end"):
                value = item.get(field)
                if isinstance(value, str):
                    value = value.strip()
                    # ScheduleProblem 不接受 24:00；结束时间写 24:00 语义等于次日 00:00。
                    if field == "end" and value == "24:00":
                        value = "00:00"
                    item[field] = value
    return normalized


def _repair_hint() -> str:
    return (
        "修复要求（必须逐条满足）：\n"
        "- 时间用 HH:MM 且对齐 30 分钟网格（:00/:30）；跨天请把结束时间写 00:00；start 不能等于 end。\n"
        "- 班次字段只允许 id、start、end、demand、required_skills、requirements、demand_by_weekday；"
        "不要保留 required_staff 等多余字段（每班人数请写入 demand）。\n"
        f"- 约束对象只允许 type、level、weight、params 四个键；类型参数必须放进 params，"
        '例如 max_weekly_hours → {"hours": 40}、rest_between_shifts → {"min_hours": 11}、'
        'max_consecutive_days → {"max_days": 6}、required_day_off → {"days": [5, 6]}。\n'
        f"- 约束 type 只能取：{'、'.join(PARAM_MODELS)}。\n"
        "- 只修复校验错误，不要删除用户已明确提供的信息。"
    )


def _base_payload(request: AssistantRequest) -> dict | None:
    if request.base_template in TEMPLATE_NAMES:
        return load_template(request.base_template).model_dump(mode="json")
    return None


def _prompt(request: AssistantRequest, gaps: list[AssistantGap], report: dict | None) -> str:
    lines = ["对话记录："]
    for message in request.messages:
        lines.append(f"{message.role}: {message.content}")
    lines.append("")
    lines.append("当前草稿：")
    lines.append(json.dumps(request.draft, ensure_ascii=False) if request.draft else "无")
    reference = _base_payload(request)
    lines.append("")
    lines.append("基准模板：")
    lines.append(json.dumps(reference, ensure_ascii=False) if reference else "无")
    lines.append("")
    lines.append("已知缺口：")
    lines.append(json.dumps([gap.model_dump() for gap in gaps], ensure_ascii=False))
    lines.append("")
    lines.append("上一次校验问题：")
    lines.append(json.dumps(report, ensure_ascii=False) if report else "无")
    return "\n".join(lines)


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _limit_questions(questions: list[Any]) -> list[AssistantQuestion]:
    seen: set[str] = set()
    result: list[AssistantQuestion] = []
    for raw in questions:
        if not isinstance(raw, dict):
            continue
        key = _clean_text(raw.get("id"))[:_MAX_QUESTION_ID].lower()
        prompt = _clean_text(raw.get("prompt"))[:_MAX_QUESTION_PROMPT]
        if not key or not prompt or key in seen:
            continue
        seen.add(key)
        raw_options = raw.get("options")
        options = [
            option.strip()
            for option in (raw_options if isinstance(raw_options, list) else [])
            if isinstance(option, str) and option.strip()
        ][:4]
        result.append(
            AssistantQuestion(
                id=key,
                prompt=prompt,
                options=options,
                allow_free_text=bool(raw.get("allow_free_text", True)) or not options,
            )
        )
        if len(result) == _MAX_QUESTIONS:
            break
    return result


def _reply_text(turn: AssistantTurn) -> str:
    text = turn.reply.strip()[:_MAX_REPLY] if isinstance(turn.reply, str) else ""
    return text or _EMPTY_REPLY_FALLBACK


async def _complete_turn(llm: LlmClient, user: str, temperature: float) -> AssistantTurn:
    try:
        return await llm.complete_json(
            system=_SYSTEM.text, user=user, schema=AssistantTurn, temperature=temperature
        )
    except LlmError as exc:
        raise AssistantUpstreamError(
            "AI 助手暂时不可用，请稍后重试", details={"cause": exc.code}
        ) from exc


async def run_assistant(request: AssistantRequest, llm: LlmClient) -> AssistantResponse:
    if request.base_template is not None and request.base_template not in TEMPLATE_NAMES:
        raise ValidationError(
            f"未知基准模板：{request.base_template}",
            details={"base_template": request.base_template, "allowed": list(TEMPLATE_NAMES)},
        )
    report, problem = _draft_report(request.draft)
    if request.draft is not None and report is not None and not report["ok"] and problem is None:
        raise AssistantDraftError("模板草稿结构不合法", details=report)
    gaps = detect_gaps(problem, report)
    user = _prompt(request, gaps, report)
    turn = await _complete_turn(llm, user, 0.2)
    turn_draft = _normalize_draft(turn.draft)
    draft = turn_draft if turn_draft is not None else request.draft
    report, problem = _draft_report(draft)
    if turn_draft is not None and problem is None and report is not None:
        repair = (
            f"{user}\n\n你上一次的草稿：{json.dumps(turn_draft, ensure_ascii=False)}\n"
            f"你上一次的输出未通过校验，请修复后重新输出完整 JSON。\n"
            f"{_repair_hint()}\n"
            f"校验错误：{json.dumps(report, ensure_ascii=False)}"
        )
        turn = await _complete_turn(llm, repair, 0)
        draft = _normalize_draft(turn.draft) if turn.draft is not None else draft
        report, problem = _draft_report(draft)
        if draft is None or problem is None or report is None:
            raise AssistantDraftError("AI 生成的模板仍不合法，请改为手动编辑", details=report)
    gaps = detect_gaps(problem, report)
    ready = (
        problem is not None
        and report is not None
        and bool(report.get("ok"))
        and not any(gap.blocking for gap in gaps)
    )
    return AssistantResponse(
        reply=_reply_text(turn),
        questions=_limit_questions(turn.questions),
        draft=draft,
        gaps=gaps,
        assumptions=turn.assumptions,
        ready=ready,
        validation=report,
        assistant_version=_SYSTEM.version,
    )
