import warnings
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx
from langchain_core._api.deprecation import LangChainPendingDeprecationWarning

with warnings.catch_warnings():
    # langgraph 0.2 导入时会触发 langchain 的 allowed_objects 弃用提示，与本模块无关。
    warnings.filterwarnings("ignore", category=LangChainPendingDeprecationWarning)
    from langgraph.graph import END, StateGraph
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.types import interrupt

from common.errors import CancelledError as JobCancelledError
from common.errors import InfeasibleError, JobTimeoutError, ReviewRoundsExceeded, ValidationError
from common.trace import trace_span
from constraints.dsl.models import ScheduleProblem
from orchestrator.parse import parse_requirement
from orchestrator.state import ScheduleState
from solver.explain import explain


@dataclass
class Deps:
    llm: object
    constraints: object
    solver: object
    audit: object | None
    settings: object | None
    checkpointer: object | None = None
    graph: object | None = None


def _problem(state: ScheduleState) -> ScheduleProblem:
    return ScheduleProblem.model_validate(state["problem"])


async def intake_node(state: ScheduleState, *, deps: Deps) -> dict:
    return {"stage": "intake"}


async def parse_node(state: ScheduleState, *, deps: Deps) -> dict:
    base = ScheduleProblem.model_validate(state["base_problem"])
    text = state["requirement_text"]
    if state.get("review_comment"):
        text = f"{text}\n上一轮审核意见：{state['review_comment']}"
    outcome = await parse_requirement(text, base, deps.llm)
    return {
        "problem": outcome.problem.model_dump(mode="json"),
        "clarifications": outcome.clarifications,
        "prompt_version": outcome.prompt_version,
        "stage": "parsed",
    }


async def validate_node(state: ScheduleState, *, deps: Deps) -> dict:
    report = await deps.constraints.validate(_problem(state))
    return {"validation": report, "stage": "validated"}


def _route_after_intake(state: ScheduleState) -> str:
    return "validate" if state.get("problem_confirmed") else "parse"


def _route_after_validate(state: ScheduleState) -> str:
    if not state["validation"].get("ok"):
        return "validation_failed"
    return "solve" if state.get("problem_confirmed") else "gate_constraints"


def _max_rounds(deps: Deps) -> int:
    return int(getattr(deps.settings, "max_review_rounds", 3) or 3)


async def validation_failed_node(state: ScheduleState, *, deps: Deps) -> dict:
    raise ValidationError("约束校验未通过", details=state["validation"])


async def gate_constraints_node(state: ScheduleState, *, deps: Deps) -> dict:
    decision = interrupt(
        {
            "gate": "constraints",
            "problem": state["problem"],
            "validation": state["validation"],
            "clarifications": state.get("clarifications", []),
            "revision_round": state.get("revision_round", 0),
        }
    )
    edited = decision.get("edited_problem")
    approved = decision.get("decision") == "approve" and not edited
    return {
        "review": decision,
        "review_comment": decision.get("comment", ""),
        "problem": edited or state["problem"],
        "revision_round": state.get("revision_round", 0) + (0 if approved else 1),
        "stage": "constraints_reviewed",
    }


def _route_after_constraint_gate(state: ScheduleState, *, deps: Deps) -> str:
    review = state["review"]
    if review.get("edited_problem"):
        return "validate"
    if review["decision"] == "approve":
        return "solve"
    if state.get("revision_round", 0) >= _max_rounds(deps):
        return "rounds_exceeded"
    return "parse"


async def rounds_exceeded_node(state: ScheduleState, *, deps: Deps) -> dict:
    raise ReviewRoundsExceeded("审核轮次超过上限，请人工整理需求后重新发起")


