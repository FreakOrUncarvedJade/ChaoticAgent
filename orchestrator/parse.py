import re
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from common.errors import LlmParseError
from common.llm import LlmClient
from common.prompts import load_prompt
from constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift
from constraints.dsl.registry import PARAM_MODELS

_PARSE_SYSTEM = load_prompt("parse_requirement.system")
_PARSE_USER = load_prompt("parse_requirement.user")

# LLM 经常把参数平铺在约束对象上（{"type":"rest_between_shifts","min":11}），这里做同义词归一。
_PARAM_ALIASES: dict[str, dict[str, str]] = {
    "rest_between_shifts": {"min": "min_hours", "hours": "min_hours", "rest_hours": "min_hours"},
    "max_weekly_hours": {"max": "hours", "max_hours": "hours", "weekly_hours": "hours"},
    "min_weekly_hours": {"min": "hours", "min_hours": "hours"},
    "max_consecutive_days": {"max": "max_days", "days": "max_days", "max_consecutive_days": "max_days"},
}


_COVERAGE_SHIFT_WORDS: tuple[tuple[str, str], ...] = (
    ("早班", "morning"),
    ("中班", "evening"),
    ("晚班", "evening"),
    ("夜班", "night"),
)


def _coverage_params(raw: dict[str, Any]) -> dict[str, Any]:
    """把 LLM 常见的 {"shift": "morning", "min": 4} 收敛为 {"min_by_shift": {...}}。"""
    out = dict(raw)
    minimums = out.pop("min_by_shift", None)
    minimums = dict(minimums) if isinstance(minimums, dict) else {}
    shift = out.pop("shift", out.pop("shift_id", None))
    count = out.pop("min", out.pop("headcount", out.pop("min_staff", None)))
    if isinstance(shift, str) and isinstance(count, (int, float)) and count > 0:
        minimums[shift] = int(count)
    cleaned = {str(k): int(v) for k, v in minimums.items() if isinstance(v, (int, float)) and int(v) > 0}
    if cleaned:
        out["min_by_shift"] = cleaned
    return out


class ConstraintDraft(BaseModel):
    """宽松的约束草案：允许参数平铺，落地时再收敛进 params 并过滤未知字段。"""

    model_config = ConfigDict(extra="allow")

    type: str
    level: Literal["hard", "soft"] = "hard"
    weight: float = 1.0
    params: dict[str, Any] = Field(default_factory=dict)

    def to_constraint(self) -> Constraint | None:
        model = PARAM_MODELS.get(self.type)
        if model is None:
            return None
        aliases = _PARAM_ALIASES.get(self.type, {})
        merged: dict[str, Any] = {}
        for key, value in {**self.params, **(self.model_extra or {})}.items():
            if key in {"type", "level", "weight", "params"}:
                continue
            merged[aliases.get(key, key)] = value
        if self.type == "coverage":
            merged = _coverage_params(merged)
        allowed = set(model.model_fields)
        return Constraint(
            type=self.type,
            level=self.level,
            weight=self.weight,
            params={k: v for k, v in merged.items() if k in allowed},
        )


class ParsePatch(BaseModel):
    # LLM 可能回显已有 id 而不是完整对象，字符串项视为“不修改”，在 apply_patch 中跳过。
    shifts: list[Shift | str] | None = None
    employees: list[Employee | str] | None = None
    constraints: list[ConstraintDraft] = Field(default_factory=list)
    notes: str = ""


class ParseOutcome(BaseModel):
    problem: ScheduleProblem
    clarifications: list[str] = Field(default_factory=list)
    confidence: float = 0.6
    notes: str = ""
    prompt_version: str = ""


SYSTEM = _PARSE_SYSTEM.text  # 兼容既有引用；事实源见 common/prompts/parse_requirement.system.md

HARD_WORDS = ("必须", "不能", "至少", "最多", "严禁", "不得", "一定要", "只能", "仅限", "只排", "只安排")
SOFT_WORDS = ("尽量", "最好", "希望", "优先", "公平", "平均", "均衡")
SOFT_TYPES = {"fairness", "preference_satisfaction"}

E = TypeVar("E", Shift, Employee)


