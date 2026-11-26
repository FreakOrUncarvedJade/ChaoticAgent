from datetime import date
from pathlib import Path

import pytest

from constraints.validators.semantics import validate_problem
from evalsvc.importers.nsp import load_nsp, parse_nsp, to_schedule_problem
from solver.solve import solve

FIXTURE = Path(__file__).parent / "fixtures" / "nsp_n25_1.nsp"

# 2 名护士、3 天、4 个班次（S4 为自由班）：需求与偏好均为手工构造。
TINY = """\
2 3 4
1 2 1 0
0 2 1 0
2 1 1 0
1 2 3 4 1 2 3 4 1 2 3 4
4 3 2 1 4 3 2 1 4 3 2 1
"""


def test_parse_tiny_header_and_matrices():
    inst = parse_nsp(TINY)
    assert (inst.nurses, inst.days, inst.shifts) == (2, 3, 4)
    assert inst.coverage == [[1, 2, 1, 0], [0, 2, 1, 0], [2, 1, 1, 0]]
    assert inst.preferences[0] == [1, 2, 3, 4, 1, 2, 3, 4, 1, 2, 3, 4]
    assert inst.working_shifts == 3


def test_parse_real_nsplib_instance():
    inst = load_nsp(FIXTURE)
    assert (inst.nurses, inst.days, inst.shifts) == (25, 7, 4)
    assert len(inst.coverage) == 7
    assert all(len(row) == 4 for row in inst.coverage)
    assert len(inst.preferences) == 25
    assert all(len(row) == 28 for row in inst.preferences)
    assert all(v >= 0 for row in inst.coverage for v in row)
    assert all(1 <= v <= 4 for row in inst.preferences for v in row)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "2 3",
        "2 3 4\n1 2 1 0\n0 2 1 0",  # 需求行不足
        "2 3 4\n1 2 1 0\n0 2 1 0\n2 1 1 0\n" + "1 2 3 4 " * 3,  # 偏好行不足
        "2 3 4\n1 2 1 0\n0 2 1 0\n2 1 1 0\n" + "1 2 3 4 " * 5,  # 偏好少于 N 行
    ],
)
def test_parse_rejects_incomplete_instances(bad):
    with pytest.raises(ValueError):
        parse_nsp(bad)


def test_parse_rejects_negative_coverage_and_bad_preferences():
    negative = "1 1 4\n1 2 -1 0\n" + "1 2 3 4"
    with pytest.raises(ValueError):
        parse_nsp(negative)
    bad_pref = "1 1 4\n1 2 1 0\n" + "1 2 3 5"
    with pytest.raises(ValueError):
        parse_nsp(bad_pref)


def test_mapping_uses_three_working_shifts_and_daily_intervals():
    p = to_schedule_problem(parse_nsp(TINY), start=date(2026, 12, 7))
    assert [s.id for s in p.shifts] == ["S1", "S2", "S3"]
    assert [e.id for e in p.employees] == ["N1", "N2"]
    assert all(e.hourly_cost == 0 for e in p.employees)
    assert p.template == "nsp"
    assert p.horizon.days == 3

    def interval(day: date, start: str):
        matches = [i for i in p.demand_intervals if i.date == day and i.start == start]
        assert len(matches) == 1
        return matches[0]

    morning = interval(date(2026, 12, 7), "07:00")
    assert (morning.end, morning.agents_required, morning.max_agents) == ("15:00", 1, 1)
    afternoon = interval(date(2026, 12, 7), "15:00")
    assert (afternoon.end, afternoon.agents_required) == ("23:00", 2)

    # 夜班 23:00-07:00 拆成当天 23:00-24:00 与次日 00:00-07:00 两段
    night_head = interval(date(2026, 12, 7), "23:00")
    assert (night_head.end, night_head.agents_required) == ("00:00", 1)
    night_tail = interval(date(2026, 12, 8), "00:00")
    assert (night_tail.end, night_tail.agents_required) == ("07:00", 1)

    # 最后一天的夜班尾部超出 horizon，不生成需求区间
    assert not [i for i in p.demand_intervals if i.date == date(2026, 12, 10)]


def test_mapping_marks_zero_coverage_shifts_as_zero_cap():
    p = to_schedule_problem(parse_nsp(TINY), start=date(2026, 12, 7))
    # 第二天早班需求为 0：区间仍然生成，cap=0 防止求解器往无人需求的班次塞人
    zero = [i for i in p.demand_intervals if i.date == date(2026, 12, 8) and i.start == "07:00"]
    assert len(zero) == 1
    assert (zero[0].agents_required, zero[0].max_agents) == (0, 0)


def test_real_instance_is_valid_and_solvable():
    inst = load_nsp(FIXTURE)
    p = to_schedule_problem(inst, start=date(2026, 12, 7))
    report = validate_problem(p)
    assert report.ok, [i.code for i in report.issues]
    result = solve(p, time_limit_s=10)
    assert result.status in {"optimal", "feasible"}
    assert result.violations == []
    total_required = sum(v for row in inst.coverage for v in row)
    assert len(result.assignments) == total_required
