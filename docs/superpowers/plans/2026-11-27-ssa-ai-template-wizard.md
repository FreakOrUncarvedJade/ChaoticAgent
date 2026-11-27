# SSA AI 模板向导 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在工作台增加 LLM 对话式模板向导：理解意图、按缺口提问、生成草稿，确认后直接排班，可选保存为模板。

**Architecture:** 后端新增无状态 `POST /v1/templates/assistant/next`，由代码检测缺口、LLM 生成草稿与最多 3 个问题，Pydantic + 语义校验兜底；启动会话新增 `problem_confirmed` 模式，跳过二次解析与约束审核。前端新增助手面板、草稿预览与 Pinia store，并复用现有模板编辑器做手动修改。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy async、CP-SAT 求解器、Vue 3、Pinia、Vitest、pytest。

**Spec:** `docs/superpowers/specs/2026-11-27-ssa-ai-template-wizard-design.md`

## Global Constraints

- 用户可见文案用简体中文；代码、日志、commit message 用英文。
- TDD：先写失败测试，再实现，再跑测试。
- fail-loud：禁止静默降级；LLM 失败不得自动改用规则解析。
- 不新增第三方依赖；LLM 复用现有 `LlmClient` / `OpenAiLlm`。
- 接口必须登录；`/v1/templates/assistant/next` 每用户 30 次/分钟。
- `problem_confirmed=true` 时 `problem` 必填，且与 `template_id`/`scenario_id`/显式 `template`、`demand_curve=true` 互斥。
- 不把 API Key 写入提示词、日志、响应；草稿上限 64KB。
- 一个任务一个 commit，前缀 `feat:` / `fix:` / `test:` / `chore:` / `docs:`。

## Review Focus

- LLM 只给人数不给名单：占位员工必须带默认时薪/工时并在 `assumptions` 说明。
- 长描述但缺班次/人数：不能 `ready=true`，仍要问 blocking 缺口。
- LLM 返回超过 3 个问题、重复 id、空 prompt：服务端必须截断/去重。
- 已确认 problem 启动：不得再调用解析 LLM，但必须重新校验 problem。
- 真实 LLM 输出不稳定：修复一次仍非法时返回 422，前端提供“转手动编辑”出口。
- 保存模板重名：返回 409，不覆盖、不丢当前草稿。

---

### Task 1: 助手核心（缺口检测 / 提示词 / 草稿校验）

**Files:**
- Create: `common/prompts/template_assistant.system.md`
- Create: `orchestrator/template_assistant.py`
- Test: `orchestrator/tests/test_template_assistant.py`

**Interfaces:**
- Produces:
  - `AssistantRequest(messages, draft, base_template)`
  - `AssistantResponse(reply, questions, draft, gaps, assumptions, ready, validation, assistant_version)`
  - `detect_gaps(problem: ScheduleProblem | None) -> list[AssistantGap]`
  - `async run_assistant(request: AssistantRequest, llm: LlmClient) -> AssistantResponse`

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_template_assistant.py`

```python
import pytest

from common.llm import MockLlm
from constraints.dsl.templates import load_template
from orchestrator.template_assistant import (
    AssistantRequest,
    ChatMessage,
    detect_gaps,
    run_assistant,
)


def test_empty_problem_reports_blocking_gaps():
    gaps = detect_gaps(None)
    blocking = {g.field for g in gaps if g.blocking}
    assert {"horizon", "shifts", "employees"} <= blocking


def test_questions_are_limited_and_deduplicated():
    llm = MockLlm(
        {
            "reply": "请补充信息",
            "questions": [
                {"id": "shifts", "prompt": "几班？", "options": ["两班", "三班"]},
                {"id": "shifts", "prompt": "重复", "options": ["两班"]},
                {"id": "people", "prompt": "几人？", "options": ["5", "8"]},
                {"id": "hours", "prompt": "工时？", "options": ["40"]},
                {"id": "extra", "prompt": "其他？", "options": []},
            ],
            "draft": None,
            "assumptions": [],
        }
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="帮我排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert [q.id for q in response.questions] == ["shifts", "people", "hours"]
    assert response.ready is False
    assert "已知缺口" in llm.calls[0][1]


def test_invalid_llm_draft_is_repaired_once():
    broken = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "oops"}
    good = load_template("call_center").model_dump(mode="json")
    llm = MockLlm(
        [
            {"reply": "先给草稿", "questions": [], "draft": broken, "assumptions": []},
            {"reply": "已修复", "questions": [], "draft": good, "assumptions": ["使用内置呼叫中心数据"]},
        ]
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="呼叫中心排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert len(llm.calls) == 2
    assert response.draft is not None
    assert response.validation is not None and response.validation["ok"] is True
    assert response.assumptions == ["使用内置呼叫中心数据"]


def test_second_invalid_draft_raises_validation_error():
    broken = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "oops"}
    llm = MockLlm(
        [
            {"reply": "坏草稿", "questions": [], "draft": broken, "assumptions": []},
            {"reply": "还是坏", "questions": [], "draft": broken, "assumptions": []},
        ]
    )
    request = AssistantRequest(messages=[ChatMessage(role="user", content="排班")])
    import asyncio

    from common.errors import ValidationError

    with pytest.raises(ValidationError):
        asyncio.run(run_assistant(request, llm))


def test_none_draft_keeps_previous_draft():
    good = load_template("chain_store").model_dump(mode="json")
    llm = MockLlm({"reply": "已了解", "questions": [], "draft": None, "assumptions": []})
    request = AssistantRequest(
        messages=[ChatMessage(role="user", content="继续")], draft=good
    )
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert response.draft is not None
    assert response.draft["template"] == "chain_store"


