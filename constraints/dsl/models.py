import datetime
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from constraints.dsl.registry import PARAM_MODELS, validate_params

GRID_MIN = 30


def parse_hhmm(value: str) -> int:
    """'08:30' -> 510（当天分钟数）。"""
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isascii() and p.isdigit() for p in parts):
        raise ValueError(f"时间格式必须为 HH:MM: {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError(f"时间超出范围: {value!r}")
    return hour * 60 + minute


def _check_grid(value: str, label: str) -> str:
    """校验时间落在 30 分钟网格上（:00/:30），不对齐即 fail-loud。"""
    if parse_hhmm(value) % GRID_MIN != 0:
        raise ValueError(f"{label}必须对齐 30 分钟网格（:00/:30）：{value!r}")
    return value


class Horizon(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    days: int = Field(default=7, ge=1, le=56)


class Shift(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    start: str
    end: str
    demand: int = Field(default=1, ge=0)
    required_skills: list[str] = Field(default_factory=list)
    # 自定义维度要求：键值需与员工 attributes 完全一致
    requirements: dict[str, str] = Field(default_factory=dict)
    demand_by_weekday: dict[int, int] | None = None

    @field_validator("start", "end")
    @classmethod
    def _check_hhmm(cls, v: str) -> str:
        return _check_grid(v, "班次时间")

    @field_validator("demand_by_weekday")
    @classmethod
    def _check_weekday(cls, v: dict[int, int] | None) -> dict[int, int] | None:
        if v is None:
            return v
        if any(k < 0 or k > 6 for k in v):
            raise ValueError("weekday 必须在 0..6")
        if any(n < 0 for n in v.values()):
            raise ValueError("demand 不能为负")
        return v

    @model_validator(mode="after")
    def _distinct_times(self) -> "Shift":
        if parse_hhmm(self.start) == parse_hhmm(self.end):
            raise ValueError("班次开始时间不能等于结束时间")
        return self


def shift_hours(shift: Shift) -> float:
    start, end = parse_hhmm(shift.start), parse_hhmm(shift.end)
    minutes = end - start if end > start else end + 24 * 60 - start
    return round(minutes / 60, 4)


class DemandInterval(BaseModel):
    """30 分钟需求区间；按 weekday 或 date 之一生效，二者不可同时指定。"""

    model_config = ConfigDict(extra="forbid")

    weekday: int | None = Field(default=None, ge=0, le=6)
    date: datetime.date | None = None
    start: str
    end: str
    # 求解器只认 agents_required（Erlang C 输出）；arrivals 仅用于溯源与敏感性分析
    agents_required: int = Field(ge=0)
    # 该区间当日可排人数上限（含）；缺省表示不设上限，不改变既有行为
    max_agents: int | None = Field(default=None, ge=0)
    arrivals: float | None = Field(default=None, ge=0)
    # 该需求只统计“要求此技能”的班次；缺省表示不区分技能，不改变既有行为
    skill: str | None = None
    # 理想人数（软目标，不限制超员）；缺省表示不产生覆盖缺口目标
    optimal_agents: int | None = Field(default=None, ge=0)

    @field_validator("start", "end")
    @classmethod
    def _check_hhmm(cls, v: str) -> str:
        return _check_grid(v, "需求区间时间")

    @model_validator(mode="after")
    def _consistent(self) -> "DemandInterval":
        if self.weekday is not None and self.date is not None:
            raise ValueError("weekday 与 date 不能同时指定")
        if self.weekday is None and self.date is None:
            raise ValueError("需求区间必须指定 weekday 或 date 之一")
        start, end = interval_window(self)
        if start >= end:
            raise ValueError("需求区间开始时间必须早于结束时间")
        if self.max_agents is not None and self.max_agents < self.agents_required:
            raise ValueError("max_agents 不能小于 agents_required")
        if self.optimal_agents is not None and self.optimal_agents < self.agents_required:
            raise ValueError("optimal_agents 不能小于 agents_required")
        return self


class DateShift(BaseModel):
    """“某一天的某个班次”，用于按日期的负向偏好（例如员工提交的休班请求）。"""

    model_config = ConfigDict(extra="forbid")

    date: date
    shift_id: str


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    avoid_shifts: list[str] = Field(default_factory=list)
    preferred_days_off: list[int] = Field(default_factory=list)
    # 正向偏好：希望被排到的班次与日期；缺省时不产生任何目标项
    wanted_shifts: list[str] = Field(default_factory=list)
    wanted_dates: list[date] = Field(default_factory=list)
    # 负向偏好：希望整日休息、或指定日期不上指定班次；缺省时不产生任何目标项
    avoid_dates: list[date] = Field(default_factory=list)
    avoid_date_shifts: list[DateShift] = Field(default_factory=list)


class Employee(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    skills: list[str] = Field(default_factory=list)
    # 自定义维度属性：可由 attribute_match 约束与班次 requirements 匹配
    attributes: dict[str, str] = Field(default_factory=dict)
    hourly_cost: float = Field(default=0.0, ge=0)
    # 工时上下限按整个 horizon 累计（最长 56 天），因此上限放到 56×24h
    max_weekly_hours: float = Field(default=40, ge=0, le=1344)
    min_weekly_hours: float = Field(default=0, ge=0, le=1344)
    preferences: Preferences = Field(default_factory=Preferences)
    unavailable: list[date] = Field(default_factory=list)


class Constraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    level: Literal["hard", "soft"] = "hard"
    weight: float = Field(default=1.0, ge=0)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in PARAM_MODELS:
            raise ValueError(f"未知约束类型: {v}")
        return v

    @model_validator(mode="after")
    def _params_match(self) -> "Constraint":
        object.__setattr__(self, "params", validate_params(self.type, self.params))
        return self


class ConstraintViolation(BaseModel):
    constraint_index: int
    constraint_type: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class PriorAssignment(BaseModel):
    """上一周期的排班记录（只读历史），用于跨周期休息与连续工作天数约束。"""

    model_config = ConfigDict(extra="forbid")

    employee_id: str
    date: date
    shift_id: str


class ScheduleProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1.0"
    template: str = "call_center"
    horizon: Horizon
    shifts: list[Shift]
    employees: list[Employee]
    constraints: list[Constraint]
    demand_intervals: list[DemandInterval] = Field(default_factory=list)
    prior_assignments: list[PriorAssignment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "ScheduleProblem":
        if len({s.id for s in self.shifts}) != len(self.shifts):
            raise ValueError("班次 id 重复")
        if len({e.id for e in self.employees}) != len(self.employees):
            raise ValueError("员工 id 重复")
        return self

    def shift_by_id(self, shift_id: str) -> Shift:
        for shift in self.shifts:
            if shift.id == shift_id:
                return shift
        raise KeyError(shift_id)

    def dates(self) -> list[date]:
        return [self.horizon.start + timedelta(days=i) for i in range(self.horizon.days)]

    def hours_of(self, shift_id: str) -> float:
        return shift_hours(self.shift_by_id(shift_id))

    def demand_for(self, shift: Shift, day: date) -> int:
        if shift.demand_by_weekday and day.weekday() in shift.demand_by_weekday:
            return shift.demand_by_weekday[day.weekday()]
        return shift.demand

    def effective_demand(self, shift: Shift, day: date, min_by_shift: dict[str, int] | None = None) -> int:
        """模板需求与约束声明的每班最低人数取较大者；未声明时与 demand_for 完全一致。"""
        return max(self.demand_for(shift, day), (min_by_shift or {}).get(shift.id, 0))


def interval_window(interval: DemandInterval) -> tuple[int, int]:
    """返回需求区间的 [start, end) 分钟数；end 写 ``00:00`` 表示当天 24:00（1440）。"""
    start = parse_hhmm(interval.start)
    end = parse_hhmm(interval.end)
    if end == 0:
        end = 24 * 60
    return start, end


def shift_window(shift: Shift) -> tuple[int, int]:
    """返回班次的 [start, end) 分钟数，跨零点时 end 顺延 24 小时。"""
    start = parse_hhmm(shift.start)
    end = parse_hhmm(shift.end)
    if end <= start:
        end += 24 * 60
    return start, end


def demand_intervals_for(problem: ScheduleProblem, day: date) -> list[DemandInterval]:
    """该日适用的需求区间：存在 date 精确匹配时只用 date 区间（date 覆盖 weekday）。"""
    by_date = [interval for interval in problem.demand_intervals if interval.date == day]
    if by_date:
        return by_date
    return [interval for interval in problem.demand_intervals if interval.weekday == day.weekday()]


def covering_shifts(
    problem: ScheduleProblem, day: date, interval: DemandInterval
) -> list[tuple[Shift, date]]:
    """返回能完整覆盖该区间的 (班次, 实际排班日期)。

    当天班次按当天窗口判断；前一天班次若越过 24:00，则判定其覆盖 D+1 的对应区间
    （例如 22:00-06:00 的 D 日班次覆盖 D+1 的 00:00-00:30），且前一天必须在 horizon 内。
    区间声明 ``skill`` 时只保留班次资质中包含该技能的班次（资质为“全部满足”语义，
    因此包含该技能即可保证排班人具备它）。
    """
    interval_start, interval_end = interval_window(interval)
    horizon_dates = set(problem.dates())
    previous = day - timedelta(days=1)
    out: list[tuple[Shift, date]] = []
    for shift in problem.shifts:
        if interval.skill is not None and interval.skill not in shift.required_skills:
            continue
        shift_start, shift_end = shift_window(shift)
        if shift_start <= interval_start and shift_end >= interval_end:
            out.append((shift, day))
        elif (
            previous in horizon_dates
            and shift_end > 24 * 60
            and shift_start <= interval_start + 24 * 60
            and shift_end >= interval_end + 24 * 60
        ):
            out.append((shift, previous))
    return out
