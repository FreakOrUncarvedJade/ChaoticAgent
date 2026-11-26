from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from constraints.dsl.registry import PARAM_MODELS, validate_params


def parse_hhmm(value: str) -> int:
    """'08:30' -> 510（当天分钟数）。"""
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isascii() and p.isdigit() for p in parts):
        raise ValueError(f"时间格式必须为 HH:MM: {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError(f"时间超出范围: {value!r}")
    return hour * 60 + minute


class Horizon(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    days: int = Field(default=7, ge=1, le=31)


class Shift(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    start: str
    end: str
    demand: int = Field(default=1, ge=0)
    required_skills: list[str] = Field(default_factory=list)
    demand_by_weekday: dict[int, int] | None = None

    @field_validator("start", "end")
    @classmethod
    def _check_hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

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


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    avoid_shifts: list[str] = Field(default_factory=list)
    preferred_days_off: list[int] = Field(default_factory=list)


class Employee(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    skills: list[str] = Field(default_factory=list)
    hourly_cost: float = Field(default=0.0, ge=0)
    max_weekly_hours: float = Field(default=40, ge=0, le=168)
    min_weekly_hours: float = Field(default=0, ge=0, le=168)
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


class ScheduleProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1.0"
    template: str = "call_center"
    horizon: Horizon
    shifts: list[Shift]
    employees: list[Employee]
    constraints: list[Constraint]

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
