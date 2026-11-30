from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CoverageParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["shift_demand", "interval_demand"] = "shift_demand"
    # 按班次的每日最低人数；有效需求 = max(班次 demand, 这里的值)
    min_by_shift: dict[str, int] = Field(default_factory=dict)

    @field_validator("min_by_shift")
    @classmethod
    def _non_negative(cls, value: dict[str, int]) -> dict[str, int]:
        negative = {k: v for k, v in value.items() if v < 0}
        if negative:
            raise ValueError(f"min_by_shift 不能为负数：{negative}")
        return value


class RestParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_hours: float = Field(default=11, ge=0, le=48)


class HoursParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 按整个 horizon 累计；跨周时解析层会把“每周 N 小时”折算成周数倍数
    hours: float = Field(default=40, ge=0, le=1344)


class CostBudgetParams(BaseModel):
    """全周期人力成本上限（元）：按员工 hourly_cost × 班次工时累计。"""

    model_config = ConfigDict(extra="forbid")

    max_cost: float = Field(ge=0)


class ConsecutiveParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_days: int = Field(default=6, ge=1, le=31)


class SkillParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: str | None = None


class FairnessParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str = "night_shift_variance"
    # 上一周期该口径的累计次数（员工 id -> 次数）；公平目标按“历史 + 本周期”计算
    history: dict[str, int] = Field(default_factory=dict)

    @field_validator("history")
    @classmethod
    def _non_negative(cls, v: dict[str, int]) -> dict[str, int]:
        negative = {k: n for k, n in v.items() if n < 0}
        if negative:
            raise ValueError(f"fairness.history 不能为负数：{negative}")
        return v


class PreferenceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    penalty_per_violation: float = 1.0


class AttributeMatchParams(BaseModel):
    """自定义维度匹配：班次 requirements 的每个键值都需与员工 attributes 一致。"""

    model_config = ConfigDict(extra="forbid")


class DayOffParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: list[int] = Field(default_factory=list)  # 0=周一 .. 6=周日

    @field_validator("days")
    @classmethod
    def _check_days(cls, v: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("days 必须在 0..6")
        return v


class OptimalCoverageParams(BaseModel):
    """S1：理想覆盖缺口。需求值来自 DemandInterval.optimal_agents。"""

    model_config = ConfigDict(extra="forbid")

    source: Literal["interval_demand"] = "interval_demand"


class BandParams(BaseModel):
    """S2/S3/S6：连续天数或班次总数的上下限；缺省方向即不约束该方向。

    ``prior_runs`` 是周期开始前紧贴边界的连续天数（来自历史），用于跨周期一次性计罚；
    ``consecutive_same_shift`` 的 ``shift_ids`` 非空时，列表内班次视为同一“班次类型”
    一起统计连续天数（缺省时逐班次统计）。
    """

    model_config = ConfigDict(extra="forbid")

    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)
    employee_ids: list[str] = Field(default_factory=list)
    shift_ids: list[str] = Field(default_factory=list)
    prior_runs: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ordered(self) -> "BandParams":
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min 不能大于 max")
        negative = {k: v for k, v in self.prior_runs.items() if v < 0}
        if negative:
            raise ValueError(f"prior_runs 不能为负数：{negative}")
        return self


def _two_weekend_days(v: list[int]) -> list[int]:
    if len(v) != 2 or any(d < 0 or d > 6 for d in v):
        raise ValueError("days 必须是两个 0..6 的星期序号（默认周六、周日）")
    return v


class WeekendParams(BaseModel):
    """S5：完整周末——周六、周日要么都上班，要么都不上。"""

    model_config = ConfigDict(extra="forbid")

    days: list[int] = Field(default_factory=lambda: [5, 6])
    employee_ids: list[str] = Field(default_factory=list)

    @field_validator("days")
    @classmethod
    def _check_days(cls, v: list[int]) -> list[int]:
        return _two_weekend_days(v)


class SuccessionParams(BaseModel):
    """H3：相邻两天的禁止班次继任，pairs 每一项为 [前一天班次, 后一天班次]。"""

    model_config = ConfigDict(extra="forbid")

    pairs: list[list[str]] = Field(default_factory=list)

    @field_validator("pairs")
    @classmethod
    def _two_ids(cls, v: list[list[str]]) -> list[list[str]]:
        for pair in v:
            if len(pair) != 2:
                raise ValueError("pairs 的每一项必须是 [prev, next] 两个班次 id")
        return v


class WeekendMaxParams(BaseModel):
    """S7：工作周末数量上限，history 为上一周期已工作的周末数。"""

    model_config = ConfigDict(extra="forbid")

    max: int = Field(ge=1)
    days: list[int] = Field(default_factory=lambda: [5, 6])
    employee_ids: list[str] = Field(default_factory=list)
    history: dict[str, int] = Field(default_factory=dict)

    @field_validator("days")
    @classmethod
    def _check_days(cls, v: list[int]) -> list[int]:
        return _two_weekend_days(v)

    @field_validator("history")
    @classmethod
    def _non_negative(cls, v: dict[str, int]) -> dict[str, int]:
        negative = {k: n for k, n in v.items() if n < 0}
        if negative:
            raise ValueError(f"history 不能为负数：{negative}")
        return v


PARAM_MODELS: dict[str, type[BaseModel]] = {
    "coverage": CoverageParams,
    "rest_between_shifts": RestParams,
    "max_weekly_hours": HoursParams,
    "min_weekly_hours": HoursParams,
    "cost_budget": CostBudgetParams,
    "max_consecutive_days": ConsecutiveParams,
    "max_one_shift_per_day": DayOffParams,
    "skill_match": SkillParams,
    "fairness": FairnessParams,
    "preference_satisfaction": PreferenceParams,
    "attribute_match": AttributeMatchParams,
    "required_day_off": DayOffParams,
    # INRC-II 风格的软约束（见 solver/soft.py）
    "optimal_coverage": OptimalCoverageParams,
    "count_bounds": BandParams,
    "consecutive_workdays": BandParams,
    "consecutive_same_shift": BandParams,
    "consecutive_days_off": BandParams,
    "complete_weekend": WeekendParams,
    "max_working_weekends": WeekendMaxParams,
    "forbidden_successions": SuccessionParams,
}


def validate_params(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    model = PARAM_MODELS[kind]
    return model.model_validate(params).model_dump()
