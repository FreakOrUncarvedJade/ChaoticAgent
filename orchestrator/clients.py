import asyncio
from datetime import date
from typing import Protocol

import httpx

from common.errors import InfeasibleError, JobTimeoutError, SsaError
from common.trace import trace_headers
from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.solve import solve


class ConstraintClient(Protocol):
    async def validate(self, problem: ScheduleProblem) -> dict: ...
    async def localize(self, problem: ScheduleProblem) -> dict: ...


class SolverClient(Protocol):
    async def solve(
        self,
        problem: ScheduleProblem,
        *,
        locked: list,
        time_limit_s: float,
        reference: list | None = None,
    ) -> dict: ...


def _parse_locked(items: list[dict]) -> list[Assignment]:
    # payload 经 JSON 规范化后日期为字符串，需显式还原为 date。
    return [
        Assignment(
            employee_id=str(item["employee_id"]),
            date=date.fromisoformat(str(item["date"])),
            shift_id=str(item["shift_id"]),
        )
        for item in items
    ]


def _validate(problem: ScheduleProblem) -> dict:
    from constraints.validators.semantics import validate_problem

    return validate_problem(problem).model_dump(mode="json")


def _localize(problem: ScheduleProblem) -> dict:
    from constraints.conflict import localize
    from solver.solve import is_feasible

    return localize(problem, is_feasible)


class FakeConstraintClient:
    async def validate(self, problem: ScheduleProblem) -> dict:
        return await asyncio.to_thread(_validate, problem)

    async def localize(self, problem: ScheduleProblem) -> dict:
        return await asyncio.to_thread(_localize, problem)


class FakeSolverClient:
    def __init__(self, force_infeasible: bool = False) -> None:
        self.force_infeasible = force_infeasible

    async def solve(
        self,
        problem: ScheduleProblem,
        *,
        locked: list,
        time_limit_s: float,
        reference: list | None = None,
    ) -> dict:
        if self.force_infeasible:
            return {
                "status": "infeasible",
                "assignments": [],
                "violations": [],
                "metrics": {},
                "message": "不可行",
            }
        result = await asyncio.to_thread(
            solve,
            problem,
            time_limit_s=time_limit_s,
            locked=_parse_locked(locked),
            reference=_parse_locked(reference or []),
        )
        return result.as_dict()


class HttpConstraintClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    async def validate(self, problem: ScheduleProblem) -> dict:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self.base_url}/v1/validate",
                json={"problem": problem.model_dump(mode="json")},
                headers=trace_headers(),
            )
            resp.raise_for_status()
            return resp.json()

    async def localize(self, problem: ScheduleProblem) -> dict:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{self.base_url}/v1/conflict",
                json={"problem": problem.model_dump(mode="json")},
                headers=trace_headers(),
            )
            resp.raise_for_status()
            return resp.json()


class HttpSolverClient:
    def __init__(self, base_url: str, poll_interval: float = 0.3, deadline_grace_s: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.poll_interval = poll_interval
        self.deadline_grace_s = deadline_grace_s

    async def solve(
        self,
        problem: ScheduleProblem,
        *,
        locked: list,
        time_limit_s: float,
        reference: list | None = None,
    ) -> dict:
        # 已知限制：orchestrator 侧的取消不会传播到 solver 任务，这里不提供取消联动。
        payload = {
            "problem": problem.model_dump(mode="json"),
            "locked": locked,
            "reference": reference or [],
            "time_limit_s": time_limit_s,
        }
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{self.base_url}/v1/solve-jobs", json=payload, headers=trace_headers())
            resp.raise_for_status()
            job_id = resp.json()["job_id"]
            deadline = asyncio.get_running_loop().time() + float(time_limit_s) + self.deadline_grace_s
            while True:
                status_resp = await client.get(
                    f"{self.base_url}/v1/solve-jobs/{job_id}", headers=trace_headers()
                )
                status_resp.raise_for_status()
                body = status_resp.json()
                status = body["status"]
                if status == "succeeded":
                    return body["result"]
                if status == "failed":
                    error = body.get("error") or {}
                    # 不可行是业务结论而非服务故障，需带 details 上抛供编排层定位冲突。
                    if error.get("code") == "infeasible":
                        raise InfeasibleError(
                            error.get("message") or "约束不可行，无法生成排班",
                            details=error.get("details"),
                        )
                    raise SsaError(
                        error.get("message") or "求解服务返回失败",
                        details=error.get("details"),
                    )
                if status in {"cancelled", "timeout"}:
                    return {"status": status, "assignments": [], "metrics": {}}
                if asyncio.get_running_loop().time() >= deadline:
                    raise JobTimeoutError(
                        "等待求解任务结果超时",
                        details={"job_id": job_id, "status": status},
                    )
                await asyncio.sleep(self.poll_interval)
