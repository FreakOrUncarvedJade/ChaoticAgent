from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CoverageParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = "shift_demand"


class RestParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_hours: float = Field(default=11, ge=0, le=48)


class HoursParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hours: float = Field(default=40, ge=0, le=168)


class ConsecutiveParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_days: int = Field(default=6, ge=1, le=31)


class SkillParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: str | None = None


class FairnessParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str = "night_shift_variance"


class PreferenceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    penalty_per_violation: float = 1.0


class DayOffParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: list[int] = Field(default_factory=list)  # 0=周一 .. 6=周日

    @field_validator("days")
    @classmethod
    def _check_days(cls, v: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("days 必须在 0..6")
        return v


PARAM_MODELS: dict[str, type[BaseModel]] = {
    "coverage": CoverageParams,
    "rest_between_shifts": RestParams,
    "max_weekly_hours": HoursParams,
    "min_weekly_hours": HoursParams,
    "max_consecutive_days": ConsecutiveParams,
    "max_one_shift_per_day": DayOffParams,
    "skill_match": SkillParams,
    "fairness": FairnessParams,
    "preference_satisfaction": PreferenceParams,
    "required_day_off": DayOffParams,
}


def validate_params(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    model = PARAM_MODELS[kind]
    return model.model_validate(params).model_dump()
