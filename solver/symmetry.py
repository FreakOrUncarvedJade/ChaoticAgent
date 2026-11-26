"""员工同构时的对称性破除。

同构员工（可用日、可上班次、时薪、工时上下限、偏好、公平历史、参考表与锁定项全部一致）
在模型中完全可互换：同一份排班在不同员工编号之间互换仍是等价解，搜索会重复遍历这些等价分支。

此处用字典序（lexicographic）约束把每个同构组的员工排成固定顺序：
按 ``(日期, 班次)`` 固定展开后要求 ``x[a] >=_lex x[b]``，只保留每组的一个代表解，
不剪掉任何最优解（组内互换保持可行性与目标值不变）。

默认关闭（``solve(..., symmetry_breaking=True)`` 开启）：500 人基准中 CP-SAT 自带的
搜索策略已能快速找到近优解，显式对称约束反而会拖慢收敛；分组结果与约束数量作为指标暴露。
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from itertools import pairwise

from solver.model import Assignment, SolveContext

Signature = tuple

# 单行最多 62 个 0/1 位时可用二进制权重编码字典序（2^61 仍在 int64 内）
_MAX_BINARY_POSITIONS = 62


def _assignment_index(assignments: Sequence[Assignment]) -> dict[str, tuple]:
    """把“员工 -> {(日期, 班次)}”折算成签名用的有序元组。"""
    grouped: dict[str, list[tuple[date, str]]] = defaultdict(list)
    for a in assignments:
        grouped[a.employee_id].append((a.date, a.shift_id))
    return {eid: tuple(sorted(items)) for eid, items in grouped.items()}


def isomorphic_groups(
    ctx: SolveContext,
    history: dict[str, int] | None = None,
    reference: Sequence[Assignment] = (),
    locked: Sequence[Assignment] = (),
) -> list[list[str]]:
    """按模型等价性分组；返回成员数 ≥ 2 的组，组内与组间均按员工 id 排序。

    签名覆盖所有会区分员工的因素：变量域（可用日 × 可上班次）、成本、工时上下限、
    偏好、上一周期公平累计次数，以及参考表/锁定项（二者会打破组内互换性）。
    """
    history = history or {}
    ref_by_emp = _assignment_index(reference)
    locked_by_emp = _assignment_index(locked)

    buckets: dict[Signature, list[str]] = defaultdict(list)
    for emp in ctx.problem.employees:
        domain = tuple(sorted(ctx.employee_vars(emp.id)))
        if not domain:
            continue
        signature: Signature = (
            domain,
            round(emp.hourly_cost, 4),
            round(emp.max_weekly_hours, 4),
            round(emp.min_weekly_hours, 4),
            tuple(sorted(emp.preferences.avoid_shifts)),
            tuple(sorted(emp.preferences.preferred_days_off)),
            int(history.get(emp.id, 0)),
            ref_by_emp.get(emp.id, ()),
            locked_by_emp.get(emp.id, ()),
        )
        buckets[signature].append(emp.id)
    return sorted((sorted(ids) for ids in buckets.values() if len(ids) > 1), key=lambda ids: ids[0])


def add_symmetry_breaking(ctx: SolveContext, groups: Sequence[Sequence[str]]) -> int:
    """对每组相邻员工加字典序约束，返回新增的约束数量。"""
    constraints = 0
    for group in groups:
        domain = tuple(sorted(ctx.employee_vars(group[0])))
        for first, second in pairwise(group):
            _add_lex_greater(ctx, first, second, domain)
            constraints += 1
    return constraints


def _add_lex_greater(ctx: SolveContext, first: str, second: str, domain: Sequence[tuple[date, str]]) -> None:
    """要求员工 first 的 0/1 向量不劣于 second（字典序降序）。

    位置数 ≤ 62 时把整行编码成二进制权重（单条线性约束，系数最大 2^61，仍在 int64 内）；
    更长 horizon 退化为前缀相等标志链，避免系数溢出。
    """
    if len(domain) <= _MAX_BINARY_POSITIONS:
        _add_lex_weight(ctx, first, second, domain)
    else:
        _add_lex_chain(ctx, first, second, domain)


def _add_lex_weight(ctx: SolveContext, first: str, second: str, domain: Sequence[tuple[date, str]]) -> None:
    size = len(domain)
    ctx.model.Add(
        sum((1 << (size - 1 - k)) * ctx.x[(first, day, shift_id)] for k, (day, shift_id) in enumerate(domain))
        >= sum(
            (1 << (size - 1 - k)) * ctx.x[(second, day, shift_id)] for k, (day, shift_id) in enumerate(domain)
        )
    )


def _add_lex_chain(ctx: SolveContext, first: str, second: str, domain: Sequence[tuple[date, str]]) -> None:
    """前缀相等标志链：第 0 位必须 ``x[first] >= x[second]``；第 k 位仅在前 k 位全部相等时

    要求同样的大小关系，否则前缀已经分出高低，后续位不再受限。
    """
    prefix_eq = None
    for k, (day, shift_id) in enumerate(domain):
        high = ctx.x[(first, day, shift_id)]
        low = ctx.x[(second, day, shift_id)]
        if prefix_eq is None:
            ctx.model.Add(high >= low)
        else:
            ctx.model.Add(low <= high + 1 - prefix_eq)
        if k == len(domain) - 1:
            break
        eq = ctx.model.NewBoolVar(f"sym_{first}_{second}_{k}")
        if prefix_eq is None:
            ctx.model.Add(high != low).OnlyEnforceIf(eq.Not())
        else:
            ctx.model.AddImplication(eq, prefix_eq)
            ctx.model.Add(high != low).OnlyEnforceIf([prefix_eq, eq.Not()])
        ctx.model.Add(high == low).OnlyEnforceIf(eq)
        prefix_eq = eq