def _normalize_levels(constraints: list[Constraint] | list[ConstraintDraft], text: str) -> None:
    """按用户措辞强制校正约束的硬/软级别与默认权重。"""
    has_hard = any(w in text for w in HARD_WORDS)
    has_soft = any(w in text for w in SOFT_WORDS)
    soft_coverage = re.search(r"(尽量|最好|希望)[^。；\n]{0,8}覆盖", text) is not None
    for c in constraints:
        if c.type in SOFT_TYPES:
            c.level = "soft"
            if c.weight <= 1:
                c.weight = 5.0
        elif c.type == "coverage":
            # 覆盖是服务水平底线：只说“都要有人/都要覆盖”时必须是硬约束，
            # 否则求解会以“零排班”作为最优解；只有原文明确“尽量覆盖”才降级为软。
            if soft_coverage:
                c.level = "soft"
                if c.weight <= 1:
                    c.weight = 5.0
            else:
                c.level = "hard"
        elif has_hard and not has_soft:
            c.level = "hard"
        elif has_soft and not has_hard:
            c.level = "soft"
            if c.weight <= 1:
                c.weight = 5.0


def _merge_entity(base_entity: E, patch_entity: E) -> E:
    """按字段合并：patch 中显式给出的字段覆盖 base，未给出的保留 base 原值。"""
    merged = {**base_entity.model_dump(), **patch_entity.model_dump(exclude_unset=True)}
    return type(base_entity).model_validate(merged)


def _draft(c: Constraint) -> ConstraintDraft:
    return ConstraintDraft(type=c.type, level=c.level, weight=c.weight, params=dict(c.params))


def rule_based_patch(text: str, base: ScheduleProblem) -> ParsePatch:
    constraints: list[ConstraintDraft] = []
    valid_shift_ids = {s.id for s in base.shifts}
    headcount: dict[str, int] = {}
    for word, shift_id in _COVERAGE_SHIFT_WORDS:
        if shift_id not in valid_shift_ids:
            continue
        pattern = rf"{word}[^，。；]{{0,6}}?(?:至少|不少于|最少|需要)\s*(\d+)\s*人"
        for match in re.finditer(pattern, text):
            headcount[shift_id] = max(headcount.get(shift_id, 0), int(match.group(1)))
    if headcount:
        constraints.append(ConstraintDraft(type="coverage", level="hard", params={"min_by_shift": headcount}))
    if "休息" in text:
        match = re.search(r"(\d+)\s*(?:个)?小时", text)
        hours = float(match.group(1)) if match else 11.0
        constraints.append(
            ConstraintDraft(type="rest_between_shifts", level="hard", params={"min_hours": hours})
        )
    if "平均" in text or "公平" in text or "均衡" in text:
        constraints.append(
            ConstraintDraft(
                type="fairness", level="soft", weight=5, params={"metric": "night_shift_variance"}
            )
        )
    if "工时" in text and re.search(r"(\d+)\s*(?:小时|h)", text):
        match = re.search(r"(\d+)\s*(?:小时|h)", text)
        constraints.append(
            ConstraintDraft(type="max_weekly_hours", level="hard", params={"hours": float(match.group(1))})
        )
    if not constraints:
        # 必须深拷贝：下面是就地改 level，直接引用模板对象会污染 lru_cache 里的模板
        constraints = [_draft(c) for c in base.constraints if c.type in {"coverage", "rest_between_shifts"}]
    _normalize_levels(constraints, text)
    levels = [c.level for c in constraints]
    return ParsePatch(constraints=constraints, notes=f"规则兜底解析（{','.join(levels)}）")


def _prune_coverage_shifts(
    constraints: list[Constraint], valid_shift_ids: set[str]
) -> tuple[list[Constraint], list[str]]:
    pruned: list[Constraint] = []
    unknown: list[str] = []
    for c in constraints:
        minimums = (c.params.get("min_by_shift") or {}) if c.type == "coverage" else {}
        if minimums:
            kept = {k: v for k, v in minimums.items() if k in valid_shift_ids}
            unknown.extend(k for k in minimums if k not in valid_shift_ids)
            c = c.model_copy(update={"params": {**c.params, "min_by_shift": kept}})
        pruned.append(c)
    return pruned, unknown