def test_ready_requires_no_blocking_gap_and_valid_problem():
    good = load_template("chain_store").model_dump(mode="json")
    llm = MockLlm({"reply": "已完成", "questions": [], "draft": good, "assumptions": []})
    request = AssistantRequest(messages=[ChatMessage(role="user", content="门店排班")])
    import asyncio

    response = asyncio.run(run_assistant(request, llm))
    assert response.ready is True
    assert response.validation is not None and response.validation["ok"] is True
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_template_assistant.py -v`
Expected: FAIL，`ModuleNotFoundError: orchestrator.template_assistant`。

- [ ] **Step 3: 写系统提示词** `common/prompts/template_assistant.system.md`

```markdown
你是排班模板助手，只输出 JSON，不要输出 Markdown。

输出字段：
- reply：给用户看的中文回复，简短。
- questions：待确认问题数组，最多 3 个；每个问题必须有 id、prompt、options（2-4 个）、allow_free_text。
- draft：完整或部分 ScheduleProblem JSON；无草稿时可为 null。
- assumptions：本次自动假设的中文说明数组。

规则：
1. 先识别行业，选择最接近的基准模板：call_center、hospital、chain_store；无法判断时从空白开始。
2. 专家式描述（≥200 字，或同时包含班次、人数、约束）直接生成草稿，最多问 1 个确认问题。
3. 只问 blocking 缺口：周期、班次与需求人数、员工、技能/维度可覆盖性。
4. 问题优先给 2-4 个选项，允许自由输入；不要重复已经问过或已回答的问题。
5. 用户只给人数时，生成 E01…EN 占位员工，默认 hourly_cost 使用行业常见值、max_weekly_hours=40，并写入 assumptions。
6. 维度键值只能来自用户输入或当前草稿；新增维度必须先在问题中确认。
7. draft 必须符合 ScheduleProblem 结构，字段不得多余；时间用 HH:MM，星期用 0=周一。
8. 不要编造员工 id 或班次 id；修改已有实体时输出完整对象。
```

- [ ] **Step 4: 实现核心** `orchestrator/template_assistant.py`

```python
import json
from typing import Literal

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from common.errors import ValidationError
from common.llm import LlmClient
from common.prompts import load_prompt
from constraints.dsl.models import ScheduleProblem
from constraints.dsl.templates import TEMPLATE_NAMES, load_template
from constraints.validators.semantics import validate_problem

_SYSTEM = load_prompt("template_assistant.system")
_MAX_QUESTIONS = 3
_MAX_DRAFT_BYTES = 64 * 1024


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AssistantRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)
    draft: dict | None = None
    base_template: str | None = None


