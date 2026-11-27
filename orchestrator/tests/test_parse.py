from common.llm import MockLlm
from common.prompts import load_prompt
from constraints.dsl.models import Constraint, DemandInterval, ScheduleProblem
from constraints.dsl.templates import load_template
from orchestrator.parse import parse_requirement


async def test_soft_wording_maps_to_soft_constraint():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {
                    "type": "fairness",
                    "level": "soft",
                    "weight": 8,
                    "params": {"metric": "night_shift_variance"},
                },
            ],
            "notes": "用户希望夜班尽量平均",
        }
    )
    outcome = await parse_requirement("夜班尽量平均一点，别总让同一个人上", base, llm)
    fairness = [c for c in outcome.problem.constraints if c.type == "fairness"]
    assert fairness and fairness[0].level == "soft"


async def test_hard_wording_maps_to_hard_constraint():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 12}},
                {"type": "coverage", "level": "hard"},
            ]
        }
    )
    outcome = await parse_requirement("每班至少 3 人，夜班后必须休息满 12 小时", base, llm)
    rest = next(c for c in outcome.problem.constraints if c.type == "rest_between_shifts")
    assert rest.level == "hard" and rest.params["min_hours"] == 12


async def test_headcount_maps_to_coverage_min_by_shift():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard", "shift": "morning", "min": 4}]})
    outcome = await parse_requirement("早班至少 4 人", base, llm)
    coverage = next(c for c in outcome.problem.constraints if c.type == "coverage")
    assert coverage.params["min_by_shift"] == {"morning": 4}


async def test_headcount_with_unknown_shift_is_dropped_with_clarification():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard", "shift": "dawn", "min": 4}]})
    outcome = await parse_requirement("黎明班至少 4 人", base, llm)
    coverage = next(c for c in outcome.problem.constraints if c.type == "coverage")
    assert coverage.params.get("min_by_shift", {}) == {}
    assert any("dawn" in c for c in outcome.clarifications)


async def test_requirement_without_headcount_leaves_min_by_shift_empty():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "fairness", "level": "soft", "weight": 5}]})
    outcome = await parse_requirement("夜班尽量平均", base, llm)
    # 未提人数时允许出现空字典（模型默认值），但绝不能带上任何班次人数
    assert all(not c.params.get("min_by_shift") for c in outcome.problem.constraints if c.type == "coverage")


async def test_redundant_shift_coverage_does_not_disable_interval_coverage():
    """外部导入场景只有时间片需求；模型回一个空的 shift_demand 覆盖不应把排班清零。"""
    base = ScheduleProblem.model_validate(
        {
            "template": "nsp",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [{"id": "S1", "start": "07:00", "end": "15:00", "demand": 0}],
            "employees": [{"id": "N1"}],
            "constraints": [
                {"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}},
                {"type": "rest_between_shifts", "level": "hard"},
            ],
            "demand_intervals": [
                {"date": "2026-12-07", "start": "07:00", "end": "15:00", "agents_required": 1}
            ],
        }
    )
    llm = MockLlm(
        {
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
            ]
        }
    )
    outcome = await parse_requirement("每天班次都要满足给定人数，班间至少休息 11 小时", base, llm)
    coverages = [c for c in outcome.problem.constraints if c.type == "coverage"]
    assert len(coverages) == 1
    assert coverages[0].params["source"] == "interval_demand"


async def test_outcome_carries_prompt_version():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}]})
    outcome = await parse_requirement("早班至少 3 人", base, llm)
    assert outcome.prompt_version == load_prompt("parse_requirement.system").version


async def test_flat_params_and_id_echo_do_not_trigger_rule_fallback():
    """真实模型常回显班次 id 并把参数平铺，必须仍按 LLM 结果（confidence 0.75）落地。"""
    base = load_template("call_center")
    llm = MockLlm(
        {
            "shifts": ["morning", "evening"],
            "employees": ["E01"],
            "constraints": [
                {"type": "coverage", "level": "hard", "shift": "morning", "min": 4},
                {"type": "max_weekly_hours", "level": "hard", "max": 40},
                {"type": "rest_between_shifts", "level": "hard", "min": 11},
            ],
            "notes": "真实模型返回形状",
        }
    )
    outcome = await parse_requirement(
        "工作日早班至少 4 人，每名员工每周不超过 40 小时，班间至少休息 11 小时", base, llm
    )
    assert outcome.confidence == 0.75
    assert len(outcome.problem.shifts) == len(base.shifts)
    rest = next(c for c in outcome.problem.constraints if c.type == "rest_between_shifts")
    hours = next(c for c in outcome.problem.constraints if c.type == "max_weekly_hours")
    assert rest.params["min_hours"] == 11
    assert hours.params["hours"] == 40
    assert not any("规则" in c for c in outcome.clarifications)