def _materialize_constraints(drafts: list[ConstraintDraft]) -> tuple[list[Constraint], list[str]]:
    constraints: list[Constraint] = []
    dropped: list[str] = []
    for draft in drafts:
        constraint = draft.to_constraint()
        if constraint is None:
            dropped.append(draft.type)
        else:
            constraints.append(constraint)
    return constraints, dropped


def _has_positive_shift_demand(problem: ScheduleProblem) -> bool:
    return any(problem.demand_for(shift, day) > 0 for shift in problem.shifts for day in problem.dates())


def _drop_noop_shift_coverage(constraints: list[Constraint], base: ScheduleProblem) -> list[Constraint]:
    """有 interval coverage 且模板班次需求全为 0 时，丢弃模型回显的空 shift_demand 覆盖。

    这类覆盖不携带任何人头信息，但求解器会把 demand<=0 的班次人数压到 0，
    与时间片覆盖互斥（NSPLib 真实会话已复现：空的 shift_demand 覆盖导致整体不可行）。
    """
    has_interval = any(
        c.type == "coverage" and c.params.get("source") == "interval_demand" for c in constraints
    )
    if not has_interval or _has_positive_shift_demand(base):
        return constraints
    return [
        c
        for c in constraints
        if not (
            c.type == "coverage"
            and c.params.get("source", "shift_demand") == "shift_demand"
            and not c.params.get("min_by_shift")
        )
    ]


def apply_patch(base: ScheduleProblem, patch: ParsePatch) -> tuple[ScheduleProblem, list[str]]:
    """把 LLM 草案合并进基线场景。

    班次与员工均按 id 合并：以 base 为底，patch 中已存在的 id 按字段覆盖原值，未知 id 丢弃并生成澄清；
    patch 中为空或不存在的列表不会清空 base。约束整体替换。返回 (合并结果, 澄清问题列表)。
    """
    clarifications: list[str] = []
    shifts = base.shifts
    valid_shift_ids = {s.id for s in base.shifts}
    for shift in patch.shifts or []:
        if isinstance(shift, str):
            continue
        if shift.id not in valid_shift_ids:
            clarifications.append(
                f"需求里提到的班次 {shift.id} 不存在，已忽略；可用班次：{sorted(valid_shift_ids)}"
            )
    if patch.shifts:
        shifts_by_id = {s.id: s for s in base.shifts}
        for shift in patch.shifts:
            if isinstance(shift, str):
                continue
            if shift.id in valid_shift_ids:
                shifts_by_id[shift.id] = _merge_entity(shifts_by_id[shift.id], shift)
        shifts = list(shifts_by_id.values())

    employees = base.employees
    if patch.employees:
        employees_by_id = {e.id: e for e in base.employees}
        for emp in patch.employees:
            if isinstance(emp, str):
                continue
            if emp.id not in employees_by_id:
                clarifications.append(f"需求里提到的员工 {emp.id} 不在人员名单，已忽略")
                continue
            employees_by_id[emp.id] = _merge_entity(employees_by_id[emp.id], emp)
        employees = list(employees_by_id.values())

    constraints, dropped = _materialize_constraints(patch.constraints)
    constraints, unknown_shifts = _prune_coverage_shifts(constraints, valid_shift_ids)
    if dropped:
        clarifications.append(f"已忽略不支持的约束类型：{', '.join(sorted(set(dropped)))}")
    if unknown_shifts:
        clarifications.append(
            f"需求里提到的班次 {', '.join(sorted(set(unknown_shifts)))} 不存在，已忽略其人数要求"
        )
    if not constraints:
        constraints = base.constraints
    else:
        constraints = _merge_constraints(constraints, base.constraints)
    constraints = _drop_noop_shift_coverage(constraints, base)
    constraints = _scale_weekly_hours(constraints, base)
    problem = base.model_copy(update={"shifts": shifts, "employees": employees, "constraints": constraints})
    return problem, clarifications


_HOUR_TYPES = {"max_weekly_hours", "min_weekly_hours"}


