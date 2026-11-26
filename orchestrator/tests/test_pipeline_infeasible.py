import httpx
import pytest

from common.errors import InfeasibleError
from constraints.dsl.templates import load_template
from orchestrator.pipeline import Deps, solve_node


class _InfeasibleSolver:
    async def solve(self, problem, **kwargs):
        return {"status": "infeasible"}


class _TimedOutConstraints:
    async def localize(self, problem):
        raise httpx.ReadTimeout("conflict localization timed out", request=None)


async def test_conflict_localization_failure_still_reports_infeasible():
    """冲突定位是辅助信息：它超时/失败时仍必须把“不可行”结论返回给调用方。"""
    problem = load_template("call_center")
    deps = Deps(
        llm=None,
        constraints=_TimedOutConstraints(),
        solver=_InfeasibleSolver(),
        audit=None,
        settings=None,
    )
    state = {"problem": problem.model_dump(mode="json"), "time_limit_s": 5}
    with pytest.raises(InfeasibleError) as exc:
        await solve_node(state, deps=deps)
    assert exc.value.details["conflict_indices"] == []
    assert exc.value.details["messages"] == []
