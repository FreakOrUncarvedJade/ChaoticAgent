"""INRC-II（Nurse Rostering Competition 2016）实例导入器。

数据由三部分组成（``testdatasets_xml.zip``）：

- ``Sc-<name>.xml``：场景——周数、技能、班次类型（只有连续班次上下限，没有起止时间）、
  禁止的班次继任、合同、护士（合同 + 技能）；
- ``WD-<name>-<week>.xml``：每周需求（按 班次类型 × 技能 × 星期 给 Minimum/Optimal）
  与休班请求（护士 × 班次类型或 Any × 星期）；
- ``H0-<name>-0.xml``：规划周期开始时的历史（连续工作日、连续休息日、上次班次等）。

映射约定：

- 班次类型没有时间，按常见班型映射到 30 分钟网格：Early 07:00-15:00、Day 08:00-16:00、
  Late 15:00-23:00、Night 23:00-07:00；Night 跨零点，拆成当天 23:00-24:00 与次日
  00:00-07:00 两段。
- 需求是“班次类型 × 技能”的二维要求，因此每个 (班次类型, 技能) 克隆成一个班次，
  ``required_skills=[技能]``；需求区间带 ``skill``，只统计资质包含该技能的班次（H4）。
- Minimum → ``DemandInterval.agents_required``（硬覆盖 H2）；Optimal → ``optimal_agents``，
  由 ``optimal_coverage`` 软约束计缺口（S1，权重 30）。Optimal 不限制超员，因此不用 max_agents。
- 合同条款全部走软约束：总班次数上下限（S6，20）、连续工作日上下限（S2，30）、
  连续休息日上下限（S3，30）、连续同班次上下限（S2，15）、完整周末（S5，30）、
  工作周末上限（S7，30）。历史中的连续天数通过 ``prior_runs`` / ``history`` 传入。
- 休班请求：Any → ``avoid_dates``；具体班次 → ``avoid_date_shifts``；由
  ``preference_satisfaction`` 软约束计罚（S4，10）。
- 禁止继任展开到克隆班次 id，作为 ``forbidden_successions`` 硬约束（H3）；
  History 中“最后一天的班次”合成为前一天的 ``PriorAssignment``，用于边界判断。
"""

import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from constraints.dsl.models import (
    Constraint,
    DateShift,
    DemandInterval,
    Employee,
    Horizon,
    Preferences,
    PriorAssignment,
    ScheduleProblem,
    Shift,
)

WEEKDAYS: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
SHIFT_TIMES: dict[str, tuple[str, str]] = {
    "Early": ("07:00", "15:00"),
    "Day": ("08:00", "16:00"),
    "Late": ("15:00", "23:00"),
    "Night": ("23:00", "07:00"),
}
# 软约束权重（与 INRC-II 官方目标一致）
W_OPTIMAL = 30
W_ASSIGNMENTS = 20
W_CONSECUTIVE_WORK = 30
W_CONSECUTIVE_SAME = 15
W_DAYS_OFF = 30
W_REQUEST = 10
W_WEEKEND = 30
MAX_HORIZON_HOURS = 1344.0


@dataclass(frozen=True)
class ShiftTypeSpec:
    id: str
    consec_min: int
    consec_max: int


@dataclass(frozen=True)
class ContractSpec:
    id: str
    assign_min: int
    assign_max: int
    work_min: int
    work_max: int
    off_min: int
    off_max: int
    max_weekends: int
    complete_weekends: bool


@dataclass(frozen=True)
class NurseSpec:
    id: str
    contract: str
    skills: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    name: str
    weeks: int
    skills: tuple[str, ...]
    shift_types: tuple[ShiftTypeSpec, ...]
    forbidden: dict[str, tuple[str, ...]]
    contracts: dict[str, ContractSpec]
    nurses: tuple[NurseSpec, ...]


@dataclass(frozen=True)
class Requirement:
    shift_type: str
    skill: str
    weekday: int
    minimum: int
    optimal: int


@dataclass(frozen=True)
class OffRequest:
    nurse: str
    shift_type: str | None  # None 表示 Any
    weekday: int


@dataclass(frozen=True)
class WeekData:
    week: int
    requirements: tuple[Requirement, ...]
    requests: tuple[OffRequest, ...]


