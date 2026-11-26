import pytest

from ssa.common.errors import InfeasibleError
from ssa.common.llm import MockLlm
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.clients import FakeConstraintClient, FakeSolverClient
from ssa.orchestrator.pipeline import Deps, build_graph
from ssa.orchestrator.state import initial_state
from ssa.prompts import load_prompt


def _deps() -> Deps:
    return Deps(
        llm=MockLlm({"constraints": [{"type": "coverage", "level": "hard"}], "notes": "ok"}),
        constraints=FakeConstraintClient(),
        solver=FakeSolverClient(),
        audit=None,  # publish 节点测试单独覆盖
        settings=None,
    )


async def run_until_gate(graph, state, config):
    return await graph.ainvoke(state, config)


async def test_parse_node_records_prompt_version():
    graph = build_graph(_deps())
    state = initial_state(
        session_id="ses_test_pv",
        requirement_text="下周早班每班至少 3 人",
        base_problem=load_template("call_center"),
    )
    result = await graph.ainvoke(state, {"configurable": {"thread_id": "ses_test_pv"}})
    assert result["prompt_version"] == load_prompt("parse_requirement.system").version


async def test_graph_stops_at_constraint_gate():
    graph = build_graph(_deps())
    state = initial_state(
        session_id="ses_test1",
        requirement_text="下周早班每班至少 3 人",
        base_problem=load_template("call_center"),
    )
    result = await run_until_gate(graph, state, {"configurable": {"thread_id": "ses_test1"}})
    assert "__interrupt__" in result
    gate = result["__interrupt__"][0].value
    assert gate["gate"] == "constraints"
    assert gate["validation"]["ok"] is True
    # interrupt 停在节点内部，节点里的 stage 写入不会提交，这里只校验 gate 内容
    assert result["stage"] == "validated"


async def test_approving_constraints_reaches_result_gate():
    from langgraph.types import Command

    graph = build_graph(_deps())
    config = {"configurable": {"thread_id": "ses_test2"}}
    state = initial_state(
        session_id="ses_test2",
        requirement_text="下周早班每班至少 3 人",
        base_problem=load_template("call_center"),
    )
    await graph.ainvoke(state, config)
    result = await graph.ainvoke(Command(resume={"decision": "approve"}), config)
    assert "__interrupt__" in result
    assert result["__interrupt__"][0].value["gate"] == "result"
    assert len(result["solution"]["assignments"]) > 0
    assert result["explanation"]["summary"]
    assert result["stage"] == "explained"


async def test_solver_infeasible_surfaces_conflict_indices():
    from langgraph.types import Command

    deps = _deps()
    deps.solver = FakeSolverClient(force_infeasible=True)
    graph = build_graph(deps)
    config = {"configurable": {"thread_id": "ses_test3"}}
    state = initial_state(
        session_id="ses_test3",
        requirement_text="需求翻十倍",
        base_problem=load_template("call_center"),
    )
    await graph.ainvoke(state, config)
    with pytest.raises(InfeasibleError) as exc:
        await graph.ainvoke(Command(resume={"decision": "approve"}), config)
    assert exc.value.details["conflict_indices"] == []