class AssistantQuestion(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    prompt: str = Field(min_length=1, max_length=200)
    options: list[str] = Field(default_factory=list)
    allow_free_text: bool = True


class AssistantGap(BaseModel):
    field: str
    label: str
    blocking: bool


class AssistantTurn(BaseModel):
    reply: str = Field(min_length=1, max_length=1000)
    questions: list[AssistantQuestion] = Field(default_factory=list)
    draft: dict | None = None
    assumptions: list[str] = Field(default_factory=list)


class AssistantResponse(BaseModel):
    reply: str
    questions: list[AssistantQuestion]
    draft: dict | None
    gaps: list[AssistantGap]
    assumptions: list[str]
    ready: bool
    validation: dict | None
    assistant_version: str


def _covers(employee, shift) -> bool:
    if set(shift.required_skills) - set(employee.skills):
        return False
    return all(employee.attributes.get(key) == value for key, value in shift.requirements.items())


def detect_gaps(problem: ScheduleProblem | None) -> list[AssistantGap]:
    if problem is None:
        return [
            AssistantGap(field="horizon", label="排班周期", blocking=True),
            AssistantGap(field="shifts", label="班次", blocking=True),
            AssistantGap(field="employees", label="人员", blocking=True),
        ]
    gaps: list[AssistantGap] = []
    if problem.horizon.days < 1:
        gaps.append(AssistantGap(field="horizon", label="排班天数", blocking=True))
    if not problem.shifts:
        gaps.append(AssistantGap(field="shifts", label="班次", blocking=True))
    if not problem.employees:
        gaps.append(AssistantGap(field="employees", label="人员", blocking=True))
    for shift in problem.shifts:
        demand = sum(problem.demand_for(shift, day) for day in problem.dates())
        if demand <= 0:
            gaps.append(AssistantGap(field=f"demand:{shift.id}", label=f"班次 {shift.id} 需求人数", blocking=True))
        if problem.employees and not any(_covers(employee, shift) for employee in problem.employees):
            gaps.append(
                AssistantGap(field=f"coverage:{shift.id}", label=f"班次 {shift.id} 无人满足技能/维度", blocking=True)
            )
    demand_hours = sum(
        problem.hours_of(shift.id) * problem.demand_for(shift, day)
        for shift in problem.shifts
        for day in problem.dates()
    )
    capacity = sum(employee.max_weekly_hours for employee in problem.employees)
    if problem.employees and demand_hours > capacity:
        gaps.append(AssistantGap(field="capacity", label="总工时超过人员容量", blocking=False))
    return gaps


def _draft_report(draft: dict | None) -> tuple[dict | None, ScheduleProblem | None]:
    if draft is None:
        return None, None
    if len(json.dumps(draft, ensure_ascii=False).encode("utf-8")) > _MAX_DRAFT_BYTES:
        raise ValidationError("模板草稿超过 64KB，请精简后重试")
    try:
        problem = ScheduleProblem.model_validate(draft)
    except PydanticValidationError as exc:
        return (
            {
                "ok": False,
                "issues": [
                    {
                        "code": "invalid_schema",
                        "message": "模板结构不合法",
                        "errors": exc.errors(include_url=False),
                    }
                ],
            },
            None,
        )
    report = validate_problem(problem).model_dump(mode="json")
    return report, problem


def _base_payload(request: AssistantRequest) -> dict | None:
    if request.base_template in TEMPLATE_NAMES:
        return load_template(request.base_template).model_dump(mode="json")
    return None


def _prompt(request: AssistantRequest, gaps: list[AssistantGap], report: dict | None) -> str:
    lines = ["对话记录："]
    for message in request.messages:
        lines.append(f"{message.role}: {message.content}")
    lines.append("")
    lines.append("当前草稿：")
    lines.append(json.dumps(request.draft, ensure_ascii=False) if request.draft else "无")
    reference = _base_payload(request)
    lines.append("")
    lines.append("基准模板：")
    lines.append(json.dumps(reference, ensure_ascii=False) if reference else "无")
    lines.append("")
    lines.append("已知缺口：")
    lines.append(json.dumps([gap.model_dump() for gap in gaps], ensure_ascii=False))
    lines.append("")
    lines.append("上一次校验问题：")
    lines.append(json.dumps(report, ensure_ascii=False) if report else "无")
    return "\n".join(lines)


def _limit_questions(questions: list[AssistantQuestion]) -> list[AssistantQuestion]:
    seen: set[str] = set()
    result: list[AssistantQuestion] = []
    for question in questions:
        key = question.id.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        options = [option for option in question.options if option.strip()][:4]
        result.append(
            AssistantQuestion(
                id=key,
                prompt=question.prompt,
                options=options,
                allow_free_text=question.allow_free_text or not options,
            )
        )
        if len(result) == _MAX_QUESTIONS:
            break
    return result


async def run_assistant(request: AssistantRequest, llm: LlmClient) -> AssistantResponse:
    report, problem = _draft_report(request.draft)
    if request.draft is not None and report is not None and not report["ok"] and problem is None:
        raise ValidationError("模板草稿结构不合法", details=report)
    gaps = detect_gaps(problem)
    user = _prompt(request, gaps, report)
    turn = await llm.complete_json(
        system=_SYSTEM.text, user=user, schema=AssistantTurn, temperature=0.2
    )
    draft = turn.draft if turn.draft is not None else request.draft
    report, problem = _draft_report(draft)
    if draft is not None and report is not None and not report["ok"]:
        repair = (
            f"{user}\n\n你上一次的输出未通过校验，请修复后重新输出完整 JSON。\n"
            f"校验错误：{json.dumps(report, ensure_ascii=False)}"
        )
        turn = await llm.complete_json(
            system=_SYSTEM.text, user=repair, schema=AssistantTurn, temperature=0
        )
        draft = turn.draft if turn.draft is not None else draft
        report, problem = _draft_report(draft)
        if draft is None or report is None or not report["ok"]:
            raise ValidationError("AI 生成的模板仍不合法，请改为手动编辑", details=report)
    gaps = detect_gaps(problem)
    ready = (
        problem is not None
        and report is not None
        and bool(report.get("ok"))
        and not any(gap.blocking for gap in gaps)
    )
    return AssistantResponse(
        reply=turn.reply,
        questions=_limit_questions(turn.questions),
        draft=draft,
        gaps=gaps,
        assumptions=turn.assumptions,
        ready=ready,
        validation=report,
        assistant_version=_SYSTEM.version,
    )
```

- [ ] **Step 5: 运行测试**

Run: `python -m pytest orchestrator/tests/test_template_assistant.py -v`
Expected: 全部 PASS。

- [ ] **Step 6: Commit**

```bash
git add common/prompts/template_assistant.system.md orchestrator/template_assistant.py orchestrator/tests/test_template_assistant.py
git commit -m "feat: add AI template assistant core"
```

---

### Task 2: 助手接口与限流

**Files:**
- Create: `orchestrator/assistant_api.py`
- Modify: `orchestrator/service.py`（`include_router`）
- Test: `orchestrator/tests/test_assistant_api.py`

**Interfaces:**
- Consumes: Task 1 的 `AssistantRequest` / `run_assistant`。
- Produces: `POST /v1/templates/assistant/next`，返回 Task 1 的 `AssistantResponse`。

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_assistant_api.py`

```python
import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.llm import MockLlm
from common.models import User
from common.security import hash_password
from orchestrator import auth
from orchestrator.assistant_api import reset_assistant_rate_limit
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    original_deps = getattr(app.state, "deps", None)
    app.state.deps = type("Deps", (), {"llm": MockLlm({"reply": "请补充班次", "questions": [{"id": "shifts", "prompt": "几班？", "options": ["两班"]}], "draft": None, "assumptions": []})})()
    auth.reset_login_rate_limit()
    reset_assistant_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    app.state.deps = original_deps
    reset_assistant_rate_limit()


async def test_assistant_requires_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/v1/templates/assistant/next", json={"messages": [{"role": "user", "content": "排班"}]})
        assert resp.status_code == 401
    app.dependency_overrides.clear()


async def test_assistant_returns_questions(client):
    resp = await client.post(
        "/v1/templates/assistant/next",
        json={"messages": [{"role": "user", "content": "帮我给咖啡店排班"}], "draft": None},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"] == "请补充班次"
    assert body["questions"][0]["id"] == "shifts"
    assert body["ready"] is False


async def test_assistant_rejects_oversized_draft(client):
    payload = {
        "messages": [{"role": "user", "content": "排班"}],
        "draft": {"big": "x" * 70000},
    }
    resp = await client.post("/v1/templates/assistant/next", json=payload)
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation_error"


async def test_assistant_rate_limits_per_user(client):
    payload = {"messages": [{"role": "user", "content": "排班"}], "draft": None}
    for _ in range(30):
        assert (await client.post("/v1/templates/assistant/next", json=payload)).status_code == 200
    resp = await client.post("/v1/templates/assistant/next", json=payload)
    assert resp.status_code == 429
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_assistant_api.py -v`
Expected: FAIL，`ModuleNotFoundError: orchestrator.assistant_api`。

- [ ] **Step 3: 实现** `orchestrator/assistant_api.py`

```python
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from common.llm import LlmClient
from common.models import User
from orchestrator.auth import current_user
from orchestrator.template_assistant import AssistantRequest, AssistantResponse, run_assistant

router = APIRouter(prefix="/v1/templates/assistant", tags=["assistant"])
UserDep = Annotated[User, Depends(current_user)]

_LIMIT = 30
_WINDOW_S = 60.0
_attempts: dict[str, list[float]] = {}


def reset_assistant_rate_limit() -> None:
    _attempts.clear()


def _check_rate_limit(user_id: str) -> None:
    now = time.monotonic()
    stamps = [stamp for stamp in _attempts.get(user_id, []) if now - stamp < _WINDOW_S]
    if len(stamps) >= _LIMIT:
        _attempts[user_id] = stamps
        raise HTTPException(status_code=429, detail="AI 助手请求过于频繁，请稍后再试")
    stamps.append(now)
    _attempts[user_id] = stamps


@router.post("/next", response_model=AssistantResponse)
async def next_turn(
    body: AssistantRequest, request: Request, user: UserDep
) -> AssistantResponse:
    _check_rate_limit(user.id)
    deps = request.app.state.deps
    llm: LlmClient = deps.llm
    return await run_assistant(body, llm)
```

`service.py` 的 `app.include_router(template_api.router)` 之前加入：

```python
app.include_router(assistant_api.router)
```

并在文件顶部导入：

```python
from orchestrator import assistant_api
```

- [ ] **Step 4: 运行测试**

Run: `python -m pytest orchestrator/tests/test_assistant_api.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add orchestrator/assistant_api.py orchestrator/service.py orchestrator/tests/test_assistant_api.py
git commit -m "feat: expose AI template assistant endpoint"
```

---

### Task 3: 确认后跳过解析直接排班

**Files:**
- Modify: `orchestrator/state.py:6-54`
- Modify: `orchestrator/pipeline.py:43-63, 222-242`
- Modify: `orchestrator/service.py:43-57, 238-292`
- Test: `orchestrator/tests/test_start_confirmed.py`

**Interfaces:**
- Consumes: Task 1/2 的草稿 payload。
- Produces: `StartIn.problem`、`StartIn.problem_confirmed`；state 字段 `problem_confirmed`。

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_start_confirmed.py`

```python
import copy

import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.models import ScheduleSession, User
from common.security import hash_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _payload(client: httpx.AsyncClient) -> dict:
    return (await client.get("/v1/templates/call_center")).json()["payload"]


async def test_confirmed_problem_starts_without_parse(client, session):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
        },
    )
    assert resp.status_code in {200, 201, 202}
    session_id = resp.json()["session_id"]
    record = await session.get(ScheduleSession, session_id)
    assert record is not None
    assert record.base_problem["shifts"] == payload["shifts"]