@dataclass(frozen=True)
class NurseHistory:
    nurse: str
    assignments: int
    working_weekends: int
    last_shift_type: str | None
    consecutive_assignments: int
    consecutive_working_days: int
    consecutive_days_off: int


@dataclass(frozen=True)
class Inrc2Instance:
    scenario: Scenario
    weeks: tuple[WeekData, ...]
    history: dict[str, NurseHistory] = field(default_factory=dict)


def _required_text(node: ET.Element, path: str) -> str:
    text = node.findtext(path)
    if text is None or not text.strip():
        raise ValueError(f"INRC-II XML 缺少字段 {path}")
    return text.strip()


def _required_int(node: ET.Element, path: str) -> int:
    try:
        return int(_required_text(node, path))
    except ValueError as exc:
        raise ValueError(f"INRC-II 字段 {path} 必须是整数") from exc


def _band(node: ET.Element | None, path: str) -> tuple[int, int]:
    if node is None:
        return 0, 0
    band = node.find(path)
    if band is None:
        return 0, 0
    return int(band.findtext("Minimum", "0")), int(band.findtext("Maximum", "0"))


def parse_scenario(text: str) -> Scenario:
    root = ET.fromstring(text)
    name = root.get("Id")
    if not name:
        raise ValueError("INRC-II Scenario 缺少 Id 属性")
    weeks = _required_int(root, "NumberOfWeeks")
    skills = tuple(node.text.strip() for node in root.findall("Skills/Skill") if node.text)
    if not skills:
        raise ValueError(f"INRC-II 场景 {name} 没有技能定义")

    shift_types: list[ShiftTypeSpec] = []
    for node in root.findall("ShiftTypes/ShiftType"):
        shift_id = node.get("Id")
        if shift_id not in SHIFT_TIMES:
            raise ValueError(f"不支持的班次类型：{shift_id}")
        consec_min, consec_max = _band(node, "NumberOfConsecutiveAssignments")
        shift_types.append(ShiftTypeSpec(shift_id, consec_min, consec_max))
    if not shift_types:
        raise ValueError(f"INRC-II 场景 {name} 没有班次类型")

    forbidden: dict[str, tuple[str, ...]] = {}
    for node in root.findall("ForbiddenShiftTypeSuccessions/ShiftTypeSuccession"):
        preceding = _required_text(node, "PrecedingShiftType")
        succeeding = tuple(
            child.text.strip() for child in node.findall("SucceedingShiftTypes/ShiftType") if child.text
        )
        forbidden[preceding] = succeeding

    contracts: dict[str, ContractSpec] = {}
    for node in root.findall("Contracts/Contract"):
        contract_id = node.get("Id")
        if not contract_id:
            raise ValueError("INRC-II Contract 缺少 Id 属性")
        assign_min, assign_max = _band(node, "NumberOfAssignments")
        work_min, work_max = _band(node, "ConsecutiveWorkingDays")
        off_min, off_max = _band(node, "ConsecutiveDaysOff")
        contracts[contract_id] = ContractSpec(
            id=contract_id,
            assign_min=assign_min,
            assign_max=assign_max,
            work_min=work_min,
            work_max=work_max,
            off_min=off_min,
            off_max=off_max,
            max_weekends=_required_int(node, "MaximumNumberOfWorkingWeekends"),
            complete_weekends=_required_text(node, "CompleteWeekends") == "1",
        )
    if not contracts:
        raise ValueError(f"INRC-II 场景 {name} 没有合同定义")

    nurses: list[NurseSpec] = []
    for node in root.findall("Nurses/Nurse"):
        nurse_id = node.get("Id")
        if not nurse_id:
            raise ValueError("INRC-II Nurse 缺少 Id 属性")
        contract = _required_text(node, "Contract")
        if contract not in contracts:
            raise ValueError(f"护士 {nurse_id} 引用了未知合同：{contract}")
        nurse_skills = tuple(child.text.strip() for child in node.findall("Skills/Skill") if child.text)
        if not nurse_skills:
            raise ValueError(f"护士 {nurse_id} 没有技能")
        unknown = set(nurse_skills) - set(skills)
        if unknown:
            raise ValueError(f"护士 {nurse_id} 引用了未知技能：{sorted(unknown)}")
        nurses.append(NurseSpec(nurse_id, contract, nurse_skills))
    if not nurses:
        raise ValueError(f"INRC-II 场景 {name} 没有护士")

    return Scenario(name, weeks, skills, tuple(shift_types), forbidden, contracts, tuple(nurses))