async def solve_node(state: ScheduleState, *, deps: Deps) -> dict:
    problem = _problem(state)
    time_limit_s = float(state.get("time_limit_s") or getattr(deps.settings, "solver_max_time_s", 30.0))
    # 重排时以本轮上一版排班为参考表，软目标“尽量少改”只在有参考时生效
    previous = (state.get("solution") or {}).get("assignments") or []
    try:
        payload = await deps.solver.solve(
            problem,
            locked=state.get("locks", []),
            reference=previous,
            time_limit_s=time_limit_s,
        )
    except InfeasibleError:
        # HTTP 客户端直接上抛不可行；仍需本地化冲突约束后再返回给调用方。
        payload = {"status": "infeasible"}
    if payload["status"] == "infeasible":
        # 冲突定位是“尽力而为”的辅助信息：大模型规模下快速解释不可行可能超时，
        # 不能让定位失败掩盖“求解器已判定不可行”这一确定结论。
        try:
            localized = await deps.constraints.localize(problem)
        except (httpx.HTTPError, ValueError):
            localized = {}
        raise InfeasibleError(
            "约束不可行，无法生成排班",
            details={
                "conflict_indices": localized.get("indices", []),
                "messages": localized.get("messages", []),
                "precheck_codes": localized.get("precheck_codes", []),
                "impacts": localized.get("impacts", []),
            },
        )
    if payload["status"] == "timeout":
        raise JobTimeoutError("求解超时，请缩短排班周期或放宽约束后重试", details={"status": "timeout"})
    if payload["status"] == "cancelled":
        raise JobCancelledError("求解已取消", details={"status": "cancelled"})
    return {"solution": payload, "stage": "solved"}


async def explain_node(state: ScheduleState, *, deps: Deps) -> dict:
    from solver.solve import SolveResult

    problem = _problem(state)
    result = SolveResult.model_validate(state["solution"])
    exp = explain(problem, result)
    return {"explanation": exp.model_dump(mode="json"), "stage": "explained"}


async def gate_result_node(state: ScheduleState, *, deps: Deps) -> dict:
    decision = interrupt(
        {
            "gate": "result",
            "solution": state["solution"],
            "explanation": state["explanation"],
            # 结果 gate 同时带上问题定义，供“自然语言改班”在本地复核改动是否满足硬约束。
            "problem": state["problem"],
            "locks": state.get("locks", []),
            "revision_round": state.get("revision_round", 0),
        }
    )
    approved = decision.get("decision") == "approve"
    update = {
        "review": decision,
        "review_comment": decision.get("comment", ""),
        "locks": decision.get("locks", state.get("locks", [])),
        "revision_round": state.get("revision_round", 0) + (0 if approved else 1),
        "stage": "result_reviewed",
    }
    edited = decision.get("edited_solution")
    if approved and edited:
        from solver.solve import SolveResult

        result = SolveResult.model_validate(edited)
        update["solution"] = result.model_dump(mode="json")
        update["explanation"] = explain(_problem(state), result).model_dump(mode="json")
    return update


async def confirmed_rejection_node(state: ScheduleState, *, deps: Deps) -> dict:
    raise ReviewRoundsExceeded(
        "已确认的模板无法在当前流程内自动修复：请返回 AI 助手面板或手动编辑修改模板后重新排班"
    )


def _route_after_result_gate(state: ScheduleState, *, deps: Deps) -> str:
    decision = state["review"]
    if decision.get("decision") == "approve":
        return "publish"
    if state.get("revision_round", 0) >= _max_rounds(deps):
        return "rounds_exceeded"
    if decision.get("locks"):
        return "solve"
    # 已确认的问题没有解析回退路径：无锁驳回直接失败，不能静默重排同一份模板。
    if state.get("problem_confirmed"):
        return "confirmed_rejection"
    return "parse"


async def publish_node(state: ScheduleState, *, deps: Deps) -> dict:
    version = None
    if deps.audit is not None:
        version = await deps.audit.publish(
            session_id=state["session_id"],
            problem=state["problem"],
            solution=state["solution"],
            explanation=state["explanation"],
            actor="admin",
            prompt_version=state.get("prompt_version"),
        )
    return {"published_version": version, "stage": "published"}


INTERRUPT_KEY = "__interrupt__"