def _scale_weekly_hours(constraints: list[Constraint], problem: ScheduleProblem) -> list[Constraint]:
    """DSL 的工时上下限按整个 horizon 累计，而用户的“每周 N 小时”按自然周表述。

    horizon 超过一周时按周数折算（近似为 whole-horizon 预算），避免 4 周排班把 40 小时
    当成整段上限导致必然不可行；一周以内保持原值，不改变既有模板行为。
    """
    weeks = problem.horizon.days / 7
    if weeks <= 1:
        return constraints
    out: list[Constraint] = []
    for c in constraints:
        if c.type in _HOUR_TYPES:
            hours = round(float(c.params["hours"]) * weeks, 2)
            c = c.model_copy(update={"params": {**c.params, "hours": hours}})
        out.append(c)
    return out


def _merge_constraints(patched: list, base: list) -> list:
    """约束按类型合并：patch 里出现的类型整体替换，未出现的沿用基线。

    与提示词“只输出需要修改的内容”一致：用户没提的模板软目标（公平/偏好/最低工时）必须保留，
    否则真实链路里每轮解析都会把模板策略清空。需求曲线注入的区间覆盖是系统输入，始终保留。
    """
    patched_types = {c.type for c in patched}
    injected = [c for c in base if c.type == "coverage" and c.params.get("source") == "interval_demand"]
    kept = [
        c
        for c in base
        if c.type not in patched_types
        and not (c.type == "coverage" and c.params.get("source") == "interval_demand")
    ]
    return [*kept, *patched, *injected]


def _dimension_context(problem: ScheduleProblem) -> tuple[str, str]:
    """把班次维度要求与员工维度属性压成提示词可读的一行摘要。"""
    shift_requirements = (
        "；".join(
            f"{shift.id}: " + ", ".join(f"{key}={value}" for key, value in shift.requirements.items())
            for shift in problem.shifts
            if shift.requirements
        )
        or "无"
    )
    employee_attributes = (
        "；".join(
            f"{employee.id}: "
            + ", ".join(f"{key}={value}" for key, value in employee.attributes.items())
            for employee in problem.employees
            if employee.attributes
        )
        or "无"
    )
    return shift_requirements, employee_attributes


async def parse_requirement(text: str, base: ScheduleProblem, llm: LlmClient) -> ParseOutcome:
    shift_requirements, employee_attributes = _dimension_context(base)
    prompt = _PARSE_USER.text.format(
        shift_ids=[s.id for s in base.shifts],
        employee_ids=[e.id for e in base.employees],
        shift_requirements=shift_requirements,
        employee_attributes=employee_attributes,
        requirement=text,
    )
    fallback_used = False
    try:
        patch = await llm.complete_json(system=SYSTEM, user=prompt, schema=ParsePatch)
        patched = patch
        confidence = 0.75
    except (LlmParseError, PydanticValidationError):
        patched = rule_based_patch(text, base)
        confidence = 0.45
        fallback_used = True
    if not patched.constraints and patched.shifts is None and patched.employees is None:
        patched = rule_based_patch(text, base)
        confidence = 0.4
        fallback_used = True

    _normalize_levels(patched.constraints, text)
    problem, clarifications = apply_patch(base, patched)
    if fallback_used:
        clarifications.append("模型解析结果为空或不可用，已按规则生成约束草案")
    headcount_text = re.sub(r"(?:每班|至少|最多|不少于|需要)\s*\d+\s*人", "", text)
    if re.search(r"\d+\s*人", headcount_text) and "人员" not in patched.notes:
        clarifications.append("需求中的“人数”已按现有人员名单处理，如需增减人员请先在场景中调整")
    if not any(c.type == "coverage" for c in problem.constraints):
        clarifications.append("未识别到覆盖约束，已默认按模板的覆盖要求执行")
        problem = problem.model_copy(
            update={"constraints": [*problem.constraints, Constraint(type="coverage", level="hard")]}
        )
    return ParseOutcome(
        problem=problem,
        clarifications=clarifications,
        confidence=confidence,
        notes=patched.notes,
        prompt_version=_PARSE_SYSTEM.version,
    )