def parse_week_data(text: str, week: int | None = None) -> WeekData:
    """解析一周的需求与请求；官方文件没有 ``<Week>`` 元素，由文件名提供周序号。"""
    root = ET.fromstring(text)
    week_text = root.findtext("Week")
    if week_text is not None and week_text.strip():
        file_week = int(week_text.strip())
        if week is not None and file_week != week:
            raise ValueError(f"周序号不一致：文件名 {week}，XML {file_week}")
        week = file_week
    if week is None:
        raise ValueError("无法确定周序号：请在文件名或 <Week> 中给出")

    requirements: list[Requirement] = []
    for node in root.findall("Requirements/Requirement"):
        shift_type = _required_text(node, "ShiftType")
        skill = _required_text(node, "Skill")
        for weekday, day_name in enumerate(WEEKDAYS):
            day_node = node.find(f"RequirementOn{day_name}")
            if day_node is None:
                raise ValueError(f"需求缺少 RequirementOn{day_name}")
            minimum = int(day_node.findtext("Minimum", "0"))
            optimal = int(day_node.findtext("Optimal", "0"))
            requirements.append(Requirement(shift_type, skill, weekday, minimum, optimal))
    requests: list[OffRequest] = []
    for node in root.findall("ShiftOffRequests/ShiftOffRequest"):
        nurse = _required_text(node, "Nurse")
        shift_type = node.findtext("ShiftType", "Any").strip()
        day_name = _required_text(node, "Day")
        if day_name not in WEEKDAYS:
            raise ValueError(f"休班请求的星期不合法：{day_name}")
        requests.append(
            OffRequest(nurse, None if shift_type == "Any" else shift_type, WEEKDAYS.index(day_name))
        )
    return WeekData(week, tuple(requirements), tuple(requests))


def parse_history(text: str) -> dict[str, NurseHistory]:
    root = ET.fromstring(text)
    history: dict[str, NurseHistory] = {}
    for node in root.findall("NursesHistory/NurseHistory"):
        nurse = _required_text(node, "Nurse")
        last = node.findtext("LastAssignedShiftType", "None").strip()
        history[nurse] = NurseHistory(
            nurse=nurse,
            assignments=int(node.findtext("NumberOfAssignments", "0")),
            working_weekends=int(node.findtext("NumberOfWorkingWeekends", "0")),
            last_shift_type=None if last == "None" else last,
            consecutive_assignments=int(node.findtext("NumberOfConsecutiveAssignments", "0")),
            consecutive_working_days=int(node.findtext("NumberOfConsecutiveWorkingDays", "0")),
            consecutive_days_off=int(node.findtext("NumberOfConsecutiveDaysOff", "0")),
        )
    return history


def load_inrc2(path: str | Path) -> Inrc2Instance:
    """从目录（或 Sc-*.xml 文件）加载整份实例；缺失文件立即失败。"""
    target = Path(path)
    directory = target if target.is_dir() else target.parent
    if target.is_dir():
        scenario_files = sorted(directory.glob("Sc-*.xml"))
        if len(scenario_files) != 1:
            raise ValueError(f"{directory} 下应当恰好有一个 Sc-*.xml，实际 {len(scenario_files)} 个")
        target = scenario_files[0]
    scenario = parse_scenario(target.read_text(encoding="utf-8"))
    # 官方测试集存在 Scenario Id 与文件名不一致的实例（如 n021w4 的 Id 是 n021w4_2），
    # 同目录的 WD/H0 文件按文件名前缀命名，因此以文件名作为实例键。
    key = target.stem.removeprefix("Sc-")

    weeks: list[WeekData] = []
    for index in range(scenario.weeks):
        week_file = directory / f"WD-{key}-{index}.xml"
        if not week_file.exists():
            raise ValueError(f"缺少第 {index} 周的数据文件：{week_file.name}")
        weeks.append(parse_week_data(week_file.read_text(encoding="utf-8"), week=index))

    history_file = directory / f"H0-{key}-0.xml"
    if not history_file.exists():
        raise ValueError(f"缺少初始历史文件：{history_file.name}")
    history = parse_history(history_file.read_text(encoding="utf-8"))
    return Inrc2Instance(scenario, tuple(weeks), history)


