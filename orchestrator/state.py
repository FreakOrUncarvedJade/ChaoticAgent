from typing import TypedDict

from constraints.dsl.models import ScheduleProblem


class ScheduleState(TypedDict, total=False):
    session_id: str
    requirement_text: str
    scenario_id: str | None
    base_problem: dict
    problem: dict
    validation: dict
    clarifications: list[str]
    prompt_version: str
    review: dict | None
    review_comment: str
    revision_round: int
    locks: list[dict]
    solution: dict | None
    explanation: dict | None
    solve_job_id: str | None
    published_version: int | None
    stage: str
    time_limit_s: float | None
    error: dict | None
    problem_confirmed: bool


def initial_state(
    *,
    session_id: str,
    requirement_text: str,
    base_problem: ScheduleProblem,
    time_limit_s: float | None = None,
    problem_confirmed: bool = False,
) -> ScheduleState:
    return {
        "session_id": session_id,
        "requirement_text": requirement_text,
        "base_problem": base_problem.model_dump(mode="json"),
        "problem": base_problem.model_dump(mode="json"),
        "validation": {},
        "clarifications": [],
        "review": None,
        "review_comment": "",
        "revision_round": 0,
        "locks": [],
        "solution": None,
        "explanation": None,
        "solve_job_id": None,
        "published_version": None,
        "stage": "created",
        "time_limit_s": time_limit_s,
        "problem_confirmed": problem_confirmed,
    }