async def test_confirmed_problem_requires_problem(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "AI 生成模板", "problem_confirmed": True},
    )
    assert resp.status_code == 400


async def test_confirmed_problem_rejects_template_id(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "template_id": "tpl_x",
        },
    )
    assert resp.status_code == 400


async def test_confirmed_problem_rejects_invalid_payload(client):
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "bad"},
            "problem_confirmed": True,
        },
    )
    assert resp.status_code == 400


def test_confirmed_problem_skips_parse_and_constraint_gate():
    from orchestrator.pipeline import _route_after_intake, _route_after_validate

    assert _route_after_intake({"problem_confirmed": True}) == "validate"
    assert _route_after_intake({"problem_confirmed": False}) == "parse"
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": True}) == "solve"
    )
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": False})
        == "gate_constraints"
    )
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_start_confirmed.py -v`
Expected: FAIL，`problem` 字段被忽略或 422。

- [ ] **Step 3: 实现 state 与图路由**

`orchestrator/state.py` 的 `ScheduleState` 加一行：

```python
    problem_confirmed: bool
```

`initial_state` 签名加参数并写入 state：

```python
    problem_confirmed: bool = False,
```

```python
        "problem_confirmed": problem_confirmed,
```

`orchestrator/pipeline.py` 新增并替换路由：

```python
def _route_after_intake(state: ScheduleState) -> str:
    return "validate" if state.get("problem_confirmed") else "parse"


def _route_after_validate(state: ScheduleState) -> str:
    if not state["validation"].get("ok"):
        return "validation_failed"
    return "solve" if state.get("problem_confirmed") else "gate_constraints"
```

```python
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
```

- [ ] **Step 4: 实现 StartIn 与启动逻辑**

`service.py` 的 `StartIn` 追加：

```python
    problem: dict | None = None
    problem_confirmed: bool = False
```

`start_session` 开头加入：

```python
    if body.problem_confirmed and body.problem is None:
        raise ValidationError("problem_confirmed=true 时必须提供 problem")
    if body.problem is not None and not body.problem_confirmed:
        raise ValidationError("提供 problem 时必须同时设置 problem_confirmed=true")
    if body.problem is not None:
        if body.template_id or body.scenario_id or "template" in body.model_fields_set:
            raise ValidationError("problem 不能与 template_id/scenario_id/template 同时使用")
        if body.demand_curve:
            raise ValidationError("已确认模板不能同时启用 demand_curve")