def _clone_id(shift_type: str, skill: str) -> str:
    return f"{shift_type}_{skill}"


def _clone_shifts(scenario: Scenario) -> list[Shift]:
    return [
        Shift(
            id=_clone_id(shift_type.id, skill),
            start=SHIFT_TIMES[shift_type.id][0],
            end=SHIFT_TIMES[shift_type.id][1],
            demand=0,
            required_skills=[skill],
        )
        for shift_type in scenario.shift_types
        for skill in scenario.skills
    ]


def _shift_intervals(
    scenario: Scenario, weeks: tuple[WeekData, ...], *, start: date, last_day: date
) -> list[DemandInterval]:
    """把每周 Minimum/Optimal 需求展开成带日期与技能的区间；夜班拆成两段。"""
    intervals: list[DemandInterval] = []
    for week in weeks:
        for requirement in week.requirements:
            if requirement.minimum == 0 and requirement.optimal == 0:
                continue
            day = start + timedelta(days=week.week * 7 + requirement.weekday)
            start_time, end_time = SHIFT_TIMES[requirement.shift_type]
            optimal = requirement.optimal if requirement.optimal > requirement.minimum else None
            if start_time < end_time:
                intervals.append(
                    DemandInterval(
                        date=day,
                        start=start_time,
                        end=end_time,
                        agents_required=requirement.minimum,
                        optimal_agents=optimal,
                        skill=requirement.skill,
                    )
                )
                continue
            intervals.append(
                DemandInterval(
                    date=day,
                    start=start_time,
                    end="00:00",
                    agents_required=requirement.minimum,
                    optimal_agents=optimal,
                    skill=requirement.skill,
                )
            )
            if day < last_day:
                intervals.append(
                    DemandInterval(
                        date=day + timedelta(days=1),
                        start="00:00",
                        end=end_time,
                        agents_required=requirement.minimum,
                        optimal_agents=optimal,
                        skill=requirement.skill,
                    )
                )
    return intervals


def _preferences(scenario: Scenario, weeks: tuple[WeekData, ...], *, start: date) -> dict[str, Preferences]:
    avoid_dates: dict[str, list[date]] = defaultdict(list)
    avoid_shifts: dict[str, list[DateShift]] = defaultdict(list)
    for week in weeks:
        for request in week.requests:
            day = start + timedelta(days=week.week * 7 + request.weekday)
            if request.shift_type is None:
                avoid_dates[request.nurse].append(day)
                continue
            for skill in scenario.skills:
                avoid_shifts[request.nurse].append(
                    DateShift(date=day, shift_id=_clone_id(request.shift_type, skill))
                )
    return {
        nurse.id: Preferences(
            avoid_dates=avoid_dates.get(nurse.id, []),
            avoid_date_shifts=avoid_shifts.get(nurse.id, []),
        )
        for nurse in scenario.nurses
    }


def _prior_assignments(
    scenario: Scenario, history: dict[str, NurseHistory], start: date
) -> list[PriorAssignment]:
    """用 History 的最后班次合成前一天的历史排班；连休结束（无班次）时不合成。"""
    out: list[PriorAssignment] = []
    for nurse in scenario.nurses:
        record = history.get(nurse.id)
        if record is None or record.last_shift_type is None:
            continue
        if record.consecutive_working_days <= 0:
            continue
        skill = nurse.skills[0]
        out.append(
            PriorAssignment(
                employee_id=nurse.id,
                date=start - timedelta(days=1),
                shift_id=_clone_id(record.last_shift_type, skill),
            )
        )
    return out