class _InterruptAwareGraph:
    """把 langgraph 0.2 仅在 updates 流中出现的 interrupt 事件合并回 values 结果。"""

    def __init__(self, graph: CompiledStateGraph) -> None:
        self._graph = graph

    async def ainvoke(self, input: Any, config: dict | None = None, **kwargs: Any) -> dict:
        chunks = await self._graph.ainvoke(input, config, stream_mode=["values", "updates"], **kwargs)
        values: dict = {}
        interrupts: tuple | None = None
        for mode, payload in chunks:
            if mode == "values":
                values = dict(payload)
            elif mode == "updates" and INTERRUPT_KEY in payload:
                interrupts = payload[INTERRUPT_KEY]
        if interrupts is not None:
            values[INTERRUPT_KEY] = interrupts
        return values


def _traced_node(name: str, action: Any) -> Any:
    """为编排节点统一生成 trace span；节点内部的异常与人工中断照常向上抛出。"""

    async def run(state: ScheduleState, **kwargs: Any) -> Any:
        async with trace_span(f"node.{name}", kind="node", attrs={"stage": state.get("stage", "")}) as span:
            result = await action(state, **kwargs)
            if isinstance(result, dict) and result.get("stage"):
                span.set_attrs({"out_stage": result.get("stage")})
            return result

    return run


def build_graph(deps: Deps) -> _InterruptAwareGraph:
    graph = StateGraph(ScheduleState)
    graph.add_node("intake", _traced_node("intake", partial(intake_node, deps=deps)))
    graph.add_node("parse", _traced_node("parse", partial(parse_node, deps=deps)))
    graph.add_node("validate", _traced_node("validate", partial(validate_node, deps=deps)))
    graph.add_node(
        "validation_failed", _traced_node("validation_failed", partial(validation_failed_node, deps=deps))
    )
    graph.add_node(
        "gate_constraints", _traced_node("gate_constraints", partial(gate_constraints_node, deps=deps))
    )
    graph.add_node(
        "rounds_exceeded", _traced_node("rounds_exceeded", partial(rounds_exceeded_node, deps=deps))
    )
    graph.add_node(
        "confirmed_rejection",
        _traced_node("confirmed_rejection", partial(confirmed_rejection_node, deps=deps)),
    )
    graph.add_node("solve", _traced_node("solve", partial(solve_node, deps=deps)))
    graph.add_node("explain", _traced_node("explain", partial(explain_node, deps=deps)))
    graph.add_node("gate_result", _traced_node("gate_result", partial(gate_result_node, deps=deps)))
    graph.add_node("publish", _traced_node("publish", partial(publish_node, deps=deps)))

    graph.set_entry_point("intake")
    graph.add_conditional_edges(
        "intake", _route_after_intake, {"parse": "parse", "validate": "validate"}
    )
    graph.add_edge("parse", "validate")
    graph.add_conditional_edges(
        "validate",
        _route_after_validate,
        {
            "gate_constraints": "gate_constraints",
            "validation_failed": "validation_failed",
            "solve": "solve",
        },
    )
    graph.add_conditional_edges(
        "gate_constraints",
        partial(_route_after_constraint_gate, deps=deps),
        {
            "solve": "solve",
            "parse": "parse",
            "validate": "validate",
            "rounds_exceeded": "rounds_exceeded",
        },
    )
    graph.add_edge("solve", "explain")
    graph.add_edge("explain", "gate_result")
    graph.add_conditional_edges(
        "gate_result",
        partial(_route_after_result_gate, deps=deps),
        {
            "publish": "publish",
            "solve": "solve",
            "parse": "parse",
            "rounds_exceeded": "rounds_exceeded",
            "confirmed_rejection": "confirmed_rejection",
        },
    )
    graph.add_edge("publish", END)
    graph.add_edge("validation_failed", END)
    graph.add_edge("rounds_exceeded", END)
    graph.add_edge("confirmed_rejection", END)
    if deps.checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        deps.checkpointer = MemorySaver()
    return _InterruptAwareGraph(graph.compile(checkpointer=deps.checkpointer))
