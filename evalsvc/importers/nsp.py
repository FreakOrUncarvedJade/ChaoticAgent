"""NSPLib（.nsp）护士排班基准实例导入器。

文件格式（UGent NSPLib Tutorial，``TutorialNSPLib.pdf``）::

    N D S
    <D 行，每行 S 个整数：每天各班次需求人数；第 S 个班次为自由班（不排班）>
    <N 行，每行 D*S 个整数：护士对 (day, shift) 的偏好值，1 最优、S 最差>

映射约定：

- NSPLib 的班次只有抽象编号，没有起止时间；按常见三班制映射到 30 分钟网格
  （S1 07:00-15:00、S2 15:00-23:00、S3 23:00-07:00），自由班 S4 不进入求解。
- 每日需求写成带 ``date`` 的 ``DemandInterval``，用 ``max_agents`` 锁定为目标人数：
  NSPLib 的需求是“该班次需要多少人”，锁定后不会出现无意义的富余人手。
- 23:00-07:00 的夜班跨零点，拆成当天 23:00-24:00 与次日 00:00-07:00 两段；
  最后一天的尾部超出 horizon，不再生成（该班次视为部分落在规划窗口外）。
- 偏好矩阵依赖“护士 × 日期 × 班次”三维取值，当前 DSL 的偏好只能表达全局班次与
  日期集合，无法无损表达，因此本导入器不映射偏好（评测时作为已知局限记录）。
"""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from constraints.dsl.models import (
    Constraint,
    DemandInterval,
    Employee,
    Horizon,
    ScheduleProblem,
    Shift,
)

# 第 4 个班次是自由班，因此工作日班次固定为前 3 个。
SHIFT_TIMES: dict[int, tuple[str, str]] = {
    1: ("07:00", "15:00"),
    2: ("15:00", "23:00"),
    3: ("23:00", "07:00"),
}
SUPPORTED_SHIFTS = 4
REST_MIN_HOURS = 11.0
# NSPLib 不约束合同工时；给足上限，避免 8h×7 天的窗口被默认 40h 误判为不可行。
MAX_HORIZON_HOURS = 168.0


@dataclass(frozen=True)
class NspInstance:
    nurses: int
    days: int
    shifts: int
    coverage: list[list[int]]  # [day][shift]
    preferences: list[list[int]]  # [nurse][day * shifts]

    @property
    def working_shifts(self) -> int:
        return self.shifts - 1

    @property
    def total_required(self) -> int:
        return sum(value for row in self.coverage for value in row)


def parse_nsp(text: str) -> NspInstance:
    """严格解析 NSPLib 文本；数量或取值不符立即失败，不做静默补齐。"""
    tokens = text.split()
    if len(tokens) < 3:
        raise ValueError("NSPLib 文件至少需要 N D S 三个整数")
    try:
        nurses, days, shifts = (int(token) for token in tokens[:3])
    except ValueError as exc:
        raise ValueError("NSPLib 文件头必须是整数 N D S") from exc
    if nurses < 1 or days < 1:
        raise ValueError("NSPLib 的护士数与天数必须为正")
    if shifts != SUPPORTED_SHIFTS:
        raise ValueError(f"仅支持 {SUPPORTED_SHIFTS} 个班次（3 个工作日班 + 1 个自由班）：{shifts}")

    coverage_count = days * shifts
    preference_count = nurses * coverage_count
    expected = 3 + coverage_count + preference_count
    if len(tokens) != expected:
        raise ValueError(f"NSPLib 数值数量不符：期望 {expected} 个，实际 {len(tokens)} 个")

    numbers = [int(token) for token in tokens[3:]]
    coverage_values = numbers[:coverage_count]
    preference_values = numbers[coverage_count:]
    coverage = [coverage_values[index * shifts : (index + 1) * shifts] for index in range(days)]
    preferences = [
        preference_values[index * coverage_count : (index + 1) * coverage_count] for index in range(nurses)
    ]

    for day_index, row in enumerate(coverage):
        if any(value < 0 for value in row):
            raise ValueError(f"第 {day_index + 1} 天存在负数需求")
        if row[-1] != 0:
            raise ValueError(f"第 {day_index + 1} 天的自由班需求必须为 0：{row[-1]}")
    for nurse_index, row in enumerate(preferences):
        if any(value < 1 or value > shifts for value in row):
            raise ValueError(f"第 {nurse_index + 1} 名护士的偏好值必须落在 1..{shifts}")

    return NspInstance(nurses, days, shifts, coverage, preferences)


def load_nsp(path: str | Path) -> NspInstance:
    return parse_nsp(Path(path).read_text(encoding="utf-8"))


def _shift_id(index: int) -> str:
    return f"S{index}"


def to_schedule_problem(instance: NspInstance, *, start: date) -> ScheduleProblem:
    """把解析结果转成可求解的 ``ScheduleProblem``。"""
    shifts = [
        Shift(id=_shift_id(index), start=start_time, end=end_time, demand=0)
        for index, (start_time, end_time) in SHIFT_TIMES.items()
    ]
    employees = [
        Employee(id=f"N{nurse}", hourly_cost=0.0, max_weekly_hours=MAX_HORIZON_HOURS)
        for nurse in range(1, instance.nurses + 1)
    ]

    intervals: list[DemandInterval] = []
    last_day = start + timedelta(days=instance.days - 1)
    for day_index, row in enumerate(instance.coverage):
        day = start + timedelta(days=day_index)
        for shift_index in range(1, instance.working_shifts + 1):
            required = row[shift_index - 1]
            start_time, end_time = SHIFT_TIMES[shift_index]
            if end_time > start_time:
                intervals.append(
                    DemandInterval(
                        date=day,
                        start=start_time,
                        end=end_time,
                        agents_required=required,
                        max_agents=required,
                    )
                )
                continue
            intervals.append(
                DemandInterval(
                    date=day,
                    start=start_time,
                    end="00:00",
                    agents_required=required,
                    max_agents=required,
                )
            )
            if day < last_day:
                intervals.append(
                    DemandInterval(
                        date=day + timedelta(days=1),
                        start="00:00",
                        end=end_time,
                        agents_required=required,
                        max_agents=required,
                    )
                )

    constraints = [
        Constraint(type="coverage", level="hard", params={"source": "interval_demand"}),
        Constraint(
            type="rest_between_shifts",
            level="hard",
            params={"min_hours": REST_MIN_HOURS},
        ),
        Constraint(type="max_one_shift_per_day", level="hard"),
    ]
    return ScheduleProblem(
        template="nsp",
        horizon=Horizon(start=start, days=instance.days),
        shifts=shifts,
        employees=employees,
        constraints=constraints,
        demand_intervals=intervals,
    )