def _soft_constraints(scenario: Scenario, history: dict[str, NurseHistory]) -> list[Constraint]:
    constraints: list[Constraint] = []
    for contract in scenario.contracts.values():
        nurse_ids = [nurse.id for nurse in scenario.nurses if nurse.contract == contract.id]
        if not nurse_ids:
            continue
        constraints.extend(
            [
                Constraint(
                    type="count_bounds",
                    level="soft",
                    weight=W_ASSIGNMENTS,
                    params={
                        "min": contract.assign_min,
                        "max": contract.assign_max,
                        "employee_ids": nurse_ids,
                    },
                ),
                Constraint(
                    type="consecutive_workdays",
                    level="soft",
                    weight=W_CONSECUTIVE_WORK,
                    params={
                        "min": contract.work_min,
                        "max": contract.work_max,
                        "employee_ids": nurse_ids,
                        "prior_runs": {
                            nid: history[nid].consecutive_working_days for nid in nurse_ids if nid in history
                        },
                    },
                ),
                Constraint(
                    type="consecutive_days_off",
                    level="soft",
                    weight=W_DAYS_OFF,
                    params={
                        "min": contract.off_min,
                        "max": contract.off_max,
                        "employee_ids": nurse_ids,
                        "prior_runs": {
                            nid: history[nid].consecutive_days_off for nid in nurse_ids if nid in history
                        },
                    },
                ),
                Constraint(
                    type="max_working_weekends",
                    level="soft",
                    weight=W_WEEKEND,
                    params={
                        "max": contract.max_weekends,
                        "employee_ids": nurse_ids,
                        "history": {
                            nid: history[nid].working_weekends for nid in nurse_ids if nid in history
                        },
                    },
                ),
            ]
        )
        if contract.complete_weekends:
            constraints.append(
                Constraint(
                    type="complete_weekend",
                    level="soft",
                    weight=W_WEEKEND,
                    params={"employee_ids": nurse_ids},
                )
            )
    for shift_type in scenario.shift_types:
        if shift_type.consec_min <= 1 and shift_type.consec_max <= 0:
            continue
        constraints.append(
            Constraint(
                type="consecutive_same_shift",
                level="soft",
                weight=W_CONSECUTIVE_SAME,
                params={
                    "min": shift_type.consec_min,
                    "max": shift_type.consec_max,
                    "shift_ids": [_clone_id(shift_type.id, skill) for skill in scenario.skills],
                    "prior_runs": {
                        nurse.id: history[nurse.id].consecutive_assignments
                        for nurse in scenario.nurses
                        if nurse.id in history and history[nurse.id].last_shift_type == shift_type.id
                    },
                },
            )
        )
    return constraints


def to_schedule_problem(instance: Inrc2Instance, *, start: date) -> ScheduleProblem:
    scenario = instance.scenario
    days = scenario.weeks * 7
    last_day = start + timedelta(days=days - 1)
    intervals = _shift_intervals(scenario, instance.weeks, start=start, last_day=last_day)
    preferences = _preferences(scenario, instance.weeks, start=start)
    employees = [
        Employee(
            id=nurse.id,
            skills=list(nurse.skills),
            hourly_cost=0.0,
            max_weekly_hours=MAX_HORIZON_HOURS,
            preferences=preferences[nurse.id],
        )
        for nurse in scenario.nurses
    ]

    constraints: list[Constraint] = [
        Constraint(type="coverage", level="hard", params={"source": "interval_demand"})
    ]
    if any(interval.optimal_agents is not None for interval in intervals):
        constraints.append(Constraint(type="optimal_coverage", level="soft", weight=W_OPTIMAL))
    succession_pairs = [
        [_clone_id(prev, skill_prev), _clone_id(nxt, skill_next)]
        for prev, succeeding in scenario.forbidden.items()
        for nxt in succeeding
        for skill_prev in scenario.skills
        for skill_next in scenario.skills
    ]
    if succession_pairs:
        constraints.append(
            Constraint(
                type="forbidden_successions",
                level="hard",
                params={"pairs": succession_pairs},
            )
        )
    constraints.extend(_soft_constraints(scenario, instance.history))
    if any(
        preferences[nurse.id].avoid_dates or preferences[nurse.id].avoid_date_shifts
        for nurse in scenario.nurses
    ):
        constraints.append(Constraint(type="preference_satisfaction", level="soft", weight=W_REQUEST))

    return ScheduleProblem(
        template="inrc2",
        horizon=Horizon(start=start, days=days),
        shifts=_clone_shifts(scenario),
        employees=employees,
        constraints=constraints,
        demand_intervals=intervals,
        prior_assignments=_prior_assignments(scenario, instance.history, start),
    )
