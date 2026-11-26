import re
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from ssa.common.errors import LlmParseError
from ssa.common.llm import LlmClient
from ssa.constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift
from ssa.constraints.dsl.registry import PARAM_MODELS

# LLM 经常把参数平铺在约束对象上（{"type":"rest_between_shifts","min":11}），这里做同义词归一。
_PARAM_ALIASES: dict[str, dict[str, str]] = {
    "rest_between_shifts": {"min": "min_hours", "hours": "min_hours", "rest_hours": "min_hours"},
    "max_weekly_hours": {"max": "hours", "max_hours": "hours", "weekly_hours": "hours"},
    "min_weekly_hours": {"min": "hours", "min_hours": "hours"},
    "max_consecutive_days": {"max": "max_days", "days": "max_days", "max_consecutive_days": "max_days"},
}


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


SYSTEM = """你是排班需求解析器。只输出 JSON 对象，结构固定为：
{"shifts": [...], "employees": [...], "constraints": [...], "notes": "..."}
规则：
1. 只输出需要修改的内容；不需要修改的班次/员工不要回显 id。若确实要改，shifts/employees 的元素必须是
   完整对象（含原 id 与全部必填字段）。
2. 所有参数放在 params 内，禁止平铺在约束对象上。常用参数：
   coverage → {}；rest_between_shifts → {"min_hours": 11}；
   max_weekly_hours / min_weekly_hours → {"hours": 40}；max_consecutive_days → {"max_days": 5}；
   fairness → {"metric": "night_shift_variance"}；preference_satisfaction → {"penalty_per_violation": 1.0}；
   required_day_off → {"days": [0, 6]}（0=周一）。
3. 用户说“尽量/最好/希望/优先/公平/平均”→ level=soft 并给 weight（1-10）；
   用户说“必须/不能/至少/最多/严禁”→ level=hard。
4. constraints 只能使用已有类型：coverage, rest_between_shifts, max_weekly_hours, min_weekly_hours,
   max_consecutive_days, max_one_shift_per_day, skill_match, fairness, preference_satisfaction, required_day_off。
5. 不要编造员工 id 或班次 id；只能引用输入中已存在的。
"""

HARD_WORDS = ("必须", "不能", "至少", "最多", "严禁", "不得", "一定要")
SOFT_WORDS = ("尽量", "最好", "希望", "优先", "公平", "平均", "均衡")
SOFT_TYPES = {"fairness", "preference_satisfaction"}

E = TypeVar("E", Shift, Employee)


def _normalize_levels(constraints: list[Constraint] | list[ConstraintDraft], text: str) -> None:
    """按用户措辞强制校正约束的硬/软级别与默认权重。"""
    has_hard = any(w in text for w in HARD_WORDS)
    has_soft = any(w in text for w in SOFT_WORDS)
    for c in constraints:
        if c.type in SOFT_TYPES:
            c.level = "soft"
            if c.weight <= 1:
                c.weight = 5.0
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
    if dropped:
        clarifications.append(f"已忽略不支持的约束类型：{', '.join(sorted(set(dropped)))}")
    if not constraints:
        constraints = base.constraints
    problem = base.model_copy(update={"shifts": shifts, "employees": employees, "constraints": constraints})
    return problem, clarifications


async def parse_requirement(text: str, base: ScheduleProblem, llm: LlmClient) -> ParseOutcome:
    prompt = f"已有班次：{[s.id for s in base.shifts]}\n已有员工：{[e.id for e in base.employees]}\n用户需求：{text}"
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
    )