async def test_unknown_constraint_type_is_dropped_with_clarification():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "no_such_rule", "level": "hard"}]})
    outcome = await parse_requirement("随便排", base, llm)
    assert outcome.confidence == 0.75
    assert all(c.type != "no_such_rule" for c in outcome.problem.constraints)
    assert any("不支持的约束类型" in c for c in outcome.clarifications)


async def test_unknown_shift_reference_produces_clarification():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "shifts": [{"id": "no_such_shift", "start": "08:00", "end": "16:00", "demand": 1}],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )
    outcome = await parse_requirement("加一个不存在的班次", base, llm)
    assert any("no_such_shift" in c for c in outcome.clarifications)


async def test_employee_count_hint_does_not_create_employees_but_warns():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}], "notes": "用户说 20 人"})
    outcome = await parse_requirement("下周 20 人", base, llm)
    assert len(outcome.problem.employees) == len(base.employees)
    assert any("人员" in c for c in outcome.clarifications)


async def test_mock_default_falls_back_to_rules():
    base = load_template("call_center")
    outcome = await parse_requirement("夜班必须至少两个人，休息至少 11 小时", base, MockLlm({"note": "mock"}))
    types = {c.type for c in outcome.problem.constraints}
    assert "rest_between_shifts" in types
    assert outcome.problem.constraints[0].level in {"hard", "soft"}


async def test_patch_employee_overrides_only_named_employee():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "employees": [{"id": "E01", "hourly_cost": 30}],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )
    outcome = await parse_requirement("把 E01 的时薪调到 30", base, llm)
    employees = {e.id: e for e in outcome.problem.employees}
    assert len(outcome.problem.employees) == len(base.employees)
    assert employees["E01"].hourly_cost == 30
    assert "E02" in employees


async def test_empty_shift_list_keeps_base():
    base = load_template("call_center")
    llm = MockLlm({"shifts": [], "constraints": [{"type": "coverage", "level": "hard"}]})
    outcome = await parse_requirement("保持现有班次", base, llm)
    assert {s.id for s in outcome.problem.shifts} == {s.id for s in base.shifts}


async def test_soft_wording_forces_soft_even_if_llm_says_hard():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {
                    "type": "fairness",
                    "level": "hard",
                    "weight": 1,
                    "params": {"metric": "night_shift_variance"},
                },
            ]
        }
    )
    outcome = await parse_requirement("夜班尽量平均", base, llm)
    fairness = next(c for c in outcome.problem.constraints if c.type == "fairness")
    assert fairness.level == "soft"
    assert fairness.weight > 1


async def test_rule_fallback_honors_soft_wording():
    base = load_template("call_center")
    outcome = await parse_requirement("希望夜班后休息 11 小时", base, MockLlm({"note": "mock"}))
    rest = next(c for c in outcome.problem.constraints if c.type == "rest_between_shifts")
    assert rest.level == "soft"
    assert rest.params["min_hours"] == 11


async def test_partial_employee_patch_preserves_other_fields():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "employees": [{"id": "E01", "hourly_cost": 30}],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )
    outcome = await parse_requirement("把 E01 的时薪调到 30", base, llm)
    base_e01 = next(e for e in base.employees if e.id == "E01")
    employees = {e.id: e for e in outcome.problem.employees}
    assert employees["E01"].hourly_cost == 30
    assert employees["E01"].skills == base_e01.skills
    assert len(outcome.problem.employees) == len(base.employees)


async def test_coverage_phrase_does_not_trigger_headcount_warning():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}]})
    outcome = await parse_requirement("每班至少 3 人", base, llm)
    assert not any("人员" in c for c in outcome.clarifications)


async def test_demand_curve_interval_coverage_survives_parse():
    """需求曲线注入的区间覆盖不能被需求 patch 挤掉，否则真实链路里曲线静默失效。"""
    base = load_template("call_center")
    with_curve = base.model_copy(
        update={
            "demand_intervals": [DemandInterval(weekday=0, start="08:00", end="08:30", agents_required=3)],
            "constraints": [
                *base.constraints,
                Constraint(type="coverage", level="hard", params={"source": "interval_demand"}),
            ],
        }
    )
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard", "shift": "morning", "min": 4}]})
    outcome = await parse_requirement("早班至少 4 人", with_curve, llm)
    coverages = [c for c in outcome.problem.constraints if c.type == "coverage"]
    assert any(c.params.get("source") == "interval_demand" for c in coverages)
    assert any(c.params.get("min_by_shift") == {"morning": 4} for c in coverages)