```

原 `preload` / `_load_problem` 替换为：

```python
    if body.problem is not None:
        try:
            base = ScheduleProblem.model_validate(body.problem)
        except PydanticValidationError as exc:
            raise ValidationError(
                "已确认模板不是合法的排班问题",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        preload = None
    else:
        preload = await _resolve_preload(session, body)
        base = await _load_problem(
            body.scenario_id,
            body.template,
            demand_curve=body.demand_curve,
            arrival_scale=body.arrival_scale,
            preload=preload,
        )
```

`create_job` 的 `initial_state(...)` 加：

```python
                problem_confirmed=body.problem_confirmed,
```

并在 `service.py` 顶部确保导入：

```python
from pydantic import ValidationError as PydanticValidationError
from constraints.dsl.models import ScheduleProblem
```

- [ ] **Step 5: 运行测试**

Run: `python -m pytest orchestrator/tests/test_start_confirmed.py -v`
Expected: 全部 PASS。

- [ ] **Step 6: Commit**

```bash
git add orchestrator/state.py orchestrator/pipeline.py orchestrator/service.py orchestrator/tests/test_start_confirmed.py
git commit -m "feat: start confirmed problems without re-parsing"
```

---

### Task 4: 前端助手面板与预览

**Files:**
- Modify: `frontend/src/types.ts`
- Modify: `frontend/src/api/client.ts:57-67`
- Modify: `frontend/src/stores/session.ts:151-170`
- Create: `frontend/src/stores/assistant.ts`
- Create: `frontend/src/stores/draftHandoff.ts`
- Create: `frontend/src/components/AiTemplatePanel.vue`
- Create: `frontend/src/components/TemplateDraftPreview.vue`
- Modify: `frontend/src/views/ScheduleView.vue:1-119`
- Test: `frontend/src/stores/assistant.test.ts`
- Test: `frontend/src/stores/draftHandoff.test.ts`

**Interfaces:**
- Produces: `useAssistantStore`（send/answer/reset）、`AiTemplatePanel`、`TemplateDraftPreview`。
- Consumes: Task 2 接口、Task 3 `problem_confirmed`。

- [ ] **Step 1: 写失败测试** `frontend/src/stores/assistant.test.ts`

```ts
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useAssistantStore } from "./assistant";
import * as api from "../api/client";

vi.mock("../api/client", () => ({
  assistantNext: vi.fn(),
}));

describe("assistant store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.assistantNext).mockReset();
  });

  it("sends a message and stores questions and draft", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue({
      reply: "还需要班次",
      questions: [{ id: "shifts", prompt: "几班？", options: ["两班", "三班"], allow_free_text: true }],
      draft: null,
      gaps: [{ field: "shifts", label: "班次", blocking: true }],
      assumptions: [],
      ready: false,
      validation: null,
      assistant_version: "1",
    });
    const store = useAssistantStore();
    await store.send("咖啡店排班");
    expect(api.assistantNext).toHaveBeenCalledTimes(1);
    expect(store.messages).toHaveLength(2);
    expect(store.questions[0].id).toBe("shifts");
    expect(store.ready).toBe(false);
  });

  it("reset clears messages and draft", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue({
      reply: "继续",
      questions: [],
      draft: null,
      gaps: [],
      assumptions: [],
      ready: false,
      validation: null,
      assistant_version: "1",
    });
    const store = useAssistantStore();
    await store.send("排班");
    store.reset();
    expect(store.messages).toHaveLength(0);
    expect(store.draft).toBeNull();
  });
});
```

`frontend/src/stores/draftHandoff.test.ts`：

```ts
import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useDraftHandoffStore } from "./draftHandoff";