async def test_unspecified_constraint_types_keep_template_defaults():
    """用户没提的约束类型沿用模板：模板的软公平/偏好不能被一次解析清空。"""
    base = load_template("call_center")
    base_soft = {c.type for c in base.constraints if c.level == "soft"}
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard", "shift": "morning", "min": 4}]})
    outcome = await parse_requirement("早班至少 4 人", base, llm)
    kept_soft = {c.type for c in outcome.problem.constraints if c.level == "soft"}
    assert base_soft <= kept_soft
    # 提到过的类型仍以 patch 为准（不叠加出重复 coverage）
    assert sum(1 for c in outcome.problem.constraints if c.type == "coverage") == 1


async def test_coverage_stays_hard_without_explicit_soft_wording():
    """“早晚班都要覆盖”这类说法不能把覆盖降级为软约束，否则求解会给出零排班。"""
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "coverage", "level": "soft", "weight": 3},
                {"type": "fairness", "level": "soft", "weight": 5},
            ]
        }
    )
    outcome = await parse_requirement("早班和晚班都要覆盖，夜班尽量平均", base, llm)
    coverage = next(c for c in outcome.problem.constraints if c.type == "coverage")
    assert coverage.level == "hard"


async def test_coverage_soft_only_with_explicit_soft_wording():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard", "weight": 1}]})
    outcome = await parse_requirement("班次尽量覆盖就行，人手不够可以少排", base, llm)
    coverage = next(c for c in outcome.problem.constraints if c.type == "coverage")
    assert coverage.level == "soft" and coverage.weight >= 5


async def test_weekly_hours_scale_to_multi_week_horizon():
    template = load_template("call_center")
    base = template.model_copy(update={"horizon": template.horizon.model_copy(update={"days": 28})})
    llm = MockLlm({"constraints": [{"type": "max_weekly_hours", "level": "hard", "max": 40}]})
    outcome = await parse_requirement("每人每周最多 40 小时", base, llm)
    hours = next(c for c in outcome.problem.constraints if c.type == "max_weekly_hours")
    assert hours.params["hours"] == 160


async def test_weekly_hours_unchanged_within_one_week():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "max_weekly_hours", "level": "hard", "max": 40}]})
    outcome = await parse_requirement("每人每周最多 40 小时", base, llm)
    hours = next(c for c in outcome.problem.constraints if c.type == "max_weekly_hours")
    assert hours.params["hours"] == 40


async def test_prompt_includes_dimension_key_values():
    base = load_template("call_center")
    base = base.model_copy(
        update={
            "shifts": [
                shift.model_copy(update={"requirements": {"门店": "A"}})
                if shift.id == "morning"
                else shift
                for shift in base.shifts
            ],
            "employees": [
                employee.model_copy(update={"attributes": {"门店": "A"}})
                if employee.id == "E01"
                else employee
                for employee in base.employees
            ],
        }
    )
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}]})
    await parse_requirement("只排门店 A 的人", base, llm)
    system, user = llm.calls[0]
    assert "attribute_match" in system
    assert "班次维度要求：morning: 门店=A" in user
    assert "员工维度属性：E01: 门店=A" in user


async def test_prompt_marks_missing_dimensions_as_none():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}]})
    await parse_requirement("正常排班", base, llm)
    user = llm.calls[0][1]
    assert "班次维度要求：无" in user
    assert "员工维度属性：无" in user


async def test_attribute_match_constraint_from_llm_is_kept():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "attribute_match", "level": "hard", "params": {}},
            ]
        }
    )
    outcome = await parse_requirement("只安排门店 A 的人", base, llm)
    attribute = next(c for c in outcome.problem.constraints if c.type == "attribute_match")
    assert attribute.level == "hard"


async def test_attribute_match_soft_wording_becomes_soft():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "attribute_match", "level": "hard", "params": {}, "weight": 1},
            ]
        }
    )
    outcome = await parse_requirement("尽量安排门店 A 的人", base, llm)
    attribute = next(c for c in outcome.problem.constraints if c.type == "attribute_match")
    assert attribute.level == "soft"
    assert attribute.weight >= 5


async def test_mixed_wording_keeps_hard_attribute_constraint():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "attribute_match", "level": "hard", "params": {}},
                {"type": "fairness", "level": "soft", "weight": 6, "params": {"metric": "night_shift_variance"}},
            ]
        }
    )
    outcome = await parse_requirement("早班只能安排门店 A 的员工；夜班尽量平均", base, llm)
    attribute = next(c for c in outcome.problem.constraints if c.type == "attribute_match")
    fairness = next(c for c in outcome.problem.constraints if c.type == "fairness")
    assert attribute.level == "hard"
    assert fairness.level == "soft"