describe("draft handoff store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("hands the payload over once", () => {
    const store = useDraftHandoffStore();
    const payload = { template: "custom" } as never;
    store.set({ name: "AI生成-测试", payload });
    expect(store.take()?.name).toBe("AI生成-测试");
    expect(store.take()).toBeNull();
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd frontend; npm run test:unit -- src/stores/assistant.test.ts`
Expected: FAIL，找不到 `./assistant`。

- [ ] **Step 3: 类型与 API**

`frontend/src/types.ts` 追加：

```ts
export interface AssistantMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantQuestion {
  id: string;
  prompt: string;
  options: string[];
  allow_free_text: boolean;
}

export interface AssistantGap {
  field: string;
  label: string;
  blocking: boolean;
}

export interface AssistantResponse {
  reply: string;
  questions: AssistantQuestion[];
  draft: ScheduleProblemPayload | null;
  gaps: AssistantGap[];
  assumptions: string[];
  ready: boolean;
  validation: ValidationReport | null;
  assistant_version: string;
}
```

`client.ts` 在现有 type 导入中加入 `AssistantResponse`，并追加：

```ts
export function assistantNext(body: {
  messages: { role: "user" | "assistant"; content: string }[];
  draft: ScheduleProblemPayload | null;
  base_template?: string;
}) {
  return request<AssistantResponse>("/v1/templates/assistant/next", {
    method: "POST",
    body: JSON.stringify(body),
  });
}
```

`startSession` 的 body 类型追加：

```ts
  problem?: ScheduleProblemPayload;
  problem_confirmed?: boolean;
```

`session.ts` 的 `start` 参数改为：

```ts
    opts: {
      template?: string;
      template_id?: string;
      problem?: ScheduleProblemPayload;
      problem_confirmed?: boolean;
    } = { template: "call_center" },
```

并 import `ScheduleProblemPayload`。

- [ ] **Step 4: Store 实现**

`frontend/src/stores/assistant.ts`：

```ts
import { computed, ref } from "vue";
import { defineStore } from "pinia";
import * as api from "../api/client";
import type {
  AssistantMessage,
  AssistantQuestion,
  AssistantResponse,
  ScheduleProblemPayload,
} from "../types";

function toMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export const useAssistantStore = defineStore("assistant", () => {
  const messages = ref<AssistantMessage[]>([]);
  const questions = ref<AssistantQuestion[]>([]);
  const draft = ref<ScheduleProblemPayload | null>(null);
  const gaps = ref<AssistantResponse["gaps"]>([]);
  const assumptions = ref<string[]>([]);
  const ready = ref(false);
  const validation = ref<AssistantResponse["validation"]>(null);
  const loading = ref(false);
  const error = ref("");

  const blockingGaps = computed(() => gaps.value.filter((gap) => gap.blocking));

  async function send(content: string): Promise<void> {
    const text = content.trim();
    if (!text || loading.value) return;
    messages.value.push({ role: "user", content: text });
    loading.value = true;
    error.value = "";
    try {
      const resp = await api.assistantNext({
        messages: messages.value,
        draft: draft.value,
      });
      messages.value.push({ role: "assistant", content: resp.reply });
      questions.value = resp.questions;
      draft.value = resp.draft;
      gaps.value = resp.gaps;
      assumptions.value = resp.assumptions;
      ready.value = resp.ready;
      validation.value = resp.validation;
    } catch (e) {
      error.value = toMessage(e);
    } finally {
      loading.value = false;
    }
  }

  function reset(): void {
    messages.value = [];
    questions.value = [];
    draft.value = null;
    gaps.value = [];
    assumptions.value = [];
    ready.value = false;
    validation.value = null;
    error.value = "";
  }

  return {
    messages,
    questions,
    draft,
    gaps,
    blockingGaps,
    assumptions,
    ready,
    validation,
    loading,
    error,
    send,
    reset,
  };
});
```

若 `utils/errors` 不存在，使用 `String((e as Error).message || e)` 替代 `toMessage`。

- [ ] **Step 5: 面板与预览组件**

`TemplateDraftPreview.vue`：

```vue
<script setup lang="ts">
import type { AssistantResponse, ScheduleProblemPayload } from "../types";

defineProps<{
  draft: ScheduleProblemPayload | null;
  gaps: AssistantResponse["gaps"];
  validation: AssistantResponse["validation"];
  assumptions: string[];
}>();
</script>

<template>
  <div v-if="draft" class="preview">
    <div class="row">
      <span>周期</span>
      <strong>{{ draft.horizon.start }} · {{ draft.horizon.days }} 天</strong>
    </div>
    <div class="row">
      <span>班次 / 人员</span>
      <strong>{{ draft.shifts.length }} 班 / {{ draft.employees.length }} 人</strong>
    </div>
    <div class="row">
      <span>约束</span>
      <strong>{{ draft.constraints.length }} 条</strong>
    </div>
    <ul v-if="gaps.length" class="gaps">
      <li v-for="gap in gaps" :key="gap.field" :class="{ blocking: gap.blocking }">
        {{ gap.label }}{{ gap.blocking ? "（必须补充）" : "（建议调整）" }}
      </li>
    </ul>
    <ul v-if="assumptions.length" class="assumptions">
      <li v-for="item in assumptions" :key="item">{{ item }}</li>
    </ul>
    <p v-if="validation && !validation.ok" class="error">
      模板校验未通过，请继续补充或转手动编辑。
    </p>
  </div>
  <p v-else class="empty">描述业务后，这里会出现模板预览。</p>
</template>

<style scoped>
.preview { display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.row { display: flex; justify-content: space-between; gap: 12px; }
.gaps, .assumptions { margin: 0; padding-left: 18px; color: #b45309; }
.gaps .blocking { color: #b91c1c; }
.error { color: #b91c1c; }
.empty { color: var(--muted); font-size: 13px; }
</style>
```

`AiTemplatePanel.vue`：

```vue
<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { useAssistantStore } from "../stores/assistant";
import { useSessionStore } from "../stores/session";
import { useTemplatesStore } from "../stores/templates";
import { useToastStore } from "../stores/toast";
import { useDraftHandoffStore } from "../stores/draftHandoff";
import TemplateDraftPreview from "./TemplateDraftPreview.vue";

const assistant = useAssistantStore();
const session = useSessionStore();
const templates = useTemplatesStore();
const toast = useToastStore();
const handoff = useDraftHandoffStore();
const router = useRouter();
const input = ref("");
const saveName = ref("");

const canConfirm = computed(
  () => Boolean(assistant.draft) && assistant.ready && assistant.validation?.ok === true,
);
const defaultName = computed(() => {
  const now = new Date();
  const mmdd = `${String(now.getMonth() + 1).padStart(2, "0")}${String(now.getDate()).padStart(2, "0")}`;
  return `AI生成-${assistant.draft?.template || "custom"}-${mmdd}`;
});

async function onSend(): Promise<void> {
  const text = input.value;
  input.value = "";
  await assistant.send(text);
}

async function onAnswer(questionId: string, value: string): Promise<void> {
  if (!value) return;
  await assistant.send(`${questionId}: ${value}`);
}

async function onConfirm(): Promise<void> {
  if (!assistant.draft || !canConfirm.value) return;
  const lastUser = [...assistant.messages].reverse().find((m) => m.role === "user");
  await session.start(lastUser?.content || "AI 生成模板", {
    problem: assistant.draft,
    problem_confirmed: true,
  });
}

async function onSave(): Promise<void> {
  if (!assistant.draft) return;
  try {
    await templates.create(saveName.value.trim() || defaultName.value, assistant.draft);
    toast.push("success", "模板已保存");
  } catch (e) {
    toast.push("error", String((e as Error).message || e));
  }
}

function onManual(): void {
  if (!assistant.draft) return;
  handoff.set({ name: saveName.value.trim() || defaultName.value, payload: assistant.draft });
  void router.push("/templates");
}
</script>

<template>
  <div class="assistant">
    <div class="messages">
      <p v-if="!assistant.messages.length" class="hint">
        描述业务即可，例如“咖啡店 8 人，早班 9-17 点、晚班 13-21 点，每班 2 人”。
      </p>
      <p v-for="(message, index) in assistant.messages" :key="index" :class="message.role">
        {{ message.content }}
      </p>
    </div>
    <div v-for="question in assistant.questions" :key="question.id" class="question">
      <span>{{ question.prompt }}</span>
      <button v-for="option in question.options" :key="option" type="button" @click="onAnswer(question.id, option)">
        {{ option }}
      </button>
      <input
        v-if="question.allow_free_text"
        :placeholder="`输入${question.id}`"
        @keyup.enter="onAnswer(question.id, ($event.target as HTMLInputElement).value)"
      />
    </div>
    <TemplateDraftPreview
      :draft="assistant.draft"
      :gaps="assistant.gaps"
      :validation="assistant.validation"
      :assumptions="assistant.assumptions"
    />
    <form class="composer" @submit.prevent="onSend">
      <input v-model="input" :disabled="assistant.loading" placeholder="继续描述或修改，例如：夜班改成 2 人" />
      <button type="submit" :disabled="assistant.loading || !input.trim()">
        {{ assistant.loading ? "思考中…" : "发送" }}
      </button>
    </form>
    <p v-if="assistant.error" class="error">{{ assistant.error }}</p>
    <div class="confirm">
      <input v-model="saveName" :placeholder="defaultName" />
      <button type="button" :disabled="!assistant.draft" @click="onSave">保存为模板</button>
      <button type="button" :disabled="!assistant.draft" @click="onManual">转手动编辑</button>
      <button type="button" class="primary" :disabled="!canConfirm || session.starting" @click="onConfirm">
        确认并排班
      </button>
    </div>
  </div>
</template>

<style scoped>
.assistant { display: flex; flex-direction: column; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); font-size: 13px; }
.messages { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow: auto; }
.messages .user { align-self: flex-end; background: var(--surface-alt); padding: 6px 10px; border-radius: 8px; }
.messages .assistant { background: transparent; color: var(--muted); }
.hint { color: var(--muted); }
.question { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.question button, .composer button, .confirm button { padding: 5px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); cursor: pointer; }
.composer { display: flex; gap: 8px; }
.composer input, .confirm input, .question input { flex: 1; min-width: 120px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.confirm { display: flex; flex-wrap: wrap; gap: 8px; }
.confirm .primary { border-color: var(--primary); background: var(--primary); color: var(--primary-contrast); font-weight: 600; }
button:disabled { opacity: 0.5; cursor: not-allowed; }
.error { color: #b91c1c; }
</style>
```

`frontend/src/stores/draftHandoff.ts`：

```ts
import { ref } from "vue";
import { defineStore } from "pinia";
import type { ScheduleProblemPayload } from "../types";

export const useDraftHandoffStore = defineStore("draftHandoff", () => {
  const pending = ref<{ name: string; payload: ScheduleProblemPayload } | null>(null);

  function set(value: { name: string; payload: ScheduleProblemPayload }): void {
    pending.value = value;
  }

  function take(): { name: string; payload: ScheduleProblemPayload } | null {
    const value = pending.value;
    pending.value = null;
    return value;
  }

  return { pending, set, take };
});
```

- [ ] **Step 6: 接入工作台**

`ScheduleView.vue` 的模板下拉加：

```html
          <optgroup label="AI">
            <option value="ai">AI 对话生成</option>
          </optgroup>
```

需求文本框加 `v-if="selected !== 'ai'"`；开始按钮加 `v-if="selected !== 'ai'"`；表单下方加：

```html
    <AiTemplatePanel v-if="selected === 'ai'" />
```

并在 script 中把第 2 行改为并加入助手：

```ts
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AiTemplatePanel from "../components/AiTemplatePanel.vue";
import { useAssistantStore } from "../stores/assistant";

const assist = useAssistantStore();

watch(selected, () => {
  if (selected.value !== "ai") assist.reset();
});
```

- [ ] **Step 7: 运行测试与构建**

Run: `cd frontend; npm run test:unit; npm run build`
Expected: 测试通过，构建成功。

- [ ] **Step 8: Commit**

```bash
git add frontend/src/types.ts frontend/src/api/client.ts frontend/src/stores/session.ts frontend/src/stores/assistant.ts frontend/src/stores/draftHandoff.ts frontend/src/components/AiTemplatePanel.vue frontend/src/components/TemplateDraftPreview.vue frontend/src/views/ScheduleView.vue frontend/src/stores/assistant.test.ts
git commit -m "feat: add AI template assistant panel"
```

---

### Task 5: 手动编辑交接与模板保存

**Files:**
- Modify: `frontend/src/views/TemplatesPage.vue:1-15, 529-531`

**Interfaces:**
- Consumes: Task 4 的 `useDraftHandoffStore`。
- Produces: 打开模板页时自动进入编辑态并载入 AI 草稿。

说明：这里用 Pinia 交接复用现有编辑器，替代把整块编辑区抽成新组件，避免大范围搬移带来的回归风险；用户看到的“转手动编辑”行为与 spec 一致。

- [ ] **Step 1: 模板页接收草稿**

`TemplatesPage.vue` 顶部导入：

```ts
import { useDraftHandoffStore } from "../stores/draftHandoff";
```

```ts
const handoff = useDraftHandoffStore();
```

替换 `onMounted`：

```ts
onMounted(async () => {
  await store.load().catch((e: unknown) => toast.push("error", message(e)));
  const pending = handoff.take();
  if (!pending) return;
  draft.value = clonePayload(pending.payload);
  name.value = pending.name;
  editingId.value = null;
  resetEditorState();
  notice.value = "已载入 AI 草稿，请确认名称与内容后保存。";
  mode.value = "edit";
});
```

- [ ] **Step 2: 运行前端测试与构建**

Run: `cd frontend; npm run test:unit; npm run build`
Expected: 通过（`draftHandoff.test.ts` 已在 Task 4 覆盖交接 store）。

同时确认保存重名不覆盖：

Run: `python -m pytest orchestrator/tests/test_template_api.py::test_duplicate_name_is_conflict_case_insensitively -q`
Expected: PASS（409），前端保存失败时只提示错误、不清空当前草稿。

- [ ] **Step 3: Commit**

```bash
git add frontend/src/views/TemplatesPage.vue
git commit -m "feat: open AI drafts in the template editor"
```

---

### Task 6: 真实 LLM 集成测试与验证

**Files:**
- Modify: `pyproject.toml`（pytest markers）
- Create: `orchestrator/tests/test_assistant_real_llm.py`
- Modify: `README.md`（AI 模板向导与测试说明）

**Interfaces:**
- Consumes: Task 1 的 `run_assistant`、现有 `OpenAiLlm` 与 `.env` 配置。
- Produces: `pytest -m llm` 可运行的真实模型用例。

- [ ] **Step 1: 注册 marker**

`pyproject.toml` 的 `[tool.pytest.ini_options]` 加入：

```toml
markers = [
    "llm: tests that call a real LLM provider (opt-in, requires API key)",
]
```

- [ ] **Step 2: 写真实 LLM 测试** `orchestrator/tests/test_assistant_real_llm.py`

```python
import pytest

from common.config import get_settings
from common.llm import OpenAiLlm
from constraints.dsl.models import ScheduleProblem
from constraints.validators.semantics import validate_problem
from orchestrator.template_assistant import AssistantRequest, ChatMessage, run_assistant

pytestmark = pytest.mark.llm


def _llm() -> OpenAiLlm:
    cfg = get_settings()
    if not cfg.llm_api_key:
        pytest.skip("missing SSA_LLM_API_KEY / DASHSCOPE_API_KEY")
    return OpenAiLlm(
        base_url=cfg.llm_base_url,
        api_key=cfg.llm_api_key,
        model=cfg.llm_model,
        timeout_s=cfg.llm_timeout_s,
        provider=cfg.llm_provider,
    )


def _request(text: str, **kwargs) -> AssistantRequest:
    return AssistantRequest(messages=[ChatMessage(role="user", content=text)], **kwargs)


@pytest.mark.asyncio
async def test_real_llm_novice_asks_questions():
    response = await run_assistant(_request("我们是一家咖啡店，想给店员排班"), _llm())
    assert 1 <= len(response.questions) <= 3
    assert response.ready is False
    assert all(question.prompt.strip() for question in response.questions)
    assert all(question.options or question.allow_free_text for question in response.questions)


@pytest.mark.asyncio
async def test_real_llm_expert_produces_valid_draft():
    text = (
        "连锁门店，2026-12-07 起 7 天，两班：早班 09:00-17:00、晚班 13:00-21:00，"
        "每班 2 人，周末晚班 3 人；8 名员工，每人每周最多 40 小时，班间至少休息 12 小时。"
    )
    response = await run_assistant(_request(text, base_template="chain_store"), _llm())
    assert response.draft is not None
    problem = ScheduleProblem.model_validate(response.draft)
    assert validate_problem(problem).model_dump()["ok"] is True
    assert len(problem.shifts) >= 2
    assert len(problem.employees) >= 2
    assert len(response.questions) <= 1


@pytest.mark.asyncio
async def test_real_llm_headcount_only_creates_placeholder_employees():
    response = await run_assistant(
        _request("咖啡店有 8 名员工，两班，每班 2 人", base_template="chain_store"),
        _llm(),
    )
    assert response.draft is not None
    assert len(response.draft["employees"]) >= 8
    assert response.assumptions


@pytest.mark.asyncio
async def test_real_llm_multiturn_reduces_gaps():
    llm = _llm()
    first = await run_assistant(_request("帮我给门店排班"), llm)
    assert not first.ready
    if not first.questions:
        pytest.skip("model asked no questions on the first turn")
    answer = first.questions[0].options[0] if first.questions[0].options else "每天两班，每班 2 人"
    messages = [
        ChatMessage(role="user", content="帮我给门店排班"),
        ChatMessage(role="assistant", content=first.reply),
        ChatMessage(role="user", content=answer),
    ]
    second = await run_assistant(
        AssistantRequest(messages=messages, draft=first.draft, base_template="chain_store"), llm
    )
    assert second.draft is not None
    assert second.ready or len(second.gaps) <= len(first.gaps)


@pytest.mark.asyncio
async def test_real_llm_edits_evening_demand():
    llm = _llm()
    first = await run_assistant(
        _request("连锁门店两班，早班 09:00-17:00、晚班 13:00-21:00，每班 2 人", base_template="chain_store"),
        llm,
    )
    assert first.draft is not None
    messages = [
        ChatMessage(role="user", content="连锁门店两班，每班 2 人"),
        ChatMessage(role="assistant", content=first.reply),
        ChatMessage(role="user", content="把晚班人数改成 3 人"),
    ]
    second = await run_assistant(
        AssistantRequest(messages=messages, draft=first.draft), llm
    )
    assert second.draft is not None
    evening = next(
        shift
        for shift in second.draft["shifts"]
        if shift["id"] == "evening" or shift["start"] == "13:00"
    )
    assert evening["demand"] == 3
```

- [ ] **Step 3: 先跑离线套件**

Run: `python -m pytest -q -m "not llm"`
Expected: 全部 PASS（真实 LLM 用例被排除）。

- [ ] **Step 4: 真实调用 LLM**

Run: `python -m pytest orchestrator/tests/test_assistant_real_llm.py -v -m llm`
Expected: 5 个用例 PASS；若模型输出不稳定，按断言调整提示词后重跑，不得删除用例。

- [ ] **Step 5: README 补说明**

在 README 的测试章节加入：

```markdown
### AI 模板向导测试

离线套件默认跳过真实模型：

    python -m pytest -q -m "not llm"

发布前使用 .env 中的 DashScope/OpenAI 配置运行真实 LLM 用例：

    python -m pytest orchestrator/tests/test_assistant_real_llm.py -v -m llm
```

- [ ] **Step 6: 全量验证**

Run:

```bash
python -m pytest -q -m "not llm"
python -m ruff check common constraints solver data_service evalsvc orchestrator scripts
cd frontend; npm run test:unit; npm run build
```

Expected: 全部通过。

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml orchestrator/tests/test_assistant_real_llm.py README.md
git commit -m "test: add real LLM coverage for the template assistant"
```
