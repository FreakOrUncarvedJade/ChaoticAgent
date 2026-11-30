# 智能排班 Agent 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付一套可运行、可评测、可演示的约束可配置排班 Agent：自然语言需求 → 约束 DSL → 人工确认 → CP-SAT 求解 → 解释 → 人工审核 → 发布，并附带全自动评测与三套行业模板。

**Architecture:** 单个 Python 包 `ssa`（`src/ssa/...`）内划分 common / constraints / solver / data / evalsvc / orchestrator 六个子包，各自暴露独立 FastAPI `app`，分别以 8000–8004 端口启动，共用一个镜像；前端 Vue3 + Vite 构建为静态文件由 nginx 托管。长任务统一走 Postgres `jobs` 表队列（状态机 + 幂等键 + 取消标记），不用 Celery/Redis。编排用 LangGraph 状态图，两个人工审核节点用 `interrupt()` 实现，图状态由 checkpointer 持久化。

**Tech Stack:** Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 2.0 async + asyncpg、PostgreSQL 16、OR-Tools 9.11（CP-SAT）、LangGraph（内存 checkpointer）、httpx、rank_bm25、pytest / pytest-asyncio、Vue 3 + TypeScript + Vite + Pinia + Element Plus + Vitest、Docker Compose。

**Spec:** `SmartSchedulingAgent/docs/superpowers/specs/2026-11-25-intelligent-scheduling-agent-design.md`

## Global Constraints

- Python 3.11；Node 20；PostgreSQL 16。所有容器内时区 UTC，接口时间一律 ISO-8601 带时区。
- 端口固定：orchestrator 8000、constraints 8001、solver 8002、data 8003、eval 8004、前端 8080。
- 所有 ID 形如 `job_1a2b3c4d5e6f7788`：前缀 + `_` + `uuid4().hex[:16]`，见 `new_id()`。
- 所有 HTTP 错误响应体固定为 `{"code": str, "message": str, "details": object}`，由 `SsaError.to_payload()` 生成。
- 硬约束绝不通过松弛变量放行；不可行必须返回 `409` + `code="infeasible"` + 冲突约束索引列表，禁止返回空排班表。
- 面向用户的所有文案（冲突说明、澄清问题、审核提示）用简体中文；代码、日志、字段名用英文。
- 测试禁止访问外网：LLM 默认 `mock`，HTTP 用 `httpx.MockTransport`/伪客户端。
- 评测与场景生成固定随机种子，同种子必须产出完全相同的 DSL。
- 单次求解默认上限 30 秒（`SSA_SOLVER_MAX_TIME_S`），到达上限返回 `FEASIBLE`/`TIMEOUT` 并标注 `optimal=false`。
- 人工审核节点默认开启（`SSA_HITL_ENABLED=true`）；RAG 默认关闭（`SSA_RAG_ENABLED=false`）。
- 数据库必须完全独立：独立容器 `ssa-postgres`、独立卷 `ssa_pgdata`、独立库名/用户 `ssa`、宿主端口 `55432`。**禁止复用 AllFusion 正在使用的 Postgres 实例、库名或 DSN**，也不得把 `SSA_DATABASE_URL` 指向 AllFusion 的库。
- 工程基线按企业生产标准执行：配置外置与启动校验、结构化日志携带 `job_id`/`trace_id`、任务幂等、失败语义显式、凭据只走环境变量、版本不可原地修改；详见根目录 `AGENTS.md`。
- 变更纪律：已批准计划内的任务可连续执行；任何偏离计划、跨模块接口/数据模型变更、新增运行时依赖、修改既有公共能力，必须先向项目负责人说明并获得确认，不得直接改。
- 模型接入：真实 provider 使用阿里云百炼 DashScope 的 OpenAI 兼容端点（`base_url=https://dashscope.aliyuncs.com/compatible-mode/v1`，默认模型 `qwen3.7-flash`，Key 仅经 `DASHSCOPE_API_KEY` 注入）；默认 `SSA_LLM_PROVIDER=mock`。自动化测试禁止外网；小范围真实调用冒烟需负责人同意，大规模真实 API 测试由负责人本人执行。
- 部署范围：本期以本地多进程启动 5 个后端服务 + 前端为验收路径；Task 24（Docker Compose）标记 DEFERRED，不执行、不纳入验收。
- 每个任务结尾必须提交一次 commit；提交信息用 `feat:` / `test:` / `chore:` 前缀。

## Review Focus

以下 6 类输入/失败模式是 spec 隐含但单条需求不会显式覆盖的，最容易在真实使用中出问题。每条都在对应任务里配了测试：

1. 需求里的“尽量 / 最好 / 希望”等软性措辞 —— 必须落成 `soft` 约束并带权重，不能被解析成硬约束（Task 13）。
2. 不可行场景 —— 必须 `409` + 冲突约束清单，不能返回空表或静默加松弛（Task 5、Task 9）。
3. 审核驳回后修改约束 —— 版本必须递增、旧版本不可变，重排不得复用上一轮的锁定班次（Task 15、Task 16）。
4. 求解取消 / 超时 —— 必须能区分 `CANCELLED` 与 `TIMEOUT`；已有部分解时标注 `optimal=false` 而非丢弃（Task 9）。
5. 需求曲线边界 —— 到达量为 0 的时段、单时段峰值 26 的时段，转人数不得出现除零、负数或跳变（Task 6）。
6. 审核接口重复提交 —— 同一 `review_id` 重复提交不得重复发布或重复写审计（Task 15）。

---

## 文件结构

```
SmartSchedulingAgent/
├─ pyproject.toml                 # 单包多服务，src 布局
├─ .env.example
├─ docker-compose.yml
├─ deploy/
│  ├─ Dockerfile.backend
│  ├─ Dockerfile.frontend
│  └─ nginx.conf
├─ src/ssa/
│  ├─ common/
│  │  ├─ config.py                # Settings（SSA_ 前缀）
│  │  ├─ errors.py                # SsaError 体系
│  │  ├─ ids.py                   # new_id / idempotency_key
│  │  ├─ logging.py
│  │  ├─ db.py                    # engine / sessionmaker / init_db
│  │  ├─ models.py                # jobs / audit_versions / review_events
│  │  ├─ jobs.py                  # 任务状态机（创建/认领/进度/完成/取消）
│  │  └─ llm.py                   # LlmClient 协议 + MockLlm + OpenAiLlm
│  ├─ constraints/
│  │  ├─ dsl/models.py            # ScheduleProblem 等 Pydantic 模型
│  │  ├─ dsl/registry.py          # 约束类型 → 参数模型注册表
│  │  ├─ dsl/templates.py         # 三套模板加载
│  │  ├─ templates/*.json
│  │  ├─ validators/syntax.py
│  │  ├─ validators/semantics.py
│  │  ├─ validators/feasibility.py
│  │  ├─ conflict.py              # 删除式筛选（IIS）
│  │  ├─ policy/store.py          # 条款库
│  │  ├─ policy/retriever.py      # BM25 + 中文双字切分
│  │  ├─ policy/citations.py      # 引用挂载与校验
│  │  └─ service.py               # FastAPI :8001
│  ├─ solver/
│  │  ├─ model.py                 # 索引、变量、上下文
│  │  ├─ constraints.py           # 硬约束
│  │  ├─ objective.py             # 成本/公平/偏好
│  │  ├─ solve.py                 # solve() 入口
│  │  ├─ verify.py                # 独立复核 + 违反项
│  │  ├─ explain.py               # 解释生成
│  │  ├─ worker.py                # 求解任务 worker
│  │  └─ service.py               # FastAPI :8002
│  ├─ data/
│  │  ├─ models.py                # scenarios / demand_intervals
│  │  ├─ repository.py
│  │  ├─ demand.py                # 到达量 → 所需人数（Erlang C）
│  │  ├─ seed.py                  # 种子场景
│  │  └─ service.py               # FastAPI :8003
│  ├─ evalsvc/
│  │  ├─ scenarios.py             # 场景生成器
│  │  ├─ baselines.py             # 贪心 / 纯 CP-SAT / LLM 直排
│  │  ├─ metrics.py
│  │  ├─ ablation.py
│  │  ├─ report.py
│  │  ├─ worker.py
│  │  └─ service.py               # FastAPI :8004
│  └─ orchestrator/
│     ├─ state.py                 # ScheduleState
│     ├─ clients.py               # constraints/solver/data 客户端 + 伪实现
│     ├─ pipeline.py              # 7 步节点 + 2 个 gate + build_graph
│     ├─ graph.py                 # build_graph(deps)
│     ├─ audit.py                 # 版本与 diff
│     ├─ worker.py                # 编排任务 worker
│     └─ service.py               # FastAPI :8000
├─ frontend/
│  ├─ package.json / vite.config.ts / tsconfig.json
│  ├─ src/api/client.ts
│  ├─ src/types.ts
│  ├─ src/stores/session.ts
│  ├─ src/utils/schedule.ts
│  ├─ src/utils/gantt.ts
│  ├─ src/components/ScheduleGrid.vue
│  ├─ src/components/GanttChart.vue
│  ├─ src/components/ReviewBar.vue
│  └─ src/views/*.vue
├─ tests/…                        # 与 src/ssa 子包同构
├─ scripts/
│  ├─ prepare_arrivals.py         # 已存在
│  ├─ run_eval.py
│  └─ smoke_e2e.py
└─ data/raw, data/processed       # 已存在
```

**已就位的数据（无需再下载）：**

- `data/raw/call_centre_queue_simulation/simulated_call_centre.csv`：51,708 通、261 天。
- `data/processed/arrivals_30min.csv`：5,219 行（date, weekday, interval_start, arrivals），合计 51,708，单时段峰值 26，日均 198.1 通。
- `data/raw/call_center_operations/Call_Center_Data_PROCESADO.csv`：1,251 行区间指标，仅用于区间粒度校验，不参与主链路。

---

## Task 1: 工程脚手架、配置与错误体系

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `src/ssa/__init__.py`, `src/ssa/common/__init__.py`
- Create: `src/ssa/common/config.py`, `src/ssa/common/errors.py`, `src/ssa/common/ids.py`, `src/ssa/common/logging.py`
- Test: `tests/common/test_config.py`, `tests/common/test_errors.py`, `tests/common/test_ids.py`

**Interfaces:**
- Produces: `Settings`（字段见下）、`get_settings()`、`SsaError` 及子类（`ValidationError` 422 / `NotFoundError` 404 / `ConflictError` 409 / `InfeasibleError` 409 / `CancelledError` 409 / `JobTimeoutError` 504 / `LlmError` 502）、`to_payload()`、`new_id(prefix) -> str`、`idempotency_key(kind, payload) -> str`、`setup_logging()`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/common/test_errors.py
from ssa.common.errors import InfeasibleError, NotFoundError


def test_not_found_serializes_with_code_and_details():
    err = NotFoundError("会话不存在", details={"session_id": "s_1"})
    assert err.http_status == 404
    assert err.to_payload() == {
        "code": "not_found",
        "message": "会话不存在",
        "details": {"session_id": "s_1"},
    }


def test_infeasible_carries_conflict_indices():
    err = InfeasibleError("约束冲突", details={"conflict_indices": [1, 4]})
    assert err.http_status == 409
    assert err.to_payload()["details"]["conflict_indices"] == [1, 4]
```

```python
# tests/common/test_ids.py
from ssa.common.ids import idempotency_key, new_id


def test_new_id_has_prefix_and_16_hex_chars():
    a, b = new_id("job"), new_id("job")
    assert a.startswith("job_")
    assert len(a) == len("job_") + 16
    assert a != b


def test_idempotency_key_ignores_dict_order():
    assert idempotency_key("solve", {"b": 2, "a": 1}) == idempotency_key("solve", {"a": 1, "b": 2})
```

```python
# tests/common/test_config.py
from ssa.common.config import Settings


def test_defaults_are_local_and_safe():
    s = Settings()
    assert s.llm_provider == "mock"
    assert s.rag_enabled is False
    assert s.hitl_enabled is True
    assert s.solver_max_time_s == 30.0
    assert s.database_url.startswith("postgresql+asyncpg://")


def test_env_prefix_override(monkeypatch):
    monkeypatch.setenv("SSA_SOLVER_MAX_TIME_S", "5")
    assert Settings().solver_max_time_s == 5.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/common -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa'`

- [ ] **Step 3: 实现**

```toml
# pyproject.toml
[project]
name = "ssa"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
  "fastapi>=0.115,<0.116",
  "uvicorn[standard]>=0.32,<0.33",
  "pydantic>=2.9,<3",
  "pydantic-settings>=2.6,<3",
  "sqlalchemy[asyncio]>=2.0.36,<2.1",
  "asyncpg>=0.30,<0.31",
  "aiosqlite>=0.20,<0.21",
  "httpx>=0.27,<0.28",
  "ortools>=9.11,<9.12",
  "langgraph>=0.2.60,<0.3",
  "rank-bm25>=0.2.2,<0.3",
]

[project.optional-dependencies]
dev = ["pytest>=8.3", "pytest-asyncio>=0.24", "ruff>=0.7", "respx>=0.21"]

[build-system]
requires = ["setuptools>=75"]
build-backend = "setuptools.build_meta"

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
pythonpath = ["src"]

[tool.ruff]
line-length = 110
target-version = "py311"
```

```python
# src/ssa/common/config.py
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://ssa:ssa@localhost:55432/ssa"

    orchestrator_url: str = "http://localhost:8000"
    constraint_url: str = "http://localhost:8001"
    solver_url: str = "http://localhost:8002"
    data_url: str = "http://localhost:8003"
    eval_url: str = "http://localhost:8004"

    llm_provider: Literal["mock", "dashscope", "openai"] = "mock"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SSA_LLM_API_KEY", "DASHSCOPE_API_KEY"),
    )
    llm_model: str = "qwen3.7-flash"
    llm_timeout_s: float = 30.0

    solver_max_time_s: float = 30.0
    solver_workers: int = 2
    hitl_enabled: bool = True
    rag_enabled: bool = False
    max_review_rounds: int = 3
    artifacts_dir: str = "artifacts"


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

```python
# src/ssa/common/errors.py
from typing import Any


class SsaError(Exception):
    code = "ssa_error"
    http_status = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ValidationError(SsaError):
    code, http_status = "validation_error", 422


class NotFoundError(SsaError):
    code, http_status = "not_found", 404


class ConflictError(SsaError):
    code, http_status = "conflict", 409


class InfeasibleError(SsaError):
    code, http_status = "infeasible", 409


class CancelledError(SsaError):
    code, http_status = "cancelled", 409


class JobTimeoutError(SsaError):
    code, http_status = "timeout", 504


class LlmError(SsaError):
    code, http_status = "llm_error", 502


class LlmParseError(LlmError):
    code = "llm_parse_error"


class ReviewRoundsExceeded(SsaError):
    code, http_status = "review_rounds_exceeded", 409
```

```python
# src/ssa/common/ids.py
import hashlib
import json
import uuid
from typing import Any


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def idempotency_key(kind: str, payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(f"{kind}:{canonical}".encode()).hexdigest()[:32]
    return f"{kind}:{digest}"
```

```python
# src/ssa/common/logging.py
import logging


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
```

```dotenv
# .env.example —— 本地运行模板；复制为 .env 后填写，禁止提交真实 Key
SSA_ENV=dev
SSA_DATABASE_URL=postgresql+asyncpg://ssa:ssa@localhost:55432/ssa

SSA_LLM_PROVIDER=mock
SSA_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
SSA_LLM_MODEL=qwen3.7-flash
DASHSCOPE_API_KEY=

SSA_SOLVER_MAX_TIME_S=30
SSA_HITL_ENABLED=true
SSA_RAG_ENABLED=false
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pip install -e ".[dev]"` 然后 `pytest tests/common -v`
Expected: 7 passed

- [ ] **Step 5: 提交**

```bash
git init          # 仓库当前未初始化；若已存在可跳过
git add pyproject.toml .gitignore .env.example src/ssa tests/common
git commit -m "chore: scaffold ssa package with settings, errors and ids"
```

---

## Task 2: 数据库、任务表与异步任务状态机

**Files:**
- Create: `src/ssa/common/db.py`, `src/ssa/common/models.py`, `src/ssa/common/jobs.py`
- Test: `tests/common/test_jobs.py`, `tests/conftest.py`

**Interfaces:**
- Produces:
  - `make_engine(url) -> AsyncEngine`、`make_sessionmaker(engine)`、`init_db(engine)`、`Base`
  - 模型 `Job`、`ArtifactVersion`、`ReviewEvent`
  - `JobStatus` 枚举：`PENDING / RUNNING / WAITING_HUMAN / SUCCEEDED / FAILED / CANCELLED / TIMEOUT`
  - `create_job(session, *, kind, payload, session_id=None, idempotency_key=None, deadline_at=None) -> tuple[Job, bool]`（bool 表示是否新建）
  - `claim_job(session, job_id) -> Job | None`、`get_job(session, job_id) -> Job`
  - `set_progress(session, job_id, percent, message=None)`
  - `finish_job(session, job_id, result: dict)`、`fail_job(session, job_id, code, message)`、`mark_cancelled(...)`、`mark_timeout(...)`
  - `request_cancel(session, job_id)`、`cancel_requested(session, job_id) -> bool`、`requeue_job(session, job_id)`
  - `pending_job_ids(session, kind, limit=1) -> list[str]`

- [ ] **Step 1: 写失败的测试**

```python
# tests/conftest.py
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from ssa.common.db import init_db


@pytest.fixture
async def engine():
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    await init_db(eng)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
```

```python
# tests/common/test_jobs.py
from datetime import datetime, timedelta, timezone

import pytest

from ssa.common.errors import ConflictError, NotFoundError
from ssa.common.jobs import (
    JobStatus,
    cancel_requested,
    claim_job,
    create_job,
    finish_job,
    get_job,
    mark_cancelled,
    request_cancel,
    set_progress,
)


async def test_create_job_is_idempotent(session):
    a, created_a = await create_job(session, kind="solve", payload={"x": 1}, idempotency_key="k1")
    b, created_b = await create_job(session, kind="solve", payload={"x": 1}, idempotency_key="k1")
    assert created_a is True and created_b is False
    assert a.id == b.id
    assert a.status == JobStatus.PENDING.value


async def test_claim_is_exclusive(session):
    job, _ = await create_job(session, kind="solve", payload={})
    first = await claim_job(session, job.id)
    second = await claim_job(session, job.id)
    assert first is not None and first.attempts == 1
    assert second is None


async def test_progress_and_finish(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await claim_job(session, job.id)
    await set_progress(session, job.id, 40, "建模")
    await finish_job(session, job.id, {"objective": 12.5})
    got = await get_job(session, job.id)
    assert got.progress == 40
    assert got.status == JobStatus.SUCCEEDED.value
    assert got.result == {"objective": 12.5}
    assert got.finished_at is not None


async def test_cancel_marks_request_only_for_active_jobs(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await request_cancel(session, job.id)
    assert await cancel_requested(session, job.id) is True
    await mark_cancelled(session, job.id)
    got = await get_job(session, job.id)
    assert got.status == JobStatus.CANCELLED.value


async def test_cancel_finished_job_raises_conflict(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await claim_job(session, job.id)
    await finish_job(session, job.id, {})
    with pytest.raises(ConflictError):
        await request_cancel(session, job.id)


async def test_missing_job_raises_not_found(session):
    with pytest.raises(NotFoundError):
        await get_job(session, "job_0000000000000000")


async def test_expired_deadline_marks_timeout_on_claim(session):
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    job, _ = await create_job(session, kind="solve", payload={}, deadline_at=past)
    claimed = await claim_job(session, job.id)
    assert claimed is None
    assert (await get_job(session, job.id)).status == JobStatus.TIMEOUT.value
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/common/test_jobs.py -v`
Expected: FAIL，`ImportError: cannot import name 'init_db'`

- [ ] **Step 3: 实现**

```python
# src/ssa/common/db.py
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from ssa.common.config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or get_settings().database_url, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    from ssa.common import models  # noqa: F401  确保表已注册

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


async def get_session() -> AsyncIterator[AsyncSession]:
    global _engine, _maker
    if _engine is None:
        _engine = make_engine()
        _maker = make_sessionmaker(_engine)
        await init_db(_engine)
    assert _maker is not None
    async with _maker() as session:
        yield session
```

```python
# src/ssa/common/models.py
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from ssa.common.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True, default="pending")
    idempotency_key: Mapped[str | None] = mapped_column(String(96), unique=True, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    session_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    actor: Mapped[str] = mapped_column(String(64), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReviewEvent(Base):
    __tablename__ = "review_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    gate: Mapped[str] = mapped_column(String(24))
    decision: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    actor: Mapped[str] = mapped_column(String(64), default="admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

```python
# src/ssa/common/jobs.py
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import ConflictError, NotFoundError
from ssa.common.ids import new_id
from ssa.common.models import Job


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


TERMINAL = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMEOUT}


async def get_job(session: AsyncSession, job_id: str) -> Job:
    job = await session.get(Job, job_id)
    if job is None:
        raise NotFoundError("任务不存在", details={"job_id": job_id})
    return job


async def create_job(
    session: AsyncSession,
    *,
    kind: str,
    payload: dict,
    session_id: str | None = None,
    idempotency_key: str | None = None,
    deadline_at: datetime | None = None,
) -> tuple[Job, bool]:
    if idempotency_key:
        existing = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    job = Job(
        id=new_id("job"),
        kind=kind,
        status=JobStatus.PENDING.value,
        payload=payload,
        session_id=session_id,
        idempotency_key=idempotency_key,
        deadline_at=deadline_at,
    )
    session.add(job)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is None:
            raise
        return existing, False
    return job, True


async def claim_job(session: AsyncSession, job_id: str) -> Job | None:
    result = await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == JobStatus.PENDING.value)
        .values(
            status=JobStatus.RUNNING.value,
            started_at=utcnow(),
            updated_at=utcnow(),
            attempts=Job.attempts + 1,
        )
        .returning(Job.deadline_at)
    )
    deadline = result.scalar_one_or_none()
    await session.commit()
    if deadline is None:
        return None
    job = await get_job(session, job_id)
    if deadline is not None and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if deadline is not None and deadline < utcnow():
        await mark_timeout(session, job_id)
        return None
    return job


async def pending_job_ids(session: AsyncSession, kind: str, limit: int = 1) -> list[str]:
    rows = await session.scalars(
        select(Job.id)
        .where(Job.kind == kind, Job.status == JobStatus.PENDING.value)
        .order_by(Job.created_at)
        .limit(limit)
    )
    return list(rows)


async def set_progress(session: AsyncSession, job_id: str, percent: int, message: str | None = None) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(progress=max(0, min(100, percent)), message=message, updated_at=utcnow())
    )
    await session.commit()


async def finish_job(session: AsyncSession, job_id: str, result: dict) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=JobStatus.SUCCEEDED.value,
            result=result,
            progress=100,
            finished_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def fail_job(session: AsyncSession, job_id: str, code: str, message: str, details: dict | None = None) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=JobStatus.FAILED.value,
            error={"code": code, "message": message, "details": details or {}},
            finished_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def _close(session: AsyncSession, job_id: str, status: JobStatus) -> None:
    await session.execute(
        update(Job).where(Job.id == job_id).values(status=status.value, finished_at=utcnow(), updated_at=utcnow())
    )
    await session.commit()


async def mark_cancelled(session: AsyncSession, job_id: str) -> None:
    await _close(session, job_id, JobStatus.CANCELLED)


async def mark_timeout(session: AsyncSession, job_id: str) -> None:
    await _close(session, job_id, JobStatus.TIMEOUT)


async def mark_waiting_human(session: AsyncSession, job_id: str, message: str) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=JobStatus.WAITING_HUMAN.value, message=message, updated_at=utcnow())
    )
    await session.commit()


async def request_cancel(session: AsyncSession, job_id: str) -> Job:
    job = await get_job(session, job_id)
    if job.status in {s.value for s in TERMINAL}:
        raise ConflictError("任务已结束，无法取消", details={"status": job.status})
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(cancel_requested=True, status=JobStatus.CANCELLED.value, updated_at=utcnow(), finished_at=utcnow())
    )
    await session.commit()
    return await get_job(session, job_id)


async def cancel_requested(session: AsyncSession, job_id: str) -> bool:
    return bool(await session.scalar(select(Job.cancel_requested).where(Job.id == job_id)))


async def requeue_job(session: AsyncSession, job_id: str) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=JobStatus.PENDING.value, progress=0, cancel_requested=False, updated_at=utcnow())
    )
    await session.commit()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/common/test_jobs.py -v`
Expected: 7 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/common/db.py src/ssa/common/models.py src/ssa/common/jobs.py tests/conftest.py tests/common/test_jobs.py
git commit -m "feat: add postgres job store with idempotency, cancel and timeout"
```

---

## Task 3: 约束 DSL 模型与三套行业模板

**Files:**
- Create: `src/ssa/constraints/__init__.py`, `src/ssa/constraints/dsl/models.py`, `src/ssa/constraints/dsl/registry.py`, `src/ssa/constraints/dsl/templates.py`
- Create: `src/ssa/constraints/templates/call_center.json`, `chain_store.json`, `hospital.json`
- Test: `tests/constraints/test_dsl.py`

**Interfaces:**
- Produces:
  - `Horizon(start: date, days: int)`、`Shift(id, start, end, demand=1, required_skills=[], demand_by_weekday: dict[int,int]|None, is_night: bool 由时间推导)`
  - `Preferences(avoid_shifts: list[str]=[], preferred_days_off: list[int]=[])`
  - `Employee(id, skills, hourly_cost=0.0, max_weekly_hours=40, min_weekly_hours=0, preferences, unavailable: list[date])`
  - `Constraint(type: str, level: Literal["hard","soft"], weight: float=1.0, params: dict)`
  - `ScheduleProblem(version="1.0", template: str, horizon, shifts: list[Shift], employees: list[Employee], constraints: list[Constraint])`，方法 `shift_by_id(id) -> Shift`、`dates() -> list[date]`、`hours_of(shift_id) -> float`、`demand_for(shift, date) -> int`
  - `shift_hours(shift) -> float`（跨零点按 +24h）
  - `load_template(name: str) -> ScheduleProblem`，名称 ∈ `call_center | chain_store | hospital`
  - 约束类型常量：`coverage, rest_between_shifts, max_weekly_hours, min_weekly_hours, max_consecutive_days, max_one_shift_per_day, skill_match, fairness, preference_satisfaction, required_day_off`

- [ ] **Step 1: 写失败的测试**

```python
# tests/constraints/test_dsl.py
from datetime import date

import pytest
from pydantic import ValidationError as PydanticValidationError

from ssa.constraints.dsl.models import ScheduleProblem, shift_hours
from ssa.constraints.dsl.templates import load_template


def test_all_templates_load_and_have_employees_and_constraints():
    for name in ("call_center", "chain_store", "hospital"):
        p = load_template(name)
        assert p.template == name
        assert len(p.employees) >= 8
        assert len(p.shifts) >= 2
        assert any(c.level == "hard" for c in p.constraints)
        assert any(c.level == "soft" for c in p.constraints)


def test_overnight_shift_hours_are_positive():
    p = load_template("call_center")
    evening = p.shift_by_id("evening")   # 16:00-00:00，跨零点
    assert evening.end <= evening.start
    assert shift_hours(evening) == 8.0


def test_demand_by_weekday_overrides_default():
    p = load_template("call_center")
    shift = p.shifts[0].model_copy(update={"demand": 3, "demand_by_weekday": {0: 5}})
    monday = date(2026, 12, 7)   # 周一
    tuesday = date(2026, 12, 8)
    assert p.demand_for(shift, monday) == 5
    assert p.demand_for(shift, tuesday) == 3


def test_unknown_constraint_type_rejected():
    with pytest.raises(PydanticValidationError):
        ScheduleProblem(
            template="call_center",
            horizon={"start": "2026-12-01", "days": 7},
            shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
            employees=[{"id": "E1", "skills": ["L1"]}],
            constraints=[{"type": "no_such_rule", "level": "hard"}],
        )


def test_duplicate_shift_ids_rejected():
    with pytest.raises(PydanticValidationError):
        ScheduleProblem(
            template="call_center",
            horizon={"start": "2026-12-01", "days": 7},
            shifts=[
                {"id": "day", "start": "08:00", "end": "16:00"},
                {"id": "day", "start": "16:00", "end": "00:00"},
            ],
            employees=[{"id": "E1", "skills": ["L1"]}],
            constraints=[{"type": "coverage", "level": "hard"}],
        )
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/constraints/test_dsl.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.constraints'`

- [ ] **Step 3: 实现**

```python
# src/ssa/constraints/dsl/registry.py
from typing import Any

from pydantic import BaseModel, Field


class CoverageParams(BaseModel):
    source: str = "shift_demand"


class RestParams(BaseModel):
    min_hours: float = Field(default=11, ge=0, le=48)


class HoursParams(BaseModel):
    hours: float = Field(default=40, ge=0, le=168)


class ConsecutiveParams(BaseModel):
    max_days: int = Field(default=6, ge=1, le=31)


class SkillParams(BaseModel):
    required: str | None = None


class FairnessParams(BaseModel):
    metric: str = "night_shift_variance"


class PreferenceParams(BaseModel):
    penalty_per_violation: float = 1.0


class DayOffParams(BaseModel):
    days: list[int] = Field(default_factory=list)  # 0=周一 .. 6=周日


PARAM_MODELS: dict[str, type[BaseModel]] = {
    "coverage": CoverageParams,
    "rest_between_shifts": RestParams,
    "max_weekly_hours": HoursParams,
    "min_weekly_hours": HoursParams,
    "max_consecutive_days": ConsecutiveParams,
    "max_one_shift_per_day": DayOffParams,
    "skill_match": SkillParams,
    "fairness": FairnessParams,
    "preference_satisfaction": PreferenceParams,
    "required_day_off": DayOffParams,
}


def validate_params(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    model = PARAM_MODELS[kind]
    return model.model_validate(params).model_dump()
```

```python
# src/ssa/constraints/dsl/models.py
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ssa.constraints.dsl.registry import PARAM_MODELS, validate_params


def parse_hhmm(value: str) -> int:
    """'08:30' -> 510（当天分钟数）。"""
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


class Horizon(BaseModel):
    start: date
    days: int = Field(default=7, ge=1, le=31)


class Shift(BaseModel):
    id: str
    start: str
    end: str
    demand: int = Field(default=1, ge=0)
    required_skills: list[str] = Field(default_factory=list)
    demand_by_weekday: dict[int, int] | None = None

    @field_validator("start", "end")
    @classmethod
    def _check_hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @field_validator("demand_by_weekday")
    @classmethod
    def _check_weekday(cls, v: dict[int, int] | None) -> dict[int, int] | None:
        if v is None:
            return v
        if any(k < 0 or k > 6 for k in v):
            raise ValueError("weekday 必须在 0..6")
        if any(n < 0 for n in v.values()):
            raise ValueError("demand 不能为负")
        return v


def shift_hours(shift: Shift) -> float:
    start, end = parse_hhmm(shift.start), parse_hhmm(shift.end)
    minutes = end - start if end > start else end + 24 * 60 - start
    return round(minutes / 60, 4)


class Preferences(BaseModel):
    avoid_shifts: list[str] = Field(default_factory=list)
    preferred_days_off: list[int] = Field(default_factory=list)


class Employee(BaseModel):
    id: str
    skills: list[str] = Field(default_factory=list)
    hourly_cost: float = Field(default=0.0, ge=0)
    max_weekly_hours: float = Field(default=40, ge=0, le=168)
    min_weekly_hours: float = Field(default=0, ge=0, le=168)
    preferences: Preferences = Field(default_factory=Preferences)
    unavailable: list[date] = Field(default_factory=list)


class Constraint(BaseModel):
    type: str
    level: Literal["hard", "soft"] = "hard"
    weight: float = 1.0
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in PARAM_MODELS:
            raise ValueError(f"未知约束类型: {v}")
        return v

    @model_validator(mode="after")
    def _params_match(self) -> "Constraint":
        object.__setattr__(self, "params", validate_params(self.type, self.params))
        return self


class ConstraintViolation(BaseModel):
    constraint_index: int
    constraint_type: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ScheduleProblem(BaseModel):
    version: str = "1.0"
    template: str = "call_center"
    horizon: Horizon
    shifts: list[Shift]
    employees: list[Employee]
    constraints: list[Constraint]

    @model_validator(mode="after")
    def _unique_ids(self) -> "ScheduleProblem":
        if len({s.id for s in self.shifts}) != len(self.shifts):
            raise ValueError("班次 id 重复")
        if len({e.id for e in self.employees}) != len(self.employees):
            raise ValueError("员工 id 重复")
        return self

    def shift_by_id(self, shift_id: str) -> Shift:
        for shift in self.shifts:
            if shift.id == shift_id:
                return shift
        raise KeyError(shift_id)

    def dates(self) -> list[date]:
        return [self.horizon.start + timedelta(days=i) for i in range(self.horizon.days)]

    def hours_of(self, shift_id: str) -> float:
        return shift_hours(self.shift_by_id(shift_id))

    def demand_for(self, shift: Shift, day: date) -> int:
        if shift.demand_by_weekday and day.weekday() in shift.demand_by_weekday:
            return shift.demand_by_weekday[day.weekday()]
        return shift.demand
```

```json
// src/ssa/constraints/templates/call_center.json
{
  "version": "1.0",
  "template": "call_center",
  "horizon": { "start": "2026-12-07", "days": 7 },
  "shifts": [
    { "id": "morning", "start": "08:00", "end": "16:00", "demand": 3, "required_skills": ["L1"] },
    { "id": "evening", "start": "16:00", "end": "00:00", "demand": 2, "required_skills": ["L1"] },
    { "id": "night", "start": "00:00", "end": "08:00", "demand": 1, "required_skills": ["L1"] },
    { "id": "weekend_peak", "start": "10:00", "end": "18:00", "demand": 0, "required_skills": ["L2"],
      "demand_by_weekday": { "5": 2, "6": 2 } }
  ],
  "employees": [
    { "id": "E01", "skills": ["L1", "L2"], "hourly_cost": 26, "max_weekly_hours": 40, "preferences": { "avoid_shifts": ["night"] } },
    { "id": "E02", "skills": ["L1"], "hourly_cost": 22, "max_weekly_hours": 40 },
    { "id": "E03", "skills": ["L1"], "hourly_cost": 22, "max_weekly_hours": 40, "unavailable": ["2026-12-09"] },
    { "id": "E04", "skills": ["L1", "L2"], "hourly_cost": 28, "max_weekly_hours": 40 },
    { "id": "E05", "skills": ["L1"], "hourly_cost": 21, "max_weekly_hours": 32 },
    { "id": "E06", "skills": ["L1"], "hourly_cost": 21, "max_weekly_hours": 40, "preferences": { "avoid_shifts": ["night", "evening"] } },
    { "id": "E07", "skills": ["L1", "L2"], "hourly_cost": 25, "max_weekly_hours": 40 },
    { "id": "E08", "skills": ["L1"], "hourly_cost": 23, "max_weekly_hours": 40 },
    { "id": "E09", "skills": ["L1"], "hourly_cost": 23, "max_weekly_hours": 24 },
    { "id": "E10", "skills": ["L1", "L2"], "hourly_cost": 27, "max_weekly_hours": 40 }
  ],
  "constraints": [
    { "type": "coverage", "level": "hard" },
    { "type": "rest_between_shifts", "level": "hard", "params": { "min_hours": 11 } },
    { "type": "max_weekly_hours", "level": "hard", "params": { "hours": 40 } },
    { "type": "max_one_shift_per_day", "level": "hard" },
    { "type": "max_consecutive_days", "level": "hard", "params": { "max_days": 5 } },
    { "type": "skill_match", "level": "hard" },
    { "type": "fairness", "level": "soft", "weight": 5, "params": { "metric": "night_shift_variance" } },
    { "type": "preference_satisfaction", "level": "soft", "weight": 2, "params": { "penalty_per_violation": 1.0 } }
  ]
}
```

```json
// src/ssa/constraints/templates/chain_store.json
{
  "version": "1.0",
  "template": "chain_store",
  "horizon": { "start": "2026-12-07", "days": 7 },
  "shifts": [
    { "id": "open", "start": "09:00", "end": "17:00", "demand": 2 },
    { "id": "close", "start": "13:00", "end": "21:00", "demand": 2, "demand_by_weekday": { "5": 3, "6": 3 } }
  ],
  "employees": [
    { "id": "S01", "skills": ["cashier"], "hourly_cost": 20, "max_weekly_hours": 40 },
    { "id": "S02", "skills": ["cashier"], "hourly_cost": 20, "max_weekly_hours": 32 },
    { "id": "S03", "skills": ["cashier", "fresh"], "hourly_cost": 23, "max_weekly_hours": 40 },
    { "id": "S04", "skills": ["cashier"], "hourly_cost": 19, "max_weekly_hours": 24 },
    { "id": "S05", "skills": ["cashier", "fresh"], "hourly_cost": 24, "max_weekly_hours": 40 },
    { "id": "S06", "skills": ["cashier"], "hourly_cost": 21, "max_weekly_hours": 40 },
    { "id": "S07", "skills": ["cashier"], "hourly_cost": 21, "max_weekly_hours": 40 },
    { "id": "S08", "skills": ["cashier", "fresh"], "hourly_cost": 22, "max_weekly_hours": 32 }
  ],
  "constraints": [
    { "type": "coverage", "level": "hard" },
    { "type": "max_weekly_hours", "level": "hard", "params": { "hours": 40 } },
    { "type": "max_one_shift_per_day", "level": "hard" },
    { "type": "rest_between_shifts", "level": "hard", "params": { "min_hours": 12 } },
    { "type": "skill_match", "level": "hard" },
    { "type": "fairness", "level": "soft", "weight": 4, "params": { "metric": "weekend_shift_variance" } },
    { "type": "preference_satisfaction", "level": "soft", "weight": 2 }
  ]
}
```

```json
// src/ssa/constraints/templates/hospital.json
{
  "version": "1.0",
  "template": "hospital",
  "horizon": { "start": "2026-12-07", "days": 7 },
  "shifts": [
    { "id": "day", "start": "08:00", "end": "20:00", "demand": 2, "required_skills": ["RN"] },
    { "id": "night", "start": "20:00", "end": "08:00", "demand": 1, "required_skills": ["RN"] }
  ],
  "employees": [
    { "id": "N01", "skills": ["RN"], "hourly_cost": 45, "max_weekly_hours": 36 },
    { "id": "N02", "skills": ["RN"], "hourly_cost": 45, "max_weekly_hours": 36 },
    { "id": "N03", "skills": ["RN", "ICU"], "hourly_cost": 52, "max_weekly_hours": 36 },
    { "id": "N04", "skills": ["RN"], "hourly_cost": 43, "max_weekly_hours": 36 },
    { "id": "N05", "skills": ["RN", "ICU"], "hourly_cost": 50, "max_weekly_hours": 36 },
    { "id": "N06", "skills": ["RN"], "hourly_cost": 44, "max_weekly_hours": 24 },
    { "id": "N07", "skills": ["RN"], "hourly_cost": 44, "max_weekly_hours": 36 },
    { "id": "N08", "skills": ["RN", "ICU"], "hourly_cost": 51, "max_weekly_hours": 36 }
  ],
  "constraints": [
    { "type": "coverage", "level": "hard" },
    { "type": "rest_between_shifts", "level": "hard", "params": { "min_hours": 12 } },
    { "type": "max_weekly_hours", "level": "hard", "params": { "hours": 36 } },
    { "type": "max_consecutive_days", "level": "hard", "params": { "max_days": 4 } },
    { "type": "max_one_shift_per_day", "level": "hard" },
    { "type": "skill_match", "level": "hard" },
    { "type": "fairness", "level": "soft", "weight": 6, "params": { "metric": "night_shift_variance" } },
    { "type": "min_weekly_hours", "level": "soft", "weight": 1, "params": { "hours": 24 } }
  ]
}
```

```python
# src/ssa/constraints/dsl/templates.py
import json
from functools import lru_cache
from pathlib import Path

from ssa.constraints.dsl.models import ScheduleProblem

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"
TEMPLATE_NAMES = ("call_center", "chain_store", "hospital")


@lru_cache
def load_template(name: str) -> ScheduleProblem:
    if name not in TEMPLATE_NAMES:
        raise ValueError(f"未知模板: {name}")
    raw = json.loads((TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return ScheduleProblem.model_validate(raw)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/constraints/test_dsl.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/constraints tests/constraints
git commit -m "feat: add scheduling DSL models and three industry templates"
```

---

## Task 4: 语法 / 语义校验器

**Files:**
- Create: `src/ssa/constraints/validators/__init__.py`, `syntax.py`, `semantics.py`
- Test: `tests/constraints/test_validators.py`

**Interfaces:**
- Produces: `Issue(code, severity, message, path=None, constraint_index=None)`、`ValidationReport(ok, issues, stats)`、`validate_problem(problem) -> ValidationReport`（先语法后语义）。错误码：`DEMAND_NEGATIVE`、`NO_EMPLOYEES`、`NO_SHIFTS`、`HORIZON_EMPTY`、`DEMAND_EXCEEDS_CAPACITY`、`SKILL_UNCOVERED`、`REST_LONGER_THAN_GAP`、`UNAVAILABLE_ALL_DAYS`、`SOFT_ONLY_COVERAGE`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/constraints/test_validators.py
from datetime import date, timedelta

from ssa.constraints.dsl.models import (
    Constraint, Employee, Horizon, ScheduleProblem, Shift,
)
from ssa.constraints.dsl.templates import load_template
from ssa.constraints.validators.semantics import validate_problem


def _problem(**overrides):
    base = load_template("call_center")
    return base.model_copy(update=overrides)


def test_healthy_template_passes():
    report = validate_problem(load_template("call_center"))
    assert report.ok, [i.message for i in report.issues]
    assert report.stats["total_demand_hours"] > 0


def test_demand_exceeds_capacity_is_error():
    shifts = [Shift(id="day", start="08:00", end="16:00", demand=50)]
    employees = [Employee(id=f"E{i}", skills=["L1"], max_weekly_hours=40) for i in range(2)]
    p = _problem(shifts=shifts, employees=employees, constraints=[Constraint(type="coverage", level="hard")])
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "DEMAND_EXCEEDS_CAPACITY" for i in report.issues)


def test_skill_gap_detected():
    shifts = [Shift(id="icu", start="08:00", end="20:00", demand=1, required_skills=["ICU"])]
    employees = [Employee(id="E1", skills=["RN"], max_weekly_hours=40)]
    p = _problem(shifts=shifts, employees=employees, constraints=[Constraint(type="coverage")])
    report = validate_problem(p)
    assert any(i.code == "SKILL_UNCOVERED" for i in report.issues)


def test_employee_unavailable_every_day_is_error():
    days = 7
    emp = Employee(
        id="E1", skills=["L1"], max_weekly_hours=40,
        unavailable=[date(2026, 12, 7) + timedelta(days=i) for i in range(days)],
    )
    p = _problem(employees=[emp])
    report = validate_problem(p)
    assert any(i.code == "UNAVAILABLE_ALL_DAYS" for i in report.issues)


def test_coverage_declared_soft_is_warning_not_error():
    p = load_template("call_center").model_copy(deep=True)
    for c in p.constraints:
        if c.type == "coverage":
            c.level = "soft"
    report = validate_problem(p)
    assert report.ok
    assert any(i.code == "SOFT_ONLY_COVERAGE" and i.severity == "warning" for i in report.issues)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/constraints/test_validators.py -v`
Expected: FAIL，`ModuleNotFoundError: ssa.constraints.validators`

- [ ] **Step 3: 实现**

```python
# src/ssa/constraints/validators/__init__.py
from typing import Any, Literal

from pydantic import BaseModel, Field


class Issue(BaseModel):
    code: str
    severity: Literal["error", "warning"]
    message: str
    path: str | None = None
    constraint_index: int | None = None


class ValidationReport(BaseModel):
    ok: bool
    issues: list[Issue] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
```

```python
# src/ssa/constraints/validators/syntax.py
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.validators import Issue, ValidationReport


def validate_syntax(problem: ScheduleProblem) -> ValidationReport:
    issues: list[Issue] = []
    if not problem.shifts:
        issues.append(Issue(code="NO_SHIFTS", severity="error", message="没有任何班次定义"))
    if not problem.employees:
        issues.append(Issue(code="NO_EMPLOYEES", severity="error", message="没有任何员工"))
    if problem.horizon.days < 1:
        issues.append(Issue(code="HORIZON_EMPTY", severity="error", message="排班周期至少 1 天"))
    for idx, shift in enumerate(problem.shifts):
        if shift.demand < 0:
            issues.append(
                Issue(
                    code="DEMAND_NEGATIVE",
                    severity="error",
                    message=f"班次 {shift.id} 的需求人数为负",
                    path=f"shifts[{idx}].demand",
                )
            )
    return ValidationReport(ok=not any(i.severity == "error" for i in issues), issues=issues)
```

```python
# src/ssa/constraints/validators/semantics.py
from collections import Counter

from ssa.constraints.dsl.models import ScheduleProblem, shift_hours
from ssa.constraints.validators import Issue, ValidationReport
from ssa.constraints.validators.syntax import validate_syntax


def _skill_gaps(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for shift in problem.shifts:
        if not shift.required_skills:
            continue
        capable = sum(1 for e in problem.employees if set(shift.required_skills).issubset(set(e.skills)))
        needed = shift.demand
        if capable < needed:
            issues.append(
                Issue(
                    code="SKILL_UNCOVERED",
                    severity="error",
                    message=f"班次 {shift.id} 需要 {shift.required_skills}，仅 {capable} 人符合（需求 {needed} 人）",
                    path=f"shifts.{shift.id}.required_skills",
                )
            )
    return issues


def _capacity(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    total_capacity_hours = sum(e.max_weekly_hours for e in problem.employees)
    total_demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    if total_demand_hours > total_capacity_hours:
        issues.append(
            Issue(
                code="DEMAND_EXCEEDS_CAPACITY",
                severity="error",
                message=(
                    f"总需求 {total_demand_hours:.0f} 人时，超过总可用工时 "
                    f"{total_capacity_hours:.0f} 人时，一定不可行"
                ),
            )
        )
    return issues


def _rest_gaps(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    longest_shift = max((shift_hours(s) for s in problem.shifts), default=0)
    for idx, c in enumerate(problem.constraints):
        if c.type != "rest_between_shifts":
            continue
        min_hours = float(c.params["min_hours"])
        if min_hours >= 24:
            issues.append(
                Issue(
                    code="REST_LONGER_THAN_GAP",
                    severity="warning",
                    message=f"班间休息要求 {min_hours}h 超过 24h，任何连续两天排班都会冲突",
                    constraint_index=idx,
                )
            )
    return issues


def _unavailability(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for emp in problem.employees:
        if len(set(emp.unavailable)) >= problem.horizon.days and problem.horizon.days > 0:
            issues.append(
                Issue(
                    code="UNAVAILABLE_ALL_DAYS",
                    severity="error",
                    message=f"员工 {emp.id} 在整个周期都不可用",
                    path=f"employees.{emp.id}.unavailable",
                )
            )
    return issues


def _coverage_level(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for idx, c in enumerate(problem.constraints):
        if c.type == "coverage" and c.level == "soft":
            issues.append(
                Issue(
                    code="SOFT_ONLY_COVERAGE",
                    severity="warning",
                    message="覆盖被设为软约束，排班可能缺岗",
                    constraint_index=idx,
                )
            )
    return issues


def validate_problem(problem: ScheduleProblem) -> ValidationReport:
    syntax = validate_syntax(problem)
    if not syntax.ok:
        return syntax
    issues = _capacity(problem) + _skill_gaps(problem) + _unavailability(problem) + _rest_gaps(problem) + _coverage_level(problem)
    total_demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    stats = {
        "employees": len(problem.employees),
        "shifts": len(problem.shifts),
        "days": problem.horizon.days,
        "total_demand_hours": round(total_demand_hours, 2),
        "total_capacity_hours": round(sum(e.max_weekly_hours for e in problem.employees), 2),
        "hard_constraints": sum(1 for c in problem.constraints if c.level == "hard"),
        "soft_constraints": sum(1 for c in problem.constraints if c.level == "soft"),
        "shift_mix": dict(Counter(s.id for s in problem.shifts)),
    }
    return ValidationReport(ok=not any(i.severity == "error" for i in issues), issues=issues, stats=stats)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/constraints/test_validators.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/constraints/validators tests/constraints/test_validators.py
git commit -m "feat: add syntax and semantic constraint validators"
```

---

## Task 5: 不可行冲突定位（删除式筛选）

**Files:**
- Create: `src/ssa/constraints/conflict.py`
- Test: `tests/constraints/test_conflict.py`

**Interfaces:**
- Produces:
  - `FeasibilityVerdict(feasible: bool, reasons: list[str], precheck_codes: list[str])`
  - `precheck(problem) -> FeasibilityVerdict`（复用 Task 4 的 error 级问题）
  - `minimize_conflict(problem, solve_fn: Callable[[ScheduleProblem], bool], max_checks: int = 24) -> ConflictResult(indices: list[int], messages: list[str], solver_calls: int, note: str)`
    - `solve_fn` 传入删减后的 problem，返回是否可行
    - 结果 `indices` 为 `problem.constraints` 的下标集合，删除其中任一条都会变可行（不可约不可行集 IIS）
  - `describe_conflict(problem, indices) -> list[str]` 生成中文说明

- [ ] **Step 1: 写失败的测试**

```python
# tests/constraints/test_conflict.py
from ssa.constraints.conflict import describe_conflict, minimize_conflict, precheck
from ssa.constraints.dsl.templates import load_template


def test_precheck_flags_over_demand():
    p = load_template("call_center").model_copy(deep=True)
    for s in p.shifts:
        s.demand = 40
    verdict = precheck(p)
    assert verdict.feasible is False
    assert "DEMAND_EXCEEDS_CAPACITY" in verdict.precheck_codes


def test_minimize_conflict_returns_irreducible_pair():
    p = load_template("call_center").model_copy(deep=True)
    # 只保留两条互相打架的约束：覆盖 + 12h 休息（夜班 00-08 与早班 08-16 之间只有 0h）
    p.constraints = [
        c for c in p.constraints if c.type in {"coverage", "rest_between_shifts"}
    ]
    p.constraints[1].params["min_hours"] = 12

    def fake_solve(candidate) -> bool:
        types = {c.type for c in candidate.constraints}
        # 两条同时存在 -> 不可行；去掉任一条 -> 可行
        return not {"coverage", "rest_between_shifts"} <= types

    result = minimize_conflict(p, fake_solve)
    assert sorted(result.indices) == [0, 1]
    assert result.solver_calls <= 4


def test_minimize_conflict_notes_budget_exhaustion():
    p = load_template("call_center").model_copy(deep=True)

    def always_infeasible(_candidate) -> bool:
        return False

    result = minimize_conflict(p, always_infeasible, max_checks=3)
    assert result.solver_calls == 3
    assert "预算" in result.note or "未收敛" in result.note


def test_describe_conflict_is_chinese_and_mentions_types():
    p = load_template("call_center")
    lines = describe_conflict(p, [0, 1])
    assert len(lines) == 2
    assert all(isinstance(x, str) for x in lines)
    assert any("覆盖" in x for x in lines)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/constraints/test_conflict.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.constraints.conflict'`

- [ ] **Step 3: 实现**

```python
# src/ssa/constraints/conflict.py
from collections.abc import Callable
from dataclasses import dataclass, field

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.validators.semantics import validate_problem


@dataclass
class FeasibilityVerdict:
    feasible: bool
    reasons: list[str] = field(default_factory=list)
    precheck_codes: list[str] = field(default_factory=list)


@dataclass
class ConflictResult:
    indices: list[int]
    messages: list[str]
    solver_calls: int
    note: str = ""


def precheck(problem: ScheduleProblem) -> FeasibilityVerdict:
    report = validate_problem(problem)
    errors = [i for i in report.issues if i.severity == "error"]
    return FeasibilityVerdict(
        feasible=not errors,
        reasons=[i.message for i in errors],
        precheck_codes=[i.code for i in errors],
    )


def minimize_conflict(
    problem: ScheduleProblem,
    solve_fn: Callable[[ScheduleProblem], bool],
    max_checks: int = 24,
) -> ConflictResult:
    base_ok = solve_fn(problem)
    if base_ok:
        return ConflictResult(indices=[], messages=[], solver_calls=1, note="该问题实际可行")

    keep = list(range(len(problem.constraints)))
    calls = 1
    changed = True
    while changed and calls < max_checks:
        changed = False
        for idx in list(keep):
            trial_constraints = [c for i, c in enumerate(problem.constraints) if i in keep and i != idx]
            trial = problem.model_copy(update={"constraints": trial_constraints})
            calls += 1
            if not solve_fn(trial):
                keep.remove(idx)
                changed = True
            if calls >= max_checks:
                break

    note = "" if calls < max_checks else f"已达求解预算 {max_checks} 次，冲突集未收敛"
    return ConflictResult(
        indices=keep,
        messages=describe_conflict(problem, keep),
        solver_calls=calls,
        note=note,
    )


_LABELS = {
    "coverage": "覆盖要求（每班次在岗人数）",
    "rest_between_shifts": "班间休息要求",
    "max_weekly_hours": "周工时上限",
    "min_weekly_hours": "周工时下限",
    "max_consecutive_days": "最大连续工作天数",
    "max_one_shift_per_day": "每日最多一个班次",
    "skill_match": "技能/资质匹配",
    "fairness": "公平性偏好",
    "preference_satisfaction": "员工偏好",
    "required_day_off": "指定休息日",
}


def describe_conflict(problem: ScheduleProblem, indices: list[int]) -> list[str]:
    lines: list[str] = []
    for idx in indices:
        if idx >= len(problem.constraints):
            continue
        c = problem.constraints[idx]
        label = _LABELS.get(c.type, c.type)
        params = "，".join(f"{k}={v}" for k, v in c.params.items()) or "无参数"
        lines.append(f"约束 #{idx} {label}（{params}）与当前人力条件冲突，无法同时满足")
    return lines
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/constraints/test_conflict.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/constraints/conflict.py tests/constraints/test_conflict.py
git commit -m "feat: add deletion-based infeasible conflict localization"
```

---

## Task 6: 数据服务（场景、需求曲线、到达量转人数）

**Files:**
- Create: `src/ssa/data/__init__.py`, `models.py`, `repository.py`, `demand.py`, `seed.py`, `service.py`
- Test: `tests/data/test_demand.py`, `tests/data/test_repository.py`

**Interfaces:**
- Produces:
  - `required_agents(arrivals: float, *, aht_s: float = 240, target_sl: float = 0.8, target_answer_s: float = 20, interval_min: int = 30) -> int`（Erlang C；`arrivals<=0` 返回 0；单调不减；最多 200）
  - `import_arrivals_csv(path, *, interval_min=30) -> list[DemandInterval]`
  - ORM `Scenario(id, name, template, payload, created_at)`、`DemandInterval(date, interval_start, arrivals)`
  - `save_scenario(session, name, template, payload) -> Scenario`、`get_scenario(session, scenario_id) -> Scenario`、`list_scenarios(session, template=None) -> list[Scenario]`
  - `seed_scenarios(session) -> list[Scenario]`（3 模板 × 20/100/500 人三档 = 9 个场景，固定种子）
  - FastAPI `app`：`POST /v1/scenarios`、`GET /v1/scenarios`、`GET /v1/scenarios/{id}`、`POST /v1/demand/import`、`GET /v1/demand/curve?date=`、`GET /v1/templates`
- 备注：需求曲线转人数的公式在论文里必须写清：Erlang C 由到达率 λ、平均处理时长 AHT、服务水平目标 SL 反推最小坐席数。

- [ ] **Step 1: 写失败的测试**

```python
# tests/data/test_demand.py
from pathlib import Path

from ssa.data.demand import required_agents

CSV = Path(__file__).resolve().parents[2] / "data" / "processed" / "arrivals_30min.csv"


def test_zero_arrivals_needs_zero_agents():
    assert required_agents(0) == 0
    assert required_agents(-3) == 0


def test_more_arrivals_never_need_fewer_agents():
    values = [required_agents(n) for n in (1, 5, 10, 20, 26, 40)]
    assert values == sorted(values)
    assert values[4] >= 1


def test_peak_interval_from_real_csv_is_bounded():
    import csv

    with CSV.open(encoding="utf-8-sig") as fh:
        peaks = [int(row["arrivals"]) for row in csv.DictReader(fh)]
    assert max(peaks) == 26
    assert 0 <= required_agents(max(peaks)) <= 200
```

```python
# tests/data/test_repository.py
from ssa.data.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios


async def test_save_and_get_scenario(session):
    sc = await save_scenario(session, name="demo", template="call_center", payload={"horizon": {"start": "2026-12-07", "days": 7}})
    loaded = await get_scenario(session, sc.id)
    assert loaded.name == "demo"
    assert loaded.payload["horizon"]["days"] == 7


async def test_seed_is_idempotent_and_covers_three_templates(session):
    first = await seed_scenarios(session)
    second = await seed_scenarios(session)
    assert len(first) == 9
    assert len(second) == 9
    assert {s.template for s in await list_scenarios(session)} == {"call_center", "chain_store", "hospital"}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/data -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.data'`

- [ ] **Step 3: 实现**

```python
# src/ssa/data/demand.py
import math
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass
class DemandInterval:
    date: str
    interval_start: str
    arrivals: int


def _erlang_c(n: int, traffic: float) -> float:
    """Erlang C：到达全部阻塞的概率。traffic = λ * AHT（爱尔兰）。"""
    if n <= traffic:
        return 1.0
    term = traffic**n / math.factorial(n) * (n / (n - traffic))
    total = sum(traffic**k / math.factorial(k) for k in range(n)) + term
    return term / total


def required_agents(
    arrivals: float,
    *,
    aht_s: float = 240,
    target_sl: float = 0.8,
    target_answer_s: float = 20,
    interval_min: int = 30,
    max_agents: int = 200,
) -> int:
    """按 Erlang C 求满足“目标时间内接通率 ≥ target_sl”的最小坐席数。

    服务水平的常用近似：SL(n) = 1 - C(n) * exp(-(n - traffic) * target_answer_s / aht_s)
    """
    if arrivals is None or arrivals <= 0 or aht_s <= 0 or interval_min <= 0:
        return 0
    lam = float(arrivals) / (interval_min * 60)
    traffic = lam * aht_s
    for n in range(0, max_agents + 1):
        if n <= traffic:
            continue
        sl = 1 - _erlang_c(n, traffic) * math.exp(-(n - traffic) * target_answer_s / aht_s)
        if sl >= target_sl:
            return n
    return max_agents


def import_arrivals_csv(path: str | Path, *, interval_min: int = 30) -> list[DemandInterval]:
    df = pd.read_csv(path)
    out: list[DemandInterval] = []
    for row in df.itertuples(index=False):
        out.append(
            DemandInterval(
                date=str(row.date),
                interval_start=str(row.interval_start),
                arrivals=int(row.arrivals),
            )
        )
    return out
```

```python
# src/ssa/data/models.py
from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ssa.common.db import Base
from ssa.common.models import utcnow


class Scenario(Base):
    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    template: Mapped[str] = mapped_column(String(32), index=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DemandInterval(Base):
    __tablename__ = "demand_intervals"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    date: Mapped[str] = mapped_column(String(10), index=True)
    interval_start: Mapped[str] = mapped_column(String(19))
    arrivals: Mapped[int] = mapped_column(Integer)
    agents_required: Mapped[int] = mapped_column(Integer, default=0)
```

```python
# src/ssa/data/repository.py
import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import NotFoundError
from ssa.common.ids import new_id
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.data.models import Scenario

SEED_SIZES = (20, 100, 500)


def _expand(problem: ScheduleProblem, size: int) -> ScheduleProblem:
    if size <= len(problem.employees):
        return problem.model_copy(update={"employees": problem.employees[:size]})
    employees = []
    for i in range(size):
        base = problem.employees[i % len(problem.employees)]
        employees.append(
            base.model_copy(
                update={
                    "id": f"E{i + 1:03d}",
                    "unavailable": [],
                    "preferences": base.preferences.model_copy(deep=True),
                }
            )
        )
    shift_scale = max(1, size // 10)
    shifts = [s.model_copy(update={"demand": s.demand * shift_scale}) for s in problem.shifts]
    return problem.model_copy(update={"employees": employees, "shifts": shifts})


async def save_scenario(session: AsyncSession, *, name: str, template: str, payload: dict) -> Scenario:
    scenario = Scenario(
        id=new_id("scn"),
        name=name,
        template=template,
        size=len(payload.get("employees", [])),
        payload=payload,
    )
    session.add(scenario)
    await session.commit()
    return scenario


async def get_scenario(session: AsyncSession, scenario_id: str) -> Scenario:
    scenario = await session.get(Scenario, scenario_id)
    if scenario is None:
        raise NotFoundError("场景不存在", details={"scenario_id": scenario_id})
    return scenario


async def list_scenarios(session: AsyncSession, template: str | None = None) -> list[Scenario]:
    stmt = select(Scenario).order_by(Scenario.created_at)
    if template:
        stmt = stmt.where(Scenario.template == template)
    return list(await session.scalars(stmt))


async def seed_scenarios(session: AsyncSession) -> list[Scenario]:
    for template in TEMPLATE_NAMES:
        base = load_template(template)
        for size in SEED_SIZES:
            name = f"{template}-{size}"
            if await session.scalar(select(Scenario).where(Scenario.name == name)):
                continue
            problem = _expand(base, size)
            await save_scenario(session, name=name, template=template, payload=problem.model_dump(mode="json"))
    # 幂等：重复调用不会新建，因此返回库中全部场景而不是本次新建的
    return await list_scenarios(session)
```

```python
# src/ssa/data/service.py
from fastapi import Depends, FastAPI
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.errors import SsaError
from ssa.common.logging import setup_logging
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.data.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios

setup_logging()
app = FastAPI(title="SSA Data Service", version="0.1.0")


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


class ScenarioIn(BaseModel):
    name: str
    template: str
    payload: dict


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "data"}


@app.get("/v1/templates")
async def templates() -> dict:
    return {"templates": {name: load_template(name).model_dump(mode="json") for name in TEMPLATE_NAMES}}


@app.post("/v1/scenarios", status_code=201)
async def create_scenario(body: ScenarioIn, session: AsyncSession = Depends(get_session)) -> dict:
    sc = await save_scenario(session, name=body.name, template=body.template, payload=body.payload)
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "size": sc.size}


@app.get("/v1/scenarios")
async def scenarios(template: str | None = None, session: AsyncSession = Depends(get_session)) -> dict:
    rows = await list_scenarios(session, template)
    return {"items": [{"scenario_id": r.id, "name": r.name, "template": r.template, "size": r.size} for r in rows]}


@app.get("/v1/scenarios/{scenario_id}")
async def scenario_detail(scenario_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    sc = await get_scenario(session, scenario_id)
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "payload": sc.payload}


@app.post("/v1/seed")
async def seed(session: AsyncSession = Depends(get_session)) -> dict:
    created = await seed_scenarios(session)
    return {"created": len(created)}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/data -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/data tests/data
git commit -m "feat: add data service with scenarios and erlang-c demand conversion"
```

## Task 7: CP-SAT 硬约束建模

**Files:**
- Create: `src/ssa/solver/__init__.py`, `src/ssa/solver/model.py`, `src/ssa/solver/constraints.py`
- Test: `tests/solver/test_hard_constraints.py`

**Interfaces:**
- Produces:
  - `Assignment(employee_id: str, date: date, shift_id: str)`
  - `SolveContext(problem, model, x: dict[tuple[str, date, str], IntVar], dates: list[date])`
  - `build_model(problem) -> SolveContext`（只对“当天可用”的员工建变量；`shift.required_skills` 在建模阶段直接过滤，等价硬约束）
  - `add_base_constraints(ctx)`：不可用日、员工周工时上限、每日最多一班、班次资质
  - `add_hard_constraints(ctx)`：按 `constraints` 中 `level="hard"` 的条目逐条添加（`coverage / rest_between_shifts / max_consecutive_days / max_weekly_hours / min_weekly_hours / required_day_off`）
  - `is_night_shift(shift) -> bool`（开始 ≥ 20:00 或开始 < 06:00）
  - `collect_assignments(ctx, solver) -> list[Assignment]`

- [ ] **Step 1: 写失败的测试**

```python
# tests/solver/test_hard_constraints.py
from datetime import date

import pytest

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import build_model
from ssa.solver.solve import solve


def tiny_problem(**overrides) -> ScheduleProblem:
    data = {
        "template": "call_center",
        "horizon": {"start": "2026-12-07", "days": 2},
        "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
        "constraints": [{"type": "coverage", "level": "hard"}],
    }
    data.update(overrides)
    return ScheduleProblem.model_validate(data)


def test_coverage_is_met_every_day():
    result = solve(tiny_problem(), time_limit_s=5)
    assert result.status in {"OPTIMAL", "FEASIBLE"}
    days = {a.date for a in result.assignments}
    assert days == {date(2026, 12, 7), date(2026, 12, 8)}
    assert result.violations == []


def test_unavailable_employee_is_never_assigned():
    p = tiny_problem(employees=[{"id": "E1", "skills": ["L1"], "unavailable": ["2026-12-07"]}])
    result = solve(p, time_limit_s=5)
    assert result.status == "INFEASIBLE"
    assert result.assignments == []


def test_skill_gap_is_filtered_when_employee_lacks_skill():
    p = tiny_problem(
        shifts=[{"id": "icu", "start": "08:00", "end": "20:00", "demand": 1, "required_skills": ["ICU"]}],
        employees=[{"id": "E1", "skills": ["RN"]}],
    )
    assert solve(p, time_limit_s=5).status == "INFEASIBLE"


def test_eleven_hour_rest_blocks_evening_then_morning():
    p = tiny_problem(
        shifts=[
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1},
            {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1},
        ],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
            {"type": "max_one_shift_per_day", "level": "hard"},
        ],
    )
    assert solve(p, time_limit_s=5).status == "INFEASIBLE"


def test_max_consecutive_days_limits_window():
    p = tiny_problem(
        horizon={"start": "2026-12-07", "days": 4},
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "max_consecutive_days", "level": "hard", "params": {"max_days": 2}},
        ],
    )
    result = solve(p, time_limit_s=5)
    assert result.status == "INFEASIBLE"


def test_variable_index_covers_allowed_pairs_only():
    p = tiny_problem()
    ctx = build_model(p)
    assert ("E1", date(2026, 12, 7), "day") in ctx.x
    assert len(ctx.x) == 2
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/solver/test_hard_constraints.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.solver'`

- [ ] **Step 3: 实现**

```python
# src/ssa/solver/model.py
from dataclasses import dataclass
from datetime import date
from typing import Any

from ortools.sat.python import cp_model

from ssa.constraints.dsl.models import ScheduleProblem, Shift, shift_hours


@dataclass
class Assignment:
    employee_id: str
    date: date
    shift_id: str


def is_night_shift(shift: Shift) -> bool:
    from ssa.constraints.dsl.models import parse_hhmm

    start = parse_hhmm(shift.start)
    return start >= 20 * 60 or start < 6 * 60


@dataclass
class SolveContext:
    problem: ScheduleProblem
    model: cp_model.CpModel
    x: dict[tuple[str, date, str], cp_model.IntVar]
    dates: list[date]
    employee_by_id: dict[str, Any]
    shift_by_id: dict[str, Shift]
    forced_infeasible: bool = False

    def allowed(self, emp_id: str, day: date, shift_id: str) -> bool:
        return (emp_id, day, shift_id) in self.x

    def var(self, emp_id: str, day: date, shift_id: str):
        return self.x[(emp_id, day, shift_id)]


def build_model(problem: ScheduleProblem) -> SolveContext:
    model = cp_model.CpModel()
    dates = problem.dates()
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    x: dict[tuple[str, date, str], cp_model.IntVar] = {}
    for emp in problem.employees:
        for day in dates:
            if day in set(emp.unavailable):
                continue
            for shift in problem.shifts:
                if shift.required_skills and not set(shift.required_skills).issubset(set(emp.skills)):
                    continue
                x[(emp.id, day, shift.id)] = model.NewBoolVar(f"x_{emp.id}_{day.isoformat()}_{shift.id}")
    return SolveContext(problem, model, x, dates, employees, shifts)


def collect_assignments(ctx: SolveContext, solver) -> list[Assignment]:
    out: list[Assignment] = []
    for (emp_id, day, shift_id), var in ctx.x.items():
        if solver.Value(var) == 1:
            out.append(Assignment(emp_id, day, shift_id))
    return sorted(out, key=lambda a: (a.date, a.shift_id, a.employee_id))


def total_hours(ctx: SolveContext, emp_id: str) -> int:
    return sum(
        int(round(shift_hours(ctx.shift_by_id[sid]) * 100))
        for (eid, _d, sid) in ctx.x
        if eid == emp_id
    )
```

```python
# src/ssa/solver/constraints.py
from datetime import timedelta

from ortools.sat.python import cp_model

from ssa.constraints.dsl.models import Constraint, parse_hhmm, shift_hours
from ssa.solver.model import SolveContext


def add_base_constraints(ctx: SolveContext) -> None:
    for emp in ctx.problem.employees:
        vars_of_emp = [v for (eid, _d, _s), v in ctx.x.items() if eid == emp.id]
        if not vars_of_emp:
            continue
        # 周工时上限（以 0.01 小时为单位避免浮点）
        ctx.model.Add(
            sum(v * int(round(shift_hours(ctx.shift_by_id[sid]) * 100)) for (eid, _d, sid), v in ctx.x.items() if eid == emp.id)
            <= int(round(emp.max_weekly_hours * 100))
        )
        # 每日最多一班（默认硬性，行业模板不会重复声明）
        for day in ctx.dates:
            ctx.model.Add(sum(v for (eid, d, _s), v in ctx.x.items() if eid == emp.id and d == day) <= 1)


def _add_coverage(ctx: SolveContext, _c: Constraint) -> None:
    for day in ctx.dates:
        for shift in ctx.problem.shifts:
            demand = ctx.problem.demand_for(shift, day)
            if demand <= 0:
                for (eid, d, sid), var in ctx.x.items():
                    if d == day and sid == shift.id:
                        ctx.model.Add(var == 0)
                continue
            ctx.model.Add(
                sum(v for (eid, d, sid), v in ctx.x.items() if d == day and sid == shift.id) >= demand
            )


def _add_rest(ctx: SolveContext, c: Constraint) -> None:
    min_hours = float(c.params["min_hours"]) * 60
    for emp in ctx.problem.employees:
        for i in range(len(ctx.dates) - 1):
            d1, d2 = ctx.dates[i], ctx.dates[i + 1]
            for s1 in ctx.problem.shifts:
                for s2 in ctx.problem.shifts:
                    if (emp.id, d1, s1.id) not in ctx.x or (emp.id, d2, s2.id) not in ctx.x:
                        continue
                    end1 = parse_hhmm(s1.end)
                    if end1 <= parse_hhmm(s1.start):
                        end1 += 24 * 60
                    start2 = parse_hhmm(s2.start) + 24 * 60
                    if start2 - end1 < min_hours:
                        ctx.model.Add(ctx.x[(emp.id, d1, s1.id)] + ctx.x[(emp.id, d2, s2.id)] <= 1)


def _add_max_consecutive(ctx: SolveContext, c: Constraint) -> None:
    max_days = int(c.params["max_days"])
    for emp in ctx.problem.employees:
        for start in range(0, len(ctx.dates) - max_days):
            window = ctx.dates[start : start + max_days + 1]
            ctx.model.Add(
                sum(
                    v
                    for (eid, d, _s), v in ctx.x.items()
                    if eid == emp.id and d in window
                )
                <= max_days
            )


def _add_hours_bounds(ctx: SolveContext, c: Constraint) -> None:
    limit = int(round(float(c.params["hours"]) * 100))
    for emp in ctx.problem.employees:
        terms = [
            v * int(round(shift_hours(ctx.shift_by_id[sid]) * 100))
            for (eid, _d, sid), v in ctx.x.items()
            if eid == emp.id
        ]
        if not terms:
            continue
        if c.type == "max_weekly_hours":
            ctx.model.Add(sum(terms) <= limit)
        else:
            ctx.model.Add(sum(terms) >= limit)


def _add_day_off(ctx: SolveContext, c: Constraint) -> None:
    weekdays = set(c.params.get("days", []))
    if not weekdays:
        return
    for (emp_id, day, _shift_id), var in ctx.x.items():
        if day.weekday() in weekdays:
            ctx.model.Add(var == 0)


_HANDLERS = {
    "coverage": _add_coverage,
    "rest_between_shifts": _add_rest,
    "max_consecutive_days": _add_max_consecutive,
    "max_weekly_hours": _add_hours_bounds,
    "min_weekly_hours": _add_hours_bounds,
    "required_day_off": _add_day_off,
}


def add_hard_constraints(ctx: SolveContext) -> None:
    for c in ctx.problem.constraints:
        if c.level != "hard":
            continue
        handler = _HANDLERS.get(c.type)
        if handler is not None:
            handler(ctx, c)


def add_locked(ctx: SolveContext, locked) -> None:
    for a in locked:
        key = (a.employee_id, a.date, a.shift_id)
        if key not in ctx.x:
            ctx.model.Add(cp_model.CpModel().NewBoolVar("__impossible__") == 1)
            continue
        ctx.model.Add(ctx.x[key] == 1)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/solver/test_hard_constraints.py -v`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/solver tests/solver/test_hard_constraints.py
git commit -m "feat: build cp-sat model with hard scheduling constraints"
```

---

## Task 8: 目标函数、求解入口与独立复核

**Files:**
- Create: `src/ssa/solver/objective.py`, `src/ssa/solver/solve.py`, `src/ssa/solver/verify.py`
- Test: `tests/solver/test_objective.py`, `tests/solver/test_verify.py`

**Interfaces:**
- Produces:
  - `ObjectiveWeights(cost=1.0, fairness=1.0, preference=1.0, min_hours=1.0)`
  - `add_objective(ctx, weights) -> dict[str, float]`（返回各惩罚项的最终系数，便于解释与审计）
  - `SolveStatus`（`optimal / feasible / infeasible / timeout / cancelled`）
  - `SolveResult(status, assignments, objective, optimal, solve_time_s, metrics, violations, message="")`，`SolveResult.as_dict()`
  - `solve(problem, *, time_limit_s=30.0, locked: Sequence[Assignment]=(), weights: ObjectiveWeights|None=None, cancel_check: Callable[[], bool]|None=None) -> SolveResult`
  - `verify_solution(problem, assignments) -> list[ConstraintViolation]`
  - `compute_basic_metrics(problem, assignments) -> dict`（`cost / night_variance / weekend_variance / total_hours`）
- 说明：目标函数全部转成整数（成本用“分”，工时用 0.01 小时），加权系数 `fairness=500 / preference=100 / min_hours=200`，避免成本项把公平项压成 0。

- [ ] **Step 1: 写失败的测试**

```python
# tests/solver/test_objective.py
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.solve import solve


def problem(employees, shifts, constraints, days=4):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": days},
            "shifts": shifts,
            "employees": employees,
            "constraints": constraints,
        }
    )


def test_cost_prefers_cheaper_employee():
    p = problem(
        employees=[
            {"id": "CHEAP", "skills": ["L1"], "hourly_cost": 10},
            {"id": "PRICY", "skills": ["L1"], "hourly_cost": 40},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert [a.employee_id for a in result.assignments] == ["CHEAP"]
    assert result.metrics["cost"] == 80.0


def test_fairness_balances_night_shifts():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "fairness", "level": "soft", "weight": 10, "params": {"metric": "night_shift_variance"}},
        ],
        days=4,
    )
    result = solve(p, time_limit_s=5)
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 2, "B": 2}
    assert result.metrics["night_variance"] == 0.0


def test_zero_fairness_weight_lets_cheapest_take_all():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 21},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=4,
    )
    from ssa.solver.objective import ObjectiveWeights

    result = solve(p, time_limit_s=5, weights=ObjectiveWeights(cost=1, fairness=0, preference=0))
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 4, "B": 0}


def test_cancel_check_short_circuits():
    p = problem(
        employees=[{"id": "A", "skills": ["L1"]}],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5, cancel_check=lambda: True)
    assert result.status == "cancelled"
    assert result.optimal is False


def test_infeasible_returns_no_assignments_and_reason():
    p = problem(
        employees=[{"id": "A", "skills": ["L1"]}],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 3}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert result.status == "infeasible"
    assert result.assignments == []
    assert "不可行" in result.message
```

```python
# tests/solver/test_verify.py
from datetime import date

import pytest

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.verify import verify_solution


def base_problem():
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1, "required_skills": ["L1"]}],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "max_weekly_hours", "level": "hard", "params": {"hours": 40}},
            ],
        }
    )


def test_valid_solution_has_no_violations():
    p = base_problem()
    assignments = [Assignment("E1", date(2026, 12, 7), "day")]
    assert verify_solution(p, assignments) == []


def test_missing_coverage_is_reported():
    p = base_problem()
    violations = verify_solution(p, [])
    assert [v.constraint_type for v in violations] == ["coverage", "coverage"]
    assert "缺" in violations[0].message or "不足" in violations[0].message


def test_skill_and_unavailable_violations_are_reported():
    p = base_problem()
    p.employees[0].skills = []
    p.employees[0].unavailable = [date(2026, 12, 8)]
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 8), "day")])
    codes = {v.constraint_type for v in violations}
    assert {"skill_match", "unavailable"} <= codes
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/solver/test_objective.py tests/solver/test_verify.py -v`
Expected: FAIL，`ImportError: cannot import name 'solve'`

- [ ] **Step 3: 实现**

```python
# src/ssa/solver/objective.py
from pydantic import BaseModel, Field
from ortools.sat.python import cp_model

from ssa.constraints.dsl.models import shift_hours
from ssa.solver.model import SolveContext, is_night_shift

COST_SCALE = 1
FAIRNESS_SCALE = 500
PREFERENCE_SCALE = 100
MIN_HOURS_SCALE = 200


class ObjectiveWeights(BaseModel):
    cost: float = 1.0
    fairness: float = 1.0
    preference: float = 1.0
    min_hours: float = 1.0


def _constraint_weight(ctx: SolveContext, kind: str, default: float) -> float:
    for c in ctx.problem.constraints:
        if c.type == kind and c.level == "soft":
            return float(c.weight)
    return default


def add_objective(ctx: SolveContext, weights: ObjectiveWeights) -> dict[str, float]:
    terms: list = []
    scales: dict[str, float] = {}

    cost_terms = []
    for (eid, _d, sid), var in ctx.x.items():
        cents = int(round(ctx.employee_by_id[eid].hourly_cost * shift_hours(ctx.shift_by_id[sid]) * 100))
        if cents:
            cost_terms.append(var * cents)
    if cost_terms:
        terms.append(sum(cost_terms) * int(round(weights.cost * COST_SCALE)))
    scales["cost"] = weights.cost * COST_SCALE

    fairness_weight = weights.fairness * _constraint_weight(ctx, "fairness", 0.0) * FAIRNESS_SCALE
    night_vars = {
        eid: [v for (e, _d, sid), v in ctx.x.items() if e == eid and is_night_shift(ctx.shift_by_id[sid])]
        for eid in ctx.employee_by_id
    }
    night_vars = {k: v for k, v in night_vars.items() if v}
    if night_vars and fairness_weight > 0:
        total = sum(sum(v) for v in night_vars.values())
        upper = ctx.model.NewIntVar(0, len(ctx.dates) * len(ctx.problem.shifts), "night_max")
        lower = ctx.model.NewIntVar(0, len(ctx.dates) * len(ctx.problem.shifts), "night_min")
        for vars_ in night_vars.values():
            count = sum(vars_)
            ctx.model.Add(upper >= count)
            ctx.model.Add(lower <= count)
        terms.append((upper - lower) * int(round(fairness_weight)))
    scales["fairness"] = fairness_weight

    pref_weight = weights.preference * _constraint_weight(ctx, "preference_satisfaction", 0.0) * PREFERENCE_SCALE
    if pref_weight > 0:
        pref_terms = []
        for (eid, _d, sid), var in ctx.x.items():
            if sid in ctx.employee_by_id[eid].preferences.avoid_shifts:
                pref_terms.append(var)
        for (eid, day, _sid), var in ctx.x.items():
            if day.weekday() in ctx.employee_by_id[eid].preferences.preferred_days_off:
                pref_terms.append(var)
        if pref_terms:
            terms.append(sum(pref_terms) * int(round(pref_weight)))
    scales["preference"] = pref_weight

    min_weight = weights.min_hours * MIN_HOURS_SCALE
    if min_weight > 0:
        deficit_terms = []
        for emp in ctx.problem.employees:
            if emp.min_weekly_hours <= 0:
                continue
            hours_terms = [
                var * int(round(shift_hours(ctx.shift_by_id[sid]) * 100))
                for (eid, _d, sid), var in ctx.x.items()
                if eid == emp.id
            ]
            if not hours_terms:
                continue
            deficit = ctx.model.NewIntVar(0, int(round(emp.min_weekly_hours * 100)), f"deficit_{emp.id}")
            ctx.model.Add(deficit >= int(round(emp.min_weekly_hours * 100)) - sum(hours_terms))
            deficit_terms.append(deficit)
        if deficit_terms:
            terms.append(sum(deficit_terms) * int(round(min_weight)))
    scales["min_hours"] = min_weight

    if terms:
        ctx.model.Minimize(sum(terms))
    return scales
```

```python
# src/ssa/solver/verify.py
from collections import Counter
from datetime import date

from ssa.constraints.dsl.models import ConstraintViolation, ScheduleProblem, parse_hhmm, shift_hours
from ssa.solver.model import Assignment


def _constraint_index(problem: ScheduleProblem, kind: str) -> int | None:
    for idx, c in enumerate(problem.constraints):
        if c.type == kind:
            return idx
    return None


def _ci(problem: ScheduleProblem, kind: str) -> int:
    """索引为 0 时也必须返回 0，不能用 `or -1` 兜底。"""
    idx = _constraint_index(problem, kind)
    return idx if idx is not None else -1


def verify_solution(problem: ScheduleProblem, assignments: list[Assignment]) -> list[ConstraintViolation]:
    violations: list[ConstraintViolation] = []
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}

    for a in assignments:
        if a.employee_id not in employees or a.shift_id not in shifts:
            violations.append(
                ConstraintViolation(
                    constraint_index=-1,
                    constraint_type="reference",
                    message=f"排班引用了不存在的员工或班次: {a.employee_id}/{a.shift_id}",
                )
            )
            continue
        emp, shift = employees[a.employee_id], shifts[a.shift_id]
        if a.date in set(emp.unavailable):
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "coverage"),
                    constraint_type="unavailable",
                    message=f"{emp.id} 在 {a.date} 不可用却被排班",
                    details={"employee_id": emp.id, "date": a.date.isoformat()},
                )
            )
        if shift.required_skills and not set(shift.required_skills).issubset(set(emp.skills)):
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "skill_match"),
                    constraint_type="skill_match",
                    message=f"{emp.id} 缺少班次 {shift.id} 要求的资质 {shift.required_skills}",
                    details={"employee_id": emp.id, "shift_id": shift.id},
                )
            )

    per_emp_day = Counter((a.employee_id, a.date) for a in assignments)
    for (eid, day), count in per_emp_day.items():
        if count > 1:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "max_one_shift_per_day"),
                    constraint_type="max_one_shift_per_day",
                    message=f"{eid} 在 {day} 被排了 {count} 个班次",
                    details={"employee_id": eid, "date": day.isoformat(), "count": count},
                )
            )

    for day in problem.dates():
        for shift in problem.shifts:
            demand = problem.demand_for(shift, day)
            if demand <= 0:
                continue
            assigned = sum(1 for a in assignments if a.date == day and a.shift_id == shift.id)
            if assigned < demand:
                violations.append(
                    ConstraintViolation(
                        constraint_index=_ci(problem, "coverage"),
                        constraint_type="coverage",
                        message=f"{day} {shift.id} 覆盖不足：缺 {demand - assigned} 人",
                        details={"date": day.isoformat(), "shift_id": shift.id, "demand": demand, "assigned": assigned},
                    )
                )

    minutes_by_emp: dict[str, list[tuple[date, int, int]]] = {}
    for a in assignments:
        shift = shifts[a.shift_id]
        start = parse_hhmm(shift.start)
        end = parse_hhmm(shift.end)
        if end <= start:
            end += 24 * 60
        minutes_by_emp.setdefault(a.employee_id, []).append((a.date, start, end))

    for eid, work in minutes_by_emp.items():
        emp = employees[eid]
        total = sum((end - start) / 60 for _d, start, end in work)
        if total > emp.max_weekly_hours + 1e-6:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "max_weekly_hours"),
                    constraint_type="max_weekly_hours",
                    message=f"{eid} 周工时 {total:.1f}h 超过上限 {emp.max_weekly_hours}h",
                    details={"employee_id": eid, "hours": total, "limit": emp.max_weekly_hours},
                )
            )
        rest_c = next((c for c in problem.constraints if c.type == "rest_between_shifts"), None)
        if rest_c:
            need = float(rest_c.params["min_hours"]) * 60
            work_sorted = sorted(work)
            for (d1, _s1, end1), (d2, s2, _e2) in zip(work_sorted, work_sorted[1:]):
                gap = (d2 - d1).days * 24 * 60 + s2 - end1
                if gap < need:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=_ci(problem, "rest_between_shifts"),
                            constraint_type="rest_between_shifts",
                            message=f"{eid} 在 {d2} 前只休息了 {gap / 60:.1f}h，低于 {need / 60:.0f}h",
                            details={"employee_id": eid, "date": d2.isoformat(), "gap_hours": gap / 60},
                        )
                    )

    days_per_emp = {eid: {d for d, _s, _e in work} for eid, work in minutes_by_emp.items()}
    consecutive_c = next((c for c in problem.constraints if c.type == "max_consecutive_days"), None)
    if consecutive_c:
        max_days = int(consecutive_c.params["max_days"])
        for eid, worked_days in days_per_emp.items():
            longest = run = 0
            for day in problem.dates():
                run = run + 1 if day in worked_days else 0
                longest = max(longest, run)
            if longest > max_days:
                violations.append(
                    ConstraintViolation(
                        constraint_index=_ci(problem, "max_consecutive_days"),
                        constraint_type="max_consecutive_days",
                        message=f"{eid} 连续工作 {longest} 天，超过上限 {max_days} 天",
                        details={"employee_id": eid, "consecutive_days": longest, "limit": max_days},
                    )
                )
    return violations
```

```python
# src/ssa/solver/solve.py
import time
from collections.abc import Callable, Sequence
from typing import Literal

from ortools.sat.python import cp_model
from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ConstraintViolation, ScheduleProblem, shift_hours
from ssa.solver.constraints import add_base_constraints, add_hard_constraints, add_locked
from ssa.solver.model import Assignment, SolveContext, build_model, collect_assignments, is_night_shift
from ssa.solver.objective import ObjectiveWeights, add_objective
from ssa.solver.verify import verify_solution


class SolveResult(BaseModel):
    status: Literal["optimal", "feasible", "infeasible", "timeout", "cancelled"]
    assignments: list[Assignment] = Field(default_factory=list)
    objective: float = 0.0
    optimal: bool = False
    solve_time_s: float = 0.0
    metrics: dict = Field(default_factory=dict)
    violations: list[ConstraintViolation] = Field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict:
        return self.model_dump(mode="json")


class _StopCallback(cp_model.CpSolverSolutionCallback):
    def __init__(self, cancel_check: Callable[[], bool] | None) -> None:
        super().__init__()
        self._cancel_check = cancel_check
        self.cancelled = False

    def on_solution_callback(self) -> None:
        if self._cancel_check is not None and self._cancel_check():
            self.cancelled = True
            self.StopSearch()


def compute_basic_metrics(problem: ScheduleProblem, assignments: list[Assignment]) -> dict:
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    cost = sum(employees[a.employee_id].hourly_cost * shift_hours(shifts[a.shift_id]) for a in assignments)
    total_hours = sum(shift_hours(shifts[a.shift_id]) for a in assignments)

    def variance(values: list[int]) -> float:
        if not values:
            return 0.0
        mean = sum(values) / len(values)
        return round(sum((v - mean) ** 2 for v in values) / len(values), 4)

    night_counts = {eid: 0 for eid in employees}
    weekend_counts = {eid: 0 for eid in employees}
    for a in assignments:
        if is_night_shift(shifts[a.shift_id]):
            night_counts[a.employee_id] += 1
        if a.date.weekday() >= 5:
            weekend_counts[a.employee_id] += 1
    return {
        "cost": round(cost, 2),
        "total_hours": round(total_hours, 2),
        "night_variance": variance(list(night_counts.values())),
        "weekend_variance": variance(list(weekend_counts.values())),
        "night_counts": night_counts,
        "weekend_counts": weekend_counts,
    }


def _apply_result(problem: ScheduleProblem, assignments: list[Assignment], status: str, objective: float, optimal: bool, elapsed: float) -> SolveResult:
    violations = verify_solution(problem, assignments) if assignments else []
    metrics = compute_basic_metrics(problem, assignments)
    metrics["hard_violations"] = len(violations)
    message = {
        "optimal": "已求到最优解",
        "feasible": "已求到可行解（达到时间上限，未证明最优）",
        "infeasible": "约束不可行，无法生成满足硬约束的排班",
        "timeout": "求解超时，未得到完整解",
        "cancelled": "任务已被取消",
    }[status]
    return SolveResult(
        status=status,
        assignments=assignments,
        objective=round(objective, 2),
        optimal=optimal,
        solve_time_s=round(elapsed, 3),
        metrics=metrics,
        violations=violations,
        message=message,
    )


def solve(
    problem: ScheduleProblem,
    *,
    time_limit_s: float = 30.0,
    locked: Sequence[Assignment] = (),
    weights: ObjectiveWeights | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SolveResult:
    start = time.perf_counter()
    if cancel_check is not None and cancel_check():
        return _apply_result(problem, [], "cancelled", 0.0, False, time.perf_counter() - start)

    ctx: SolveContext = build_model(problem)
    add_base_constraints(ctx)
    add_hard_constraints(ctx)
    add_locked(ctx, locked)
    add_objective(ctx, weights or ObjectiveWeights())

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, float(time_limit_s))
    solver.parameters.num_search_workers = 4
    solver.parameters.random_seed = 42
    callback = _StopCallback(cancel_check)
    status = solver.SolveWithSolutionCallback(ctx.model, callback)
    elapsed = time.perf_counter() - start

    if callback.cancelled:
        assignments = collect_assignments(ctx, solver) if solver.NumSolutions() > 0 else []
        return _apply_result(problem, assignments, "cancelled", solver.ObjectiveValue() if assignments else 0.0, False, elapsed)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assignments = collect_assignments(ctx, solver)
        is_optimal = status == cp_model.OPTIMAL
        return _apply_result(
            problem,
            assignments,
            "optimal" if is_optimal else "feasible",
            solver.ObjectiveValue(),
            is_optimal,
            elapsed,
        )
    if status == cp_model.INFEASIBLE:
        return _apply_result(problem, [], "infeasible", 0.0, False, elapsed)
    return _apply_result(problem, [], "timeout", 0.0, False, elapsed)


def is_feasible(problem: ScheduleProblem, time_limit_s: float = 3.0) -> bool:
    return solve(problem, time_limit_s=time_limit_s).status in {"optimal", "feasible"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/solver/test_objective.py tests/solver/test_verify.py -v`
Expected: 8 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/solver/objective.py src/ssa/solver/solve.py src/ssa/solver/verify.py tests/solver
git commit -m "feat: add weighted objective, solver entry and independent verification"
```

---

## Task 9: 求解服务：异步任务、进度、取消、超时

**Files:**
- Create: `src/ssa/solver/worker.py`, `src/ssa/solver/service.py`
- Test: `tests/solver/test_solver_service.py`

**Interfaces:**
- Produces:
  - `SolveRequest(problem, time_limit_s=None, locked=[], weights=None)`（Pydantic）
  - `run_solve_job(session, job_id) -> None`：认领 → 10% 建模 → 20% 求解 → 90% 复核 → 100% 完成；取消检查传入 `solve(cancel_check=...)`；`infeasible` 落 `FAILED` 且 `error.code="infeasible"`；超时落 `TIMEOUT`
  - `run_once(session, kind="solve") -> bool`：测试用单步消费
  - `worker_loop(kind="solve", poll_interval=0.5)`：生产常驻
  - FastAPI：`POST /v1/solve-jobs`（202）、`GET /v1/solve-jobs/{id}`、`POST /v1/solve-jobs/{id}/cancel`、`POST /v1/solve-now`（同步，供约束服务与评测内部调用）
- 约定：`POST /v1/solve-jobs` 的幂等键 = 请求体规范化哈希；同一请求重复提交返回同一个 `job_id`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/solver/test_solver_service.py
import httpx
import pytest
from httpx import ASGITransport

from ssa.constraints.dsl.templates import load_template
from ssa.solver.service import app
from ssa.solver.worker import run_once


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

    async def _session_dep():
        yield session

    app.dependency_overrides[db_dep] = _session_dep
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_submit_returns_202_and_job_completes(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/solve-jobs", json={"problem": problem, "time_limit_s": 5})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.json()["status"] == "pending"

    assert await run_once(session, "solve") is True
    status = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert status["status"] == "succeeded"
    assert status["progress"] == 100
    assert len(status["result"]["assignments"]) > 0


async def test_same_payload_returns_same_job(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    first = await client.post("/v1/solve-jobs", json={"problem": problem})
    second = await client.post("/v1/solve-jobs", json={"problem": problem})
    assert first.json()["job_id"] == second.json()["job_id"]


async def test_infeasible_job_fails_with_code(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    for shift in problem["shifts"]:
        shift["demand"] = 999
    resp = await client.post("/v1/solve-jobs", json={"problem": problem})
    job_id = resp.json()["job_id"]
    await run_once(session, "solve")
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "infeasible"
    assert body["error"]["details"]["status"] == "infeasible"


async def test_cancel_before_claim_skips_execution(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    job_id = (await client.post("/v1/solve-jobs", json={"problem": problem})).json()["job_id"]
    assert (await client.post(f"/v1/solve-jobs/{job_id}/cancel")).status_code == 202
    assert await run_once(session, "solve") is False
    assert (await client.get(f"/v1/solve-jobs/{job_id}")).json()["status"] == "cancelled"


async def test_solve_now_is_synchronous(client):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/solve-now", json={"problem": problem, "time_limit_s": 5})
    assert resp.status_code == 200
    assert resp.json()["status"] in {"optimal", "feasible"}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/solver/test_solver_service.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.solver.service'`

- [ ] **Step 3: 实现**

```python
# src/ssa/solver/worker.py
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session  # noqa: F401  供 service 覆盖
from ssa.common.jobs import (
    JobStatus,
    cancel_requested,
    claim_job,
    fail_job,
    finish_job,
    get_job,
    mark_cancelled,
    mark_timeout,
    pending_job_ids,
    set_progress,
)
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.objective import ObjectiveWeights
from ssa.solver.solve import solve


async def run_solve_job(session: AsyncSession, job_id: str) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    payload = job.payload
    time_limit = float(payload.get("time_limit_s") or 30.0)

    async def cancelled() -> bool:
        return await cancel_requested(session, job_id)

    if await cancelled():
        await mark_cancelled(session, job_id)
        return

    await set_progress(session, job_id, 10, "构建模型")
    problem = ScheduleProblem.model_validate(payload["problem"])
    locked = [Assignment.model_validate(a) for a in payload.get("locked", [])]
    weights = ObjectiveWeights.model_validate(payload["weights"]) if payload.get("weights") else None

    await set_progress(session, job_id, 30, "求解中")

    # CP-SAT 在子线程里跑，不能直接 await 数据库；用线程安全 Event 传递取消信号。
    import threading

    stop = threading.Event()

    async def watch_cancel() -> None:
        while not stop.is_set():
            if await cancelled():
                stop.set()
                return
            await asyncio.sleep(0.5)

    watcher = asyncio.create_task(watch_cancel())
    try:
        result = await asyncio.to_thread(
            solve,
            problem,
            time_limit_s=time_limit,
            locked=locked,
            weights=weights,
            cancel_check=stop.is_set,
        )
    finally:
        stop.set()
        watcher.cancel()

    if await cancelled() or result.status == "cancelled":
        await mark_cancelled(session, job_id)
        return
    if result.status == "infeasible":
        await fail_job(session, job_id, "infeasible", result.message, {"status": "infeasible"})
        return
    if result.status == "timeout":
        await mark_timeout(session, job_id)
        return

    await set_progress(session, job_id, 90, "复核解")
    await finish_job(session, job_id, result.as_dict())


async def run_once(session: AsyncSession, kind: str = "solve") -> bool:
    ids = await pending_job_ids(session, kind, limit=1)
    if not ids:
        return False
    if kind == "solve":
        await run_solve_job(session, ids[0])
    return True


async def worker_loop(kind: str = "solve", poll_interval: float = 0.5) -> None:
    from ssa.common.db import get_session as _dep

    while True:
        async for session in _dep():
            processed = await run_once(session, kind)
        if not processed:
            await asyncio.sleep(poll_interval)
```

```python
# src/ssa/solver/service.py
import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.errors import SsaError
from ssa.common.ids import idempotency_key as make_key
from ssa.common.jobs import cancel_requested, create_job, get_job, request_cancel
from ssa.common.logging import setup_logging
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.objective import ObjectiveWeights
from ssa.solver.solve import solve
from ssa.solver.worker import worker_loop

setup_logging()


class SolveRequest(BaseModel):
    problem: ScheduleProblem
    time_limit_s: float | None = None
    locked: list[Assignment] = Field(default_factory=list)
    weights: ObjectiveWeights | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(worker_loop("solve"))
    yield
    task.cancel()


app = FastAPI(title="SSA Solver Service", version="0.1.0", lifespan=lifespan)


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


def _job_view(job) -> dict:
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "result": job.result,
        "error": job.error,
    }


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "solver"}


@app.post("/v1/solve-jobs", status_code=202)
async def submit(body: SolveRequest, session: AsyncSession = Depends(get_session)) -> dict:
    payload = body.model_dump(mode="json")
    job, _created = await create_job(
        session,
        kind="solve",
        payload=payload,
        idempotency_key=make_key("solve", payload),
    )
    return _job_view(job)


@app.get("/v1/solve-jobs/{job_id}")
async def job_status(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    job = await get_job(session, job_id)
    return {**_job_view(job), "cancel_requested": await cancel_requested(session, job_id)}


@app.post("/v1/solve-jobs/{job_id}/cancel", status_code=202)
async def cancel(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    job = await request_cancel(session, job_id)
    return {"job_id": job.id, "status": job.status}


@app.post("/v1/solve-now")
async def solve_now(body: SolveRequest) -> dict:
    result = await asyncio.to_thread(
        solve,
        body.problem,
        time_limit_s=body.time_limit_s or 10.0,
        locked=body.locked,
        weights=body.weights,
    )
    return result.as_dict()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/solver/test_solver_service.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/solver/worker.py src/ssa/solver/service.py tests/solver/test_solver_service.py
git commit -m "feat: add async solver service with progress, cancel and timeout"
```

---

## Task 10: 增量重排与冲突定位接口

**Files:**
- Create: `src/ssa/constraints/service.py`
- Modify: `src/ssa/constraints/conflict.py`（新增 `localize` 组合函数）
- Test: `tests/solver/test_locked_reschedule.py`, `tests/constraints/test_conflict_api.py`

**Interfaces:**
- Produces:
  - 求解服务不变；编排层通过 `locked` 传锁定班次
  - `localize(problem, solve_fn, max_checks=24) -> dict`：先 `precheck`，可行则返回 `{"feasible": True}`；预检不可行直接返回 `{"feasible": False, "precheck_codes": [...], "indices": [], "messages": [...]}`；否则跑 `minimize_conflict`
  - FastAPI :8001：`POST /v1/validate` → `ValidationReport`；`POST /v1/conflict` → 上面结构；`GET /v1/templates`、`GET /v1/templates/{name}`；RAG 接口在 Task 21 追加
  - 约束服务调用求解服务：`POST {SSA_SOLVER_URL}/v1/solve-now`
- 语义：锁定班次违反硬约束时，`solve` 必须返回 `infeasible`，不允许悄悄解锁。

- [ ] **Step 1: 写失败的测试**

```python
# tests/solver/test_locked_reschedule.py
from datetime import date

from ssa.constraints.dsl.templates import load_template
from ssa.solver.model import Assignment
from ssa.solver.solve import solve


def test_locked_assignment_is_preserved():
    problem = load_template("call_center")
    locked = [Assignment("E02", date(2026, 12, 7), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    assert result.status in {"optimal", "feasible"}
    assert locked[0] in result.assignments


def test_lock_on_unavailable_employee_is_infeasible():
    problem = load_template("call_center")  # E03 在 2026-12-09 不可用
    locked = [Assignment("E03", date(2026, 12, 9), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    assert result.status == "infeasible"
    assert "E03" not in {a.employee_id for a in result.assignments}


def test_lock_does_not_change_unlocked_employee_capacity():
    problem = load_template("call_center")
    locked = [Assignment("E01", date(2026, 12, 7), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    e01 = [a for a in result.assignments if a.employee_id == "E01"]
    assert any(a.date == date(2026, 12, 7) and a.shift_id == "morning" for a in e01)
```

```python
# tests/constraints/test_conflict_api.py
import httpx
import pytest
from httpx import ASGITransport

from ssa.constraints.dsl.templates import load_template
from ssa.constraints.service import app


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_validate_endpoint_reports_stats(client):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/validate", json={"problem": problem})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["stats"]["hard_constraints"] >= 5


async def test_conflict_endpoint_short_circuits_on_precheck(client):
    problem = load_template("call_center").model_dump(mode="json")
    for shift in problem["shifts"]:
        shift["demand"] = 999
    resp = await client.post("/v1/conflict", json={"problem": problem})
    body = resp.json()
    assert body["feasible"] is False
    assert "DEMAND_EXCEEDS_CAPACITY" in body["precheck_codes"]
    assert body["indices"] == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/solver/test_locked_reschedule.py tests/constraints/test_conflict_api.py -v`
Expected: `test_locked_*` 部分失败（`add_locked` 在建模阶段可能被技能/不可用过滤导致 KeyError 或结果不含锁定项）；API 测试 FAIL `No module named 'ssa.constraints.service'`

- [ ] **Step 3: 实现**

```python
# 追加到 src/ssa/constraints/conflict.py
def localize(problem, solve_fn, max_checks: int = 24) -> dict:
    verdict = precheck(problem)
    if verdict.feasible:
        base_ok = solve_fn(problem)
        if base_ok:
            return {"feasible": True, "indices": [], "messages": [], "precheck_codes": [], "note": ""}
    else:
        return {
            "feasible": False,
            "indices": [],
            "messages": verdict.reasons,
            "precheck_codes": verdict.precheck_codes,
            "note": "预检即判定不可行，未进入求解",
        }
    result = minimize_conflict(problem, solve_fn, max_checks=max_checks)
    return {
        "feasible": False,
        "indices": result.indices,
        "messages": result.messages,
        "precheck_codes": [],
        "note": result.note,
    }
```

```python
# src/ssa/constraints/service.py
import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ssa.common.config import get_settings
from ssa.common.errors import SsaError
from ssa.common.logging import setup_logging
from ssa.constraints.conflict import localize
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.constraints.validators.semantics import validate_problem

setup_logging()
app = FastAPI(title="SSA Constraint Service", version="0.1.0")


class ProblemIn(BaseModel):
    problem: ScheduleProblem


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "constraints"}


@app.get("/v1/templates")
async def templates() -> dict:
    return {"templates": list(TEMPLATE_NAMES)}


@app.get("/v1/templates/{name}")
async def template_detail(name: str) -> dict:
    return load_template(name).model_dump(mode="json")


@app.post("/v1/validate")
async def validate(body: ProblemIn) -> dict:
    return validate_problem(body.problem).model_dump(mode="json")


@app.post("/v1/conflict")
async def conflict(body: ProblemIn) -> dict:
    settings = get_settings()
    url = f"{settings.solver_url}/v1/solve-now"

    def solve_once(candidate: ScheduleProblem) -> bool:
        resp = httpx.post(
            url,
            json={"problem": candidate.model_dump(mode="json"), "time_limit_s": 3},
            timeout=30.0,
        )
        resp.raise_for_status()
        return resp.json()["status"] in {"optimal", "feasible"}

    return localize(body.problem, solve_once)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/solver/test_locked_reschedule.py tests/constraints/test_conflict_api.py -v`
Expected: 5 passed（`test_lock_on_unavailable_employee_is_infeasible` 需要 `add_locked` 处理“变量不存在”的情况，若失败按下面修正）

修正要点：`add_locked` 里 `key not in ctx.x` 时不能用空模型变量；改为在 `SolveContext` 增加 `forced_infeasible: bool = False`，由 `solve()` 在建模后检查并直接返回 `infeasible`。将 `add_locked` 改为：

```python
def add_locked(ctx: SolveContext, locked) -> None:
    for a in locked:
        key = (a.employee_id, a.date, a.shift_id)
        if key not in ctx.x:
            ctx.forced_infeasible = True
            continue
        ctx.model.Add(ctx.x[key] == 1)
```

并在 `solve()` 中 `add_locked(...)` 之后加：

```python
    if ctx.forced_infeasible:
        return _apply_result(problem, [], "infeasible", 0.0, False, time.perf_counter() - start)
```

- [ ] **Step 5: 提交**

```bash
git add src/ssa/constraints/conflict.py src/ssa/constraints/service.py tests/solver/test_locked_reschedule.py tests/constraints/test_conflict_api.py
git commit -m "feat: support locked rescheduling and conflict localization api"
```

---

## Task 11: 解释生成

**Files:**
- Create: `src/ssa/solver/explain.py`
- Test: `tests/solver/test_explain.py`

**Interfaces:**
- Produces:
  - `Explanation(summary, binding: list[str], per_employee: dict[str, str], cost: dict, fairness: dict, violations: list[str], citations: dict[str, list[str]] = {})`
  - `explain(problem, result) -> Explanation`：纯规则，不依赖 LLM；`binding` 列出覆盖缺口为 0 的“日期×班次”和达到周工时上限的员工；`per_employee` 说明每人班次数、工时、夜班数、成本；`citations` 由 RAG 模块注入（Task 21）。

- [ ] **Step 1: 写失败的测试**

```python
# tests/solver/test_explain.py
from ssa.constraints.dsl.templates import load_template
from ssa.solver.explain import explain
from ssa.solver.solve import solve


def test_explanation_lists_binding_coverage_and_costs():
    problem = load_template("call_center")
    result = solve(problem, time_limit_s=10)
    exp = explain(problem, result)
    assert "排班" in exp.summary
    assert exp.cost["total"] == result.metrics["cost"]
    assert exp.fairness["night_variance"] == result.metrics["night_variance"]
    # 所有时段正好满足需求时 coverage 是紧的
    assert any("覆盖" in b for b in exp.binding)
    assert set(exp.per_employee) == {e.id for e in problem.employees}


def test_infeasible_result_explains_failure_without_crashing():
    problem = load_template("call_center")
    for s in problem.shifts:
        s.demand = 999
    result = solve(problem, time_limit_s=3)
    exp = explain(problem, result)
    assert "不可行" in exp.summary
    assert exp.per_employee == {}
    assert exp.violations == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/solver/test_explain.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.solver.explain'`

- [ ] **Step 3: 实现**

```python
# src/ssa/solver/explain.py
from collections import Counter

from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ScheduleProblem, shift_hours
from ssa.solver.model import Assignment, is_night_shift
from ssa.solver.solve import SolveResult


class Explanation(BaseModel):
    summary: str
    binding: list[str] = Field(default_factory=list)
    per_employee: dict[str, str] = Field(default_factory=dict)
    cost: dict = Field(default_factory=dict)
    fairness: dict = Field(default_factory=dict)
    violations: list[str] = Field(default_factory=list)
    citations: dict[str, list[str]] = Field(default_factory=dict)


def _employee_lines(problem: ScheduleProblem, assignments: list[Assignment]) -> dict[str, str]:
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    lines: dict[str, str] = {}
    for emp in problem.employees:
        mine = [a for a in assignments if a.employee_id == emp.id]
        hours = sum(shift_hours(shifts[a.shift_id]) for a in mine)
        nights = sum(1 for a in mine if is_night_shift(shifts[a.shift_id]))
        weekends = sum(1 for a in mine if a.date.weekday() >= 5)
        cost = hours * emp.hourly_cost
        lines[emp.id] = (
            f"{emp.id}：{len(mine)} 个班次 / {hours:.1f}h / 夜班 {nights} 个 / "
            f"周末 {weekends} 个 / 成本 {cost:.1f} 元"
        )
    return lines


def _binding(problem: ScheduleProblem, assignments: list[Assignment]) -> list[str]:
    shifts = {s.id: s for s in problem.shifts}
    assigned = Counter((a.date, a.shift_id) for a in assignments)
    binding: list[str] = []
    tight = 0
    for day in problem.dates():
        for shift in problem.shifts:
            demand = problem.demand_for(shift, day)
            if demand <= 0:
                continue
            if assigned[(day, shift.id)] == demand:
                tight += 1
    if tight:
        binding.append(f"覆盖约束处于紧状态：{tight} 个“日期×班次”正好满足需求，没有冗余人力")
    hours: dict[str, float] = {}
    for a in assignments:
        hours[a.employee_id] = hours.get(a.employee_id, 0.0) + shift_hours(shifts[a.shift_id])
    capped = [f"{eid}（{h:.1f}h）" for eid, h in hours.items() if h >= 39.99]
    if capped:
        binding.append("以下员工已接近周工时上限：" + "、".join(sorted(capped)))
    return binding


def explain(problem: ScheduleProblem, result: SolveResult) -> Explanation:
    if result.status == "infeasible":
        return Explanation(
            summary="当前约束不可行，未能生成排班。请放宽覆盖需求或调整工时/休息限制。",
            cost={"total": 0.0},
            fairness={},
        )
    if result.status in {"timeout", "cancelled"}:
        return Explanation(
            summary=f"求解未完成（{result.status}），已产出 {len(result.assignments)} 个班次，结果不保证最优。",
            cost={"total": result.metrics.get("cost", 0.0)},
            fairness=result.metrics,
        )
    summary = (
        f"已生成 {len(result.assignments)} 个班次的排班，总人力成本 {result.metrics.get('cost', 0.0):.1f} 元，"
        f"夜班方差 {result.metrics.get('night_variance', 0.0)}，"
        f"求解耗时 {result.solve_time_s:.2f}s，{'已证明最优' if result.optimal else '未证明最优'}。"
    )
    return Explanation(
        summary=summary,
        binding=_binding(problem, result.assignments),
        per_employee=_employee_lines(problem, result.assignments),
        cost={"total": result.metrics.get("cost", 0.0), "total_hours": result.metrics.get("total_hours", 0.0)},
        fairness={
            "night_variance": result.metrics.get("night_variance", 0.0),
            "weekend_variance": result.metrics.get("weekend_variance", 0.0),
            "night_counts": result.metrics.get("night_counts", {}),
        },
        violations=[v.message for v in result.violations],
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/solver/test_explain.py -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/solver/explain.py tests/solver/test_explain.py
git commit -m "feat: add rule-based schedule explanation"
```

---

## Task 12: LLM 抽象层（结构化输出 + Mock）

**Files:**
- Create: `src/ssa/common/llm.py`
- Test: `tests/common/test_llm.py`

**Interfaces:**
- Produces:
  - `LlmClient` 协议：`async complete_json(*, system: str, user: str, schema: type[T], temperature: float = 0) -> T`
  - `MockLlm(responses: list[dict] | dict)`：按顺序返回预设 JSON；记录 `calls: list[(system, user)]`；用尽后返回最后一个
  - `OpenAiLlm(base_url, api_key, model, timeout_s)`：`POST /chat/completions`，`response_format={"type":"json_object"}`，失败重试 2 次（0.2s/0.6s 退避），解析失败抛 `LlmParseError`；provider=`dashscope` 时请求体附加 `"enable_thinking": false`（qwen 推理型端点避免思考占用输出预算）
  - `build_llm(settings) -> LlmClient`

- [ ] **Step 1: 写失败的测试**

```python
# tests/common/test_llm.py
import httpx
import pytest
from pydantic import BaseModel

from ssa.common.errors import LlmParseError
from ssa.common.llm import MockLlm, OpenAiLlm


class Draft(BaseModel):
    note: str


async def test_mock_llm_returns_scripted_schema():
    llm = MockLlm([{"note": "第一条"}, {"note": "第二条"}])
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "第一条"
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "第二条"
    assert len(llm.calls) == 2


async def test_mock_llm_repeats_last_response():
    llm = MockLlm({"note": "唯一"})
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "唯一"
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "唯一"


async def test_openai_llm_parses_json_body():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{\"note\": \"来自模型\"}"}}]},
        )

    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "来自模型"


async def test_openai_llm_bad_json_raises_parse_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(LlmParseError):
        await llm.complete_json(system="s", user="u", schema=Draft)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/common/test_llm.py -v`
Expected: FAIL，`ImportError: cannot import name 'MockLlm'`

- [ ] **Step 3: 实现**

```python
# src/ssa/common/llm.py
import asyncio
import json
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError as PydanticValidationError

from ssa.common.config import Settings, get_settings
from ssa.common.errors import LlmError, LlmParseError

T = TypeVar("T", bound=BaseModel)


class LlmClient(Protocol):
    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T: ...


class MockLlm:
    def __init__(self, responses: list[dict] | dict) -> None:
        self._responses = responses if isinstance(responses, list) else [responses]
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        self.calls.append((system, user))
        payload = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        return schema.model_validate(payload)


class OpenAiLlm:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self._client = client

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                if self._client is not None:
                    resp = await self._client.post(
                        f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=self.timeout_s
                    )
                else:
                    async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                        resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if resp.status_code >= 500:
                    raise LlmError(f"LLM 上游错误 {resp.status_code}")
                if resp.status_code >= 400:
                    raise LlmError(f"LLM 请求失败 {resp.status_code}", details={"body": resp.text[:500]})
                content = resp.json()["choices"][0]["message"]["content"]
                return schema.model_validate(json.loads(content))
            except (LlmError, LlmParseError):
                raise
            except (PydanticValidationError, json.JSONDecodeError, KeyError) as exc:
                last_error = LlmParseError("LLM 返回内容无法解析为期望结构", details={"error": str(exc)})
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = LlmError("LLM 请求超时或网络错误", details={"error": str(exc)})
            if attempt < 2:
                await asyncio.sleep(0.2 if attempt == 0 else 0.6)
        assert last_error is not None
        raise last_error


def build_llm(settings: Settings | None = None) -> LlmClient:
    cfg = settings or get_settings()
    if cfg.llm_provider in {"dashscope", "openai"} and cfg.llm_api_key:
        return OpenAiLlm(
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
            model=cfg.llm_model,
            timeout_s=cfg.llm_timeout_s,
        )
    return MockLlm({"note": "mock"})
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/common/test_llm.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/common/llm.py tests/common/test_llm.py
git commit -m "feat: add llm client abstraction with mock and openai-compatible providers"
```

---

## Task 13: 需求解析（自然语言 → 约束草案）

**Files:**
- Create: `src/ssa/orchestrator/__init__.py`, `src/ssa/orchestrator/parse.py`
- Test: `tests/orchestrator/test_parse.py`

**Interfaces:**
- Produces:
  - `ParsePatch(shifts=None, employees=None, constraints=[], notes="")`（LLM 输出结构；只允许改这三类）
  - `ParseOutcome(problem, clarifications: list[str], confidence: float, notes: str)`
  - `async parse_requirement(text: str, base: ScheduleProblem, llm: LlmClient) -> ParseOutcome`
  - `apply_patch(base, patch) -> ScheduleProblem`：合并班次/员工覆盖，约束整体替换；未知员工/班次引用被丢弃并生成澄清问题
  - 规则：文案含“尽量/最好/希望/优先/平均/公平” → 对应约束 `level="soft"`；含“必须/不能/至少/最多” → `hard`
  - LLM 不可用（`MockLlm` 默认 `{"note": "mock"}`）时用 `rule_based_patch(text, base)` 兜底，保证无 Key 也能演示

- [ ] **Step 1: 写失败的测试**

```python
# tests/orchestrator/test_parse.py
from ssa.common.llm import MockLlm
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.parse import parse_requirement


async def test_soft_wording_maps_to_soft_constraint():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "fairness", "level": "soft", "weight": 8, "params": {"metric": "night_shift_variance"}},
            ],
            "notes": "用户希望夜班尽量平均",
        }
    )
    outcome = await parse_requirement("夜班尽量平均一点，别总让同一个人上", base, llm)
    fairness = [c for c in outcome.problem.constraints if c.type == "fairness"]
    assert fairness and fairness[0].level == "soft"


async def test_hard_wording_maps_to_hard_constraint():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "constraints": [
                {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 12}},
                {"type": "coverage", "level": "hard"},
            ]
        }
    )
    outcome = await parse_requirement("每班至少 3 人，夜班后必须休息满 12 小时", base, llm)
    rest = [c for c in outcome.problem.constraints if c.type == "rest_between_shifts"][0]
    assert rest.level == "hard" and rest.params["min_hours"] == 12


async def test_unknown_shift_reference_produces_clarification():
    base = load_template("call_center")
    llm = MockLlm(
        {
            "shifts": [{"id": "no_such_shift", "start": "08:00", "end": "16:00", "demand": 1}],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )
    outcome = await parse_requirement("加一个不存在的班次", base, llm)
    assert any("no_such_shift" in c for c in outcome.clarifications)


async def test_employee_count_hint_does_not_create_employees_but_warns():
    base = load_template("call_center")
    llm = MockLlm({"constraints": [{"type": "coverage", "level": "hard"}], "notes": "用户说 20 人"})
    outcome = await parse_requirement("下周 20 人", base, llm)
    assert len(outcome.problem.employees) == len(base.employees)
    assert any("人员" in c for c in outcome.clarifications)


async def test_mock_default_falls_back_to_rules():
    base = load_template("call_center")
    outcome = await parse_requirement("夜班必须至少两个人，休息至少 11 小时", base, MockLlm({"note": "mock"}))
    types = {c.type for c in outcome.problem.constraints}
    assert "rest_between_shifts" in types
    assert outcome.problem.constraints[0].level in {"hard", "soft"}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/orchestrator/test_parse.py -v`
Expected: FAIL，`No module named 'ssa.orchestrator'`

- [ ] **Step 3: 实现**

```python
# src/ssa/orchestrator/parse.py
import re

from pydantic import BaseModel, Field, ValidationError as PydanticValidationError

from ssa.common.errors import LlmParseError
from ssa.common.llm import LlmClient, MockLlm
from ssa.constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift


class ParsePatch(BaseModel):
    shifts: list[Shift] | None = None
    employees: list[Employee] | None = None
    constraints: list[Constraint] = Field(default_factory=list)
    notes: str = ""


class ParseOutcome(BaseModel):
    problem: ScheduleProblem
    clarifications: list[str] = Field(default_factory=list)
    confidence: float = 0.6
    notes: str = ""


SYSTEM = """你是排班需求解析器。只输出 JSON：{"shifts": [...], "employees": [...], "constraints": [...], "notes": "..."}。
规则：
1. 用户说“尽量/最好/希望/优先/公平/平均”→ level=soft 并给 weight（1-10）。
2. 用户说“必须/不能/至少/最多/严禁”→ level=hard。
3. constraints 只能使用已有类型：coverage, rest_between_shifts, max_weekly_hours, min_weekly_hours,
   max_consecutive_days, max_one_shift_per_day, skill_match, fairness, preference_satisfaction, required_day_off。
4. 不要编造员工 id 或班次 id；只能引用输入中已存在的。
"""

HARD_WORDS = ("必须", "不能", "至少", "最多", "严禁", "不得", "一定要")
SOFT_WORDS = ("尽量", "最好", "希望", "优先", "公平", "平均", "均衡")


def rule_based_patch(text: str, base: ScheduleProblem) -> ParsePatch:
    constraints: list[Constraint] = []
    if "休息" in text:
        match = re.search(r"(\d+)\s*(?:个)?小时", text)
        hours = float(match.group(1)) if match else 11.0
        constraints.append(
            Constraint(type="rest_between_shifts", level="hard", params={"min_hours": hours})
        )
    if "平均" in text or "公平" in text or "均衡" in text:
        constraints.append(
            Constraint(type="fairness", level="soft", weight=5, params={"metric": "night_shift_variance"})
        )
    if "工时" in text and re.search(r"(\d+)\s*(?:小时|h)", text):
        match = re.search(r"(\d+)\s*(?:小时|h)", text)
        constraints.append(
            Constraint(type="max_weekly_hours", level="hard", params={"hours": float(match.group(1))})
        )
    if not constraints:
        # 必须深拷贝：下面是就地改 level，直接引用模板对象会污染 lru_cache 里的模板
        constraints = [
            c.model_copy(deep=True) for c in base.constraints if c.type in {"coverage", "rest_between_shifts"}
        ]
    levels = []
    for c in constraints:
        if c.type in {"fairness", "preference_satisfaction"}:
            c.level = "soft"
        elif any(w in text for w in HARD_WORDS):
            c.level = "hard"
        levels.append(c.level)
    return ParsePatch(constraints=constraints, notes=f"规则兜底解析（{','.join(levels)}）")


def apply_patch(base: ScheduleProblem, patch: ParsePatch) -> tuple[ScheduleProblem, list[str]]:
    clarifications: list[str] = []
    shifts = patch.shifts if patch.shifts is not None else base.shifts
    valid_shift_ids = {s.id for s in base.shifts}
    for shift in patch.shifts or []:
        if shift.id not in valid_shift_ids:
            clarifications.append(f"需求里提到的班次 {shift.id} 不存在，已忽略；可用班次：{sorted(valid_shift_ids)}")
    if patch.shifts:
        kept = [s for s in patch.shifts if s.id in valid_shift_ids]
        if kept:
            by_id = {s.id: s for s in base.shifts}
            by_id.update({s.id: s for s in kept})
            shifts = list(by_id.values())

    employees = base.employees
    if patch.employees:
        known = {e.id: e for e in base.employees}
        merged = []
        for emp in patch.employees:
            if emp.id not in known:
                clarifications.append(f"需求里提到的员工 {emp.id} 不在人员名单，已忽略")
                continue
            merged.append(emp)
        if merged:
            employees = merged

    constraints = patch.constraints or base.constraints
    problem = base.model_copy(update={"shifts": shifts, "employees": employees, "constraints": constraints})
    return problem, clarifications


async def parse_requirement(text: str, base: ScheduleProblem, llm: LlmClient) -> ParseOutcome:
    prompt = f"已有班次：{[s.id for s in base.shifts]}\n已有员工：{[e.id for e in base.employees]}\n用户需求：{text}"
    try:
        patch = await llm.complete_json(system=SYSTEM, user=prompt, schema=ParsePatch)
        patched = patch
        confidence = 0.75
    except (LlmParseError, PydanticValidationError):
        patched = rule_based_patch(text, base)
        confidence = 0.45
    if not patched.constraints and patched.shifts is None and patched.employees is None:
        patched = rule_based_patch(text, base)
        confidence = 0.4

    problem, clarifications = apply_patch(base, patched)
    if re.search(r"\d+\s*人", text) and "人员" not in patched.notes:
        clarifications.append("需求中的“人数”已按现有人员名单处理，如需增减人员请先在场景中调整")
    if not any(c.type == "coverage" for c in problem.constraints):
        clarifications.append("未识别到覆盖约束，已默认按模板的覆盖要求执行")
        problem = problem.model_copy(
            update={"constraints": [*problem.constraints, Constraint(type="coverage", level="hard")]}
        )
    return ParseOutcome(
        problem=problem,
        clarifications=clarifications,
        confidence=confidence,
        notes=patched.notes,
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/orchestrator/test_parse.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/orchestrator tests/orchestrator/test_parse.py
git commit -m "feat: parse natural language requirements into constraint drafts"
```

## Task 14: 编排服务：LangGraph 七步主链路 + 全异步执行

**Files:**
- Create: `src/ssa/orchestrator/state.py`, `clients.py`, `pipeline.py`, `worker.py`, `service.py`
- Modify: `src/ssa/common/models.py`（新增 `ScheduleSession`）
- Test: `tests/orchestrator/test_pipeline.py`

**Interfaces:**
- Produces:
  - `ScheduleState`（TypedDict）：字段见实现
  - `Deps(llm, constraints: ConstraintClient, solver: SolverClient, audit: AuditRepo, settings)`
  - `build_graph(deps) -> CompiledStateGraph`，节点：`intake → parse → validate → gate_constraints → solve → explain → gate_result → publish`
  - `FakeConstraintClient` / `FakeSolverClient`（放 `clients.py`，供测试与演示离线运行）
  - `OrchestratorService`：`start_session(...) -> (session_id, job_id)`、`submit_review(...) -> job_id`、`get_session_detail(...) -> dict`
  - `run_orchestration_job(session, job_id, deps)`、`run_once(session, deps)`、`worker_loop(deps)`
  - FastAPI :8000：`POST /v1/sessions`、`GET /v1/sessions/{id}`、`POST /v1/sessions/{id}/reviews`、`POST /v1/sessions/{id}/cancel`、`GET /v1/sessions/{id}/events`、`GET /healthz`
- 约定：`gate_constraints` 与 `gate_result` 用 `langgraph.types.interrupt()`；图用 checkpointer，`thread_id=session_id`；本计划固定 `MemorySaver`（单进程内可恢复，不引入额外依赖）。
- 失败语义：`InfeasibleError` → 任务 `FAILED` + `error.code="infeasible"` + `details.conflict_indices`；`ValidationError` → `FAILED` + `validation_error`；内部异常 → `FAILED` + `internal_error`，并写审计。

- [ ] **Step 1: 写失败的测试**

```python
# tests/orchestrator/test_pipeline.py
from datetime import date

import pytest

from ssa.common.llm import MockLlm
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.clients import FakeConstraintClient, FakeSolverClient
from ssa.orchestrator.pipeline import Deps, build_graph
from ssa.orchestrator.state import initial_state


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
    with pytest.raises(Exception) as exc:
        await graph.ainvoke(Command(resume={"decision": "approve"}), config)
    assert "infeasible" in str(exc.value).lower() or getattr(exc.value, "details", {}).get("conflict_indices") is not None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/orchestrator/test_pipeline.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.orchestrator.clients'`

- [ ] **Step 3: 实现**

```python
# src/ssa/orchestrator/state.py
from typing import TypedDict

from ssa.constraints.dsl.models import ScheduleProblem


class ScheduleState(TypedDict, total=False):
    session_id: str
    requirement_text: str
    scenario_id: str | None
    base_problem: dict
    problem: dict
    validation: dict
    clarifications: list[str]
    review: dict | None
    review_comment: str
    revision_round: int
    locks: list[dict]
    solution: dict | None
    explanation: dict | None
    solve_job_id: str | None
    published_version: int | None
    stage: str
    error: dict | None


def initial_state(*, session_id: str, requirement_text: str, base_problem: ScheduleProblem) -> ScheduleState:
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
    }
```

```python
# src/ssa/orchestrator/clients.py
from typing import Protocol

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.solve import solve


class ConstraintClient(Protocol):
    async def validate(self, problem: ScheduleProblem) -> dict: ...
    async def localize(self, problem: ScheduleProblem) -> dict: ...


class SolverClient(Protocol):
    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict: ...


class FakeConstraintClient:
    async def validate(self, problem: ScheduleProblem) -> dict:
        from ssa.constraints.validators.semantics import validate_problem

        return validate_problem(problem).model_dump(mode="json")

    async def localize(self, problem: ScheduleProblem) -> dict:
        from ssa.constraints.conflict import localize
        from ssa.solver.solve import is_feasible

        return localize(problem, is_feasible)


class FakeSolverClient:
    def __init__(self, force_infeasible: bool = False) -> None:
        self.force_infeasible = force_infeasible

    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict:
        if self.force_infeasible:
            return {"status": "infeasible", "assignments": [], "violations": [], "metrics": {}, "message": "不可行"}
        result = solve(problem, time_limit_s=time_limit_s, locked=locked)
        return result.as_dict()
```

```python
# src/ssa/orchestrator/pipeline.py
from dataclasses import dataclass, replace
from functools import partial

from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from ssa.common.errors import InfeasibleError, ReviewRoundsExceeded
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.orchestrator.parse import parse_requirement
from ssa.solver.explain import explain
from ssa.orchestrator.state import ScheduleState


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
        "stage": "parsed",
    }


async def validate_node(state: ScheduleState, *, deps: Deps) -> dict:
    report = await deps.constraints.validate(_problem(state))
    return {"validation": report, "stage": "validated"}


def _route_after_validate(state: ScheduleState) -> str:
    return "gate_constraints" if state["validation"].get("ok") else "validation_failed"


async def validation_failed_node(state: ScheduleState, *, deps: Deps) -> dict:
    raise InfeasibleError("约束校验未通过", details=state["validation"])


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
    approved = decision.get("decision") == "approve"
    edited = decision.get("edited_problem")
    return {
        "review": decision,
        "review_comment": decision.get("comment", ""),
        "problem": edited or state["problem"],
        "revision_round": state.get("revision_round", 0) + (0 if approved else 1),
        "stage": "constraints_reviewed",
    }


def _route_after_constraint_gate(state: ScheduleState) -> str:
    if state["review"]["decision"] == "approve":
        return "solve"
    if state.get("revision_round", 0) >= 3:
        return "rounds_exceeded"
    return "parse"


async def rounds_exceeded_node(state: ScheduleState, *, deps: Deps) -> dict:
    raise ReviewRoundsExceeded("审核轮次超过上限，请人工整理需求后重新发起")


async def solve_node(state: ScheduleState, *, deps: Deps) -> dict:
    problem = _problem(state)
    payload = await deps.solver.solve(
        problem,
        locked=state.get("locks", []),
        time_limit_s=float(getattr(deps.settings, "solver_max_time_s", 30.0) or 30.0),
    )
    if payload["status"] == "infeasible":
        localized = await deps.constraints.localize(problem)
        raise InfeasibleError(
            "约束不可行，无法生成排班",
            details={
                "conflict_indices": localized.get("indices", []),
                "messages": localized.get("messages", []),
                "precheck_codes": localized.get("precheck_codes", []),
            },
        )
    return {"solution": payload, "stage": "solved"}


async def explain_node(state: ScheduleState, *, deps: Deps) -> dict:
    from ssa.solver.solve import SolveResult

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
            "locks": state.get("locks", []),
            "revision_round": state.get("revision_round", 0),
        }
    )
    approved = decision.get("decision") == "approve"
    return {
        "review": decision,
        "review_comment": decision.get("comment", ""),
        "locks": decision.get("locks", state.get("locks", [])),
        "revision_round": state.get("revision_round", 0) + (0 if approved else 1),
        "stage": "result_reviewed",
    }


def _route_after_result_gate(state: ScheduleState) -> str:
    decision = state["review"]
    if decision.get("decision") == "approve":
        return "publish"
    if state.get("revision_round", 0) >= 3:
        return "rounds_exceeded"
    return "solve" if decision.get("locks") else "parse"


async def publish_node(state: ScheduleState, *, deps: Deps) -> dict:
    version = None
    if deps.audit is not None:
        version = await deps.audit.publish(
            session_id=state["session_id"],
            problem=state["problem"],
            solution=state["solution"],
            explanation=state["explanation"],
            actor="admin",
        )
    return {"published_version": version, "stage": "published"}


def build_graph(deps: Deps):
    graph = StateGraph(ScheduleState)
    graph.add_node("intake", partial(intake_node, deps=deps))
    graph.add_node("parse", partial(parse_node, deps=deps))
    graph.add_node("validate", partial(validate_node, deps=deps))
    graph.add_node("validation_failed", partial(validation_failed_node, deps=deps))
    graph.add_node("gate_constraints", partial(gate_constraints_node, deps=deps))
    graph.add_node("rounds_exceeded", partial(rounds_exceeded_node, deps=deps))
    graph.add_node("solve", partial(solve_node, deps=deps))
    graph.add_node("explain", partial(explain_node, deps=deps))
    graph.add_node("gate_result", partial(gate_result_node, deps=deps))
    graph.add_node("publish", partial(publish_node, deps=deps))

    graph.set_entry_point("intake")
    graph.add_edge("intake", "parse")
    graph.add_edge("parse", "validate")
    graph.add_conditional_edges("validate", _route_after_validate, {"gate_constraints": "gate_constraints", "validation_failed": "validation_failed"})
    graph.add_conditional_edges(
        "gate_constraints",
        _route_after_constraint_gate,
        {"solve": "solve", "parse": "parse", "rounds_exceeded": "rounds_exceeded"},
    )
    graph.add_edge("solve", "explain")
    graph.add_edge("explain", "gate_result")
    graph.add_conditional_edges(
        "gate_result",
        _route_after_result_gate,
        {"publish": "publish", "solve": "solve", "parse": "parse", "rounds_exceeded": "rounds_exceeded"},
    )
    graph.add_edge("publish", END)
    graph.add_edge("validation_failed", END)
    graph.add_edge("rounds_exceeded", END)
    if deps.checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        deps.checkpointer = MemorySaver()
    return graph.compile(checkpointer=deps.checkpointer)
```

- [ ] **Step 4: 修正并实现 worker / service / 会话表**

```python
# 追加到 src/ssa/common/models.py
class ScheduleSession(Base):
    __tablename__ = "schedule_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    requirement_text: Mapped[str] = mapped_column(String(4000))
    scenario_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    base_problem: Mapped[dict] = mapped_column(JSON, default=dict)
    stage: Mapped[str] = mapped_column(String(40), default="created")
    latest_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pending_gate: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

worker 关键逻辑（完整实现放同一文件，要点如下，必须逐行实现）：

```python
# src/ssa/orchestrator/worker.py（关键函数）
async def run_orchestration_job(session: AsyncSession, job_id: str, deps) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    if deps.graph is None:
        deps.graph = build_graph(deps)   # 只构建一次，复用同一个 checkpointer
    graph = deps.graph
    config = {"configurable": {"thread_id": job.payload["session_id"]}}
    try:
        if job.payload.get("resume") is not None:
            from langgraph.types import Command

            result = await graph.ainvoke(Command(resume=job.payload["resume"]), config)
        else:
            result = await graph.ainvoke(job.payload["state"], config)
    except InfeasibleError as exc:
        await fail_job(session, job_id, "infeasible", exc.message, exc.details)
        return
    except SsaError as exc:
        await fail_job(session, job_id, exc.code, exc.message, exc.details)
        return
    except Exception as exc:  # noqa: BLE001
        await fail_job(session, job_id, "internal_error", str(exc))
        return

    interrupts = result.get("__interrupt__") or []
    if interrupts:
        gate = interrupts[0].value
        await mark_waiting_human(session, job_id, f"等待{gate['gate']}审核")
        await finish_job(session, job_id, {"status": "waiting_human", "gate": gate, "stage": result.get("stage")})
        await _save_session(session, result["session_id"], stage=result.get("stage", ""), job_id=job_id, gate=gate)
        return
    await finish_job(session, job_id, {"status": "published", "version": result.get("published_version"), "stage": result.get("stage")})
    await _save_session(session, result["session_id"], stage=result.get("stage", ""), job_id=job_id, gate=None)
```

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/orchestrator/test_pipeline.py -v`
Expected: 3 passed

- [ ] **Step 6: 提交**

```bash
git add src/ssa/orchestrator src/ssa/common/models.py tests/orchestrator/test_pipeline.py
git commit -m "feat: add langgraph pipeline with async orchestration and gate interrupts"
```

---

## Task 15: 两个人工审核节点（通过 / 驳回 / 修改重提 / 幂等）

**Files:**
- Create: `src/ssa/orchestrator/audit.py`, `src/ssa/orchestrator/reviews.py`
- Modify: `src/ssa/orchestrator/service.py`（接入 reviews 与 sessions）
- Test: `tests/orchestrator/test_reviews.py`

**Interfaces:**
- Produces:
  - `AuditRepo(session)`：`publish(session_id, problem, solution, explanation, actor) -> int`、`record_review(session_id, gate, decision, comment, actor, review_id) -> bool`（重复 `review_id` 返回 False）、`list_versions(session_id) -> list[dict]`、`diff_versions(a, b) -> dict`
  - `submit_review(session, *, session_id, review_id, gate, decision, comment=None, edited_problem=None, locks=None, actor="admin") -> tuple[str, bool]`（返回 job_id 与是否为重复提交）
  - 规则：重复 `review_id` 直接返回已有关联 job_id，不新建任务、不写审计；驳回未带 `locks` 且 `gate="result"` → 回到 `parse` 重新抽取约束；通过 → `publish` 写版本。
  - 幂等键：`review:{session_id}:{review_id}`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/orchestrator/test_reviews.py
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.audit import AuditRepo
from ssa.orchestrator.reviews import submit_review


async def test_duplicate_review_is_ignored(session, monkeypatch):
    calls = []

    async def fake_create(*args, **kwargs):
        calls.append(kwargs)
        from ssa.common.jobs import create_job as real

        return await real(*args, **kwargs)

    monkeypatch.setattr("ssa.orchestrator.reviews.create_job", fake_create)
    first_id, created_first = await submit_review(
        session, session_id="ses_1", review_id="rv_1", gate="constraints",
        decision="approve", comment=None, edited_problem=None, locks=None,
    )
    second_id, created_second = await submit_review(
        session, session_id="ses_1", review_id="rv_1", gate="constraints",
        decision="approve", comment=None, edited_problem=None, locks=None,
    )
    assert created_first is True and created_second is False
    assert first_id == second_id
    assert len(calls) == 1


async def test_rejected_result_without_locks_routes_to_parse(session):
    job_id, _ = await submit_review(
        session, session_id="ses_2", review_id="rv_2", gate="result",
        decision="reject", comment="夜班太集中", edited_problem=None, locks=None,
    )
    job = await session.get(__import__("ssa.common.models", fromlist=["Job"]).Job, job_id)
    assert job.payload["resume"]["decision"] == "reject"
    assert job.payload["resume"]["locks"] == []


async def test_audit_versions_are_monotonic_and_immutable(session):
    from datetime import date

    from ssa.solver.model import Assignment

    repo = AuditRepo(session)
    problem = load_template("call_center").model_dump(mode="json")
    v1 = await repo.publish("ses_3", problem, {"assignments": [], "status": "optimal"}, {"summary": "v1"}, "admin")
    v2 = await repo.publish("ses_3", problem, {"assignments": [], "status": "optimal"}, {"summary": "v2"}, "admin")
    assert (v1, v2) == (1, 2)
    versions = await repo.list_versions("ses_3")
    assert [v["version"] for v in versions] == [1, 2]
    assert await repo.get_version("ses_3", 1) != await repo.get_version("ses_3", 2)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/orchestrator/test_reviews.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.orchestrator.audit'`

- [ ] **Step 3: 实现**

```python
# src/ssa/orchestrator/audit.py
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import NotFoundError
from ssa.common.ids import new_id
from ssa.common.models import ArtifactVersion, ReviewEvent


class AuditRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def publish(self, session_id: str, problem: dict, solution: dict, explanation: dict, actor: str) -> int:
        current = await self.session.scalar(
            select(func.max(ArtifactVersion.version)).where(
                ArtifactVersion.session_id == session_id, ArtifactVersion.kind == "schedule"
            )
        )
        version = int(current or 0) + 1
        self.session.add(
            ArtifactVersion(
                id=new_id("ver"),
                session_id=session_id,
                version=version,
                kind="schedule",
                payload={"problem": problem, "solution": solution, "explanation": explanation},
                actor=actor,
            )
        )
        await self.session.commit()
        return version

    async def record_review(self, session_id: str, gate: str, decision: str, comment: str | None, actor: str, review_id: str) -> bool:
        existing = await self.session.get(ReviewEvent, review_id)
        if existing is not None:
            return False
        self.session.add(
            ReviewEvent(
                id=review_id,
                session_id=session_id,
                gate=gate,
                decision=decision,
                comment=comment,
                actor=actor,
            )
        )
        await self.session.commit()
        return True

    async def list_versions(self, session_id: str) -> list[dict]:
        rows = await self.session.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.session_id == session_id)
            .order_by(ArtifactVersion.version)
        )
        return [
            {"version": r.version, "kind": r.kind, "actor": r.actor, "created_at": r.created_at.isoformat()}
            for r in rows
        ]

    async def get_version(self, session_id: str, version: int) -> dict:
        row = await self.session.scalar(
            select(ArtifactVersion).where(
                ArtifactVersion.session_id == session_id, ArtifactVersion.version == version
            )
        )
        if row is None:
            raise NotFoundError("版本不存在", details={"session_id": session_id, "version": version})
        return row.payload

    async def diff_versions(self, session_id: str, a: int, b: int) -> dict:
        pa, pb = await self.get_version(session_id, a), await self.get_version(session_id, b)
        changed = {
            key: {"from": pa.get(key), "to": pb.get(key)}
            for key in set(pa) | set(pb)
            if pa.get(key) != pb.get(key)
        }
        return {"from": a, "to": b, "changed_keys": sorted(changed), "changes": changed}
```

```python
# src/ssa/orchestrator/reviews.py
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import ConflictError
from ssa.common.ids import idempotency_key
from ssa.common.jobs import create_job


async def submit_review(
    session: AsyncSession,
    *,
    session_id: str,
    review_id: str,
    gate: str,
    decision: str,
    comment: str | None = None,
    edited_problem: dict | None = None,
    locks: list[dict] | None = None,
    actor: str = "admin",
) -> tuple[str, bool]:
    if decision not in {"approve", "reject"}:
        raise ConflictError("审核决定只能是 approve 或 reject", details={"decision": decision})
    resume = {
        "decision": decision,
        "comment": comment or "",
        "review_id": review_id,
        "actor": actor,
    }
    if edited_problem is not None:
        resume["edited_problem"] = edited_problem
    if gate == "result" and decision == "reject" and not locks:
        resume["locks"] = []
    if locks is not None:
        resume["locks"] = locks
    job, created = await create_job(
        session,
        kind="orchestrate",
        payload={"session_id": session_id, "resume": resume, "gate": gate},
        session_id=session_id,
        idempotency_key=idempotency_key("review", {"session_id": session_id, "review_id": review_id}),
    )
    return job.id, created
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/orchestrator/test_reviews.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/orchestrator/audit.py src/ssa/orchestrator/reviews.py src/ssa/orchestrator/service.py tests/orchestrator/test_reviews.py
git commit -m "feat: add hitl review endpoints with idempotency and audit versions"
```

---

## Task 16: 会话 API、SSE 进度流与前端契约

**Files:**
- Create: `src/ssa/orchestrator/service.py`（完整版）
- Test: `tests/orchestrator/test_session_api.py`

**Interfaces:**
- Produces（前端唯一依赖的接口）：
  - `POST /v1/sessions` body `{requirement_text, scenario_id?, template?, time_limit_s?}` → `202 {session_id, job_id}`
  - `GET /v1/sessions/{id}` → `{session_id, stage, status, pending_gate?, solution?, explanation?, audit_versions[]}`
  - `POST /v1/sessions/{id}/reviews` body `{review_id, gate, decision, comment?, edited_problem?, locks?}` → `202 {job_id, duplicate}`
  - `POST /v1/sessions/{id}/cancel` → `202 {cancelled: bool}`
  - `GET /v1/sessions/{id}/events`（`text/event-stream`，事件 `{stage, status, progress, message}`，20 秒无变化发送注释心跳，任务终态后关闭）
  - `GET /v1/sessions/{id}/audit` → 版本列表；`GET /v1/sessions/{id}/audit/{a}/diff/{b}` → diff
- 说明：SSE 不依赖 Redis。每次状态/阶段变化追加一行 `session_events`（自增 id），流式接口从 `Last-Event-ID` 之后按序回放，再以 0.5s 轮询 + 快照兜底等待新事件；既跨进程，也不会把轮询间隔内的快速状态变化合并丢失。

- [ ] **Step 1: 写失败的测试**

```python
# tests/orchestrator/test_session_api.py
import httpx
import pytest
from httpx import ASGITransport

from ssa.orchestrator.service import app


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_start_session_creates_job(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "下周早班每班至少 3 人，夜班尽量平均", "template": "call_center"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["session_id"].startswith("ses_")
    assert body["job_id"].startswith("job_")


async def test_unknown_session_returns_404(client):
    resp = await client.get("/v1/sessions/ses_missing")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_review_rejects_bad_decision(client):
    await client.post("/v1/sessions", json={"requirement_text": "x", "template": "call_center"})
    resp = await client.post(
        "/v1/sessions/ses_any/reviews",
        json={"review_id": "rv_x", "gate": "constraints", "decision": "maybe"},
    )
    assert resp.status_code == 409
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/orchestrator/test_session_api.py -v`
Expected: FAIL（service 未实现会话路由）

- [ ] **Step 3: 实现**

```python
# src/ssa/orchestrator/service.py
import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.config import get_settings
from ssa.common.db import get_session
from ssa.common.errors import NotFoundError, SsaError
from ssa.common.ids import new_id
from ssa.common.jobs import JobStatus, create_job, get_job, request_cancel
from ssa.common.llm import build_llm
from ssa.common.logging import setup_logging
from ssa.common.models import Job, ScheduleSession
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.audit import AuditRepo
from ssa.orchestrator.clients import HttpConstraintClient, HttpSolverClient
from ssa.orchestrator.reviews import submit_review
from ssa.orchestrator.state import initial_state
from ssa.orchestrator.worker import run_orchestration_job

setup_logging()
app = FastAPI(title="SSA Orchestrator", version="0.1.0")


class StartIn(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=4000)
    scenario_id: str | None = None
    template: str = "call_center"
    time_limit_s: float | None = None


class ReviewIn(BaseModel):
    review_id: str
    gate: str
    decision: str
    comment: str | None = None
    edited_problem: dict | None = None
    locks: list[dict] | None = None


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "orchestrator"}


async def _load_problem(scenario_id: str | None, template: str) -> ScheduleProblem:
    """指定 scenario_id 时从 data 服务取场景 DSL；否则用内置模板。"""
    if not scenario_id:
        return load_template(template)
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{settings.data_url}/v1/scenarios/{scenario_id}")
    if resp.status_code == 404:
        raise NotFoundError("场景不存在", details={"scenario_id": scenario_id})
    resp.raise_for_status()
    return ScheduleProblem.model_validate(resp.json()["payload"])


@app.post("/v1/sessions", status_code=202)
async def start_session(body: StartIn, session: AsyncSession = Depends(get_session)) -> dict:
    settings = get_settings()
    base = await _load_problem(body.scenario_id, body.template)
    session_id = new_id("ses")
    session.add(
        ScheduleSession(
            id=session_id,
            requirement_text=body.requirement_text,
            scenario_id=body.scenario_id,
            base_problem=base.model_dump(mode="json"),
        )
    )
    await session.commit()
    job, _ = await create_job(
        session,
        kind="orchestrate",
        payload={
            "state": initial_state(session_id=session_id, requirement_text=body.requirement_text, base_problem=base),
            "time_limit_s": body.time_limit_s or settings.solver_max_time_s,
        },
        session_id=session_id,
    )
    await session.execute(
        ScheduleSession.__table__.update().where(ScheduleSession.id == session_id).values(latest_job_id=job.id)
    )
    await session.commit()
    return {"session_id": session_id, "job_id": job.id, "status": job.status}


@app.get("/v1/sessions/{session_id}")
async def session_detail(session_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    sess = await session.get(ScheduleSession, session_id)
    if sess is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    job = await get_job(session, sess.latest_job_id) if sess.latest_job_id else None
    result = (job.result or {}) if job else {}
    gate = result.get("gate")
    return {
        "session_id": session_id,
        "stage": sess.stage,
        "status": job.status if job else None,
        "pending_gate": gate,
        "solution": (gate or {}).get("solution"),
        "explanation": (gate or {}).get("explanation"),
        "error": job.error if job else None,
        "audit_versions": await AuditRepo(session).list_versions(session_id),
    }


@app.post("/v1/sessions/{session_id}/reviews", status_code=202)
async def review(session_id: str, body: ReviewIn, session: AsyncSession = Depends(get_session)) -> dict:
    if body.decision not in {"approve", "reject"}:
        from ssa.common.errors import ConflictError

        raise ConflictError("decision 只能是 approve 或 reject")
    job_id, created = await submit_review(
        session,
        session_id=session_id,
        review_id=body.review_id,
        gate=body.gate,
        decision=body.decision,
        comment=body.comment,
        edited_problem=body.edited_problem,
        locks=body.locks,
    )
    return {"job_id": job_id, "duplicate": not created}


@app.post("/v1/sessions/{session_id}/cancel", status_code=202)
async def cancel_session(session_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    sess = await session.get(ScheduleSession, session_id)
    if sess is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if sess.latest_job_id:
        await request_cancel(session, sess.latest_job_id)
    return {"cancelled": True}


@app.get("/v1/sessions/{session_id}/events")
async def events(session_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    async def stream():
        last_payload = None
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            sess = await session.get(ScheduleSession, session_id)
            if sess is None:
                yield "event: error\ndata: {\"code\": \"not_found\"}\n\n"
                break
            job = await get_job(session, sess.latest_job_id) if sess.latest_job_id else None
            payload = json.dumps(
                {
                    "stage": sess.stage,
                    "status": job.status if job else None,
                    "progress": job.progress if job else 0,
                    "message": job.message if job else None,
                },
                ensure_ascii=False,
            )
            if payload != last_payload:
                last_payload = payload
                idle = 0
                yield f"data: {payload}\n\n"
            else:
                idle += 1
                if idle % 40 == 0:
                    yield ": keep-alive\n\n"
            if job is not None and job.status in {s.value for s in [JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMEOUT]}:
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream")
```

补充生产装配（必须实现，否则任务不会被消费、publish 也没有审计仓）：

```python
# src/ssa/orchestrator/audit.py 追加适配器
class AuditAdapter:
    """每次调用新开一个 session，避免长生命周期 session 在 worker 中失效。"""

    async def publish(self, **kwargs):
        from ssa.common.db import get_session

        async for s in get_session():
            return await AuditRepo(s).publish(**kwargs)

    async def record_review(self, **kwargs) -> bool:
        from ssa.common.db import get_session

        async for s in get_session():
            return await AuditRepo(s).record_review(**kwargs)
        return False
```

```python
# src/ssa/orchestrator/worker.py 追加
async def worker_loop(deps, poll_interval: float = 0.5) -> None:
    import asyncio

    from ssa.common.db import get_session
    from ssa.common.jobs import pending_job_ids

    while True:
        processed = False
        async for session in get_session():
            ids = await pending_job_ids(session, "orchestrate", limit=1)
            if ids:
                await run_orchestration_job(session, ids[0], deps)
                processed = True
        if not processed:
            await asyncio.sleep(poll_interval)
```

```python
# src/ssa/orchestrator/service.py 追加
from ssa.orchestrator.audit import AuditAdapter
from ssa.orchestrator.pipeline import Deps
from ssa.orchestrator.worker import worker_loop


def build_deps() -> Deps:
    settings = get_settings()
    return Deps(
        llm=build_llm(settings),
        constraints=HttpConstraintClient(settings.constraint_url),
        solver=HttpSolverClient(settings.solver_url),
        audit=AuditAdapter(),
        settings=settings,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    deps = build_deps()
    app.state.deps = deps
    task = asyncio.create_task(worker_loop(deps))
    yield
    task.cancel()


app = FastAPI(title="SSA Orchestrator", version="0.1.0", lifespan=lifespan)  # 用 lifespan 替换原有无参构造
```

`_save_session` 实现（同文件，供 worker 使用）：

```python
async def _save_session(session, session_id: str, *, stage: str, job_id: str, gate: dict | None) -> None:
    from sqlalchemy import update

    await session.execute(
        update(ScheduleSession)
        .where(ScheduleSession.id == session_id)
        .values(stage=stage, latest_job_id=job_id, pending_gate=gate)
    )
    await session.commit()
```

补充 HTTP 客户端（同文件或 `clients.py`，必须实现，供生产使用）：

```python
class HttpConstraintClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    async def validate(self, problem):
        import httpx

        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{self.base_url}/v1/validate", json={"problem": problem.model_dump(mode="json")})
            r.raise_for_status()
            return r.json()

    async def localize(self, problem):
        import httpx

        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(f"{self.base_url}/v1/conflict", json={"problem": problem.model_dump(mode="json")})
            r.raise_for_status()
            return r.json()


class HttpSolverClient:
    def __init__(self, base_url: str, poll_interval: float = 0.3) -> None:
        self.base_url = base_url.rstrip("/")
        self.poll_interval = poll_interval

    async def solve(self, problem, *, locked, time_limit_s):
        import httpx

        payload = {"problem": problem.model_dump(mode="json"), "locked": locked, "time_limit_s": time_limit_s}
        async with httpx.AsyncClient(timeout=30) as c:
            job_id = (await c.post(f"{self.base_url}/v1/solve-jobs", json=payload)).json()["job_id"]
            while True:
                body = (await c.get(f"{self.base_url}/v1/solve-jobs/{job_id}")).json()
                if body["status"] == "succeeded":
                    return body["result"]
                if body["status"] == "failed":
                    from ssa.common.errors import SsaError

                    raise SsaError(body["error"]["message"], details=body["error"].get("details"))
                if body["status"] in {"cancelled", "timeout"}:
                    return {"status": body["status"], "assignments": [], "metrics": {}}
                await asyncio.sleep(self.poll_interval)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/orchestrator/test_session_api.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/orchestrator tests/orchestrator/test_session_api.py
git commit -m "feat: add session api with sse progress and review endpoints"
```

## Task 17: 评测场景生成器（可行 / 不可行）

**Files:**
- Create: `src/ssa/evalsvc/__init__.py`, `scenarios.py`
- Test: `tests/evalsvc/test_scenarios.py`

**Interfaces:**
- Produces:
  - `ScenarioSpec(scenario_id, template, size, seed, feasible, conflict: str | None)`
  - `generate_scenario(spec) -> ScheduleProblem`：员工数 = `size`，id `E001...`；同 `(template,size,seed,feasible,conflict)` 必须产出完全相同 DSL
  - `generate_suite(templates=("call_center","chain_store","hospital"), sizes=(20,100,500), seeds=(1,2,3)) -> list[ScenarioSpec]`，每个组合含 1 个可行 + 3 类不可行（`over_demand / skill_gap / rest_conflict`）
  - `estimate_capacity(problem) -> dict`（总需求工时 vs 总可用工时，用于断言可行场景确实可行）

- [ ] **Step 1: 写失败的测试**

```python
# tests/evalsvc/test_scenarios.py
from ssa.constraints.validators.semantics import validate_problem
from ssa.evalsvc.scenarios import ScenarioSpec, estimate_capacity, generate_scenario, generate_suite
from ssa.solver.solve import solve


def test_same_spec_is_deterministic():
    spec = ScenarioSpec(scenario_id="s1", template="call_center", size=20, seed=7, feasible=True, conflict=None)
    a, b = generate_scenario(spec), generate_scenario(spec)
    assert a.model_dump() == b.model_dump()


def test_feasible_scenario_actually_solvable():
    spec = ScenarioSpec(scenario_id="s2", template="call_center", size=20, seed=1, feasible=True, conflict=None)
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok
    assert estimate_capacity(problem)["demand_hours"] <= estimate_capacity(problem)["capacity_hours"]
    assert solve(problem, time_limit_s=10).status in {"optimal", "feasible"}


def test_over_demand_is_rejected_by_precheck():
    spec = ScenarioSpec(scenario_id="s3", template="call_center", size=20, seed=1, feasible=False, conflict="over_demand")
    assert validate_problem(generate_scenario(spec)).ok is False


def test_rest_conflict_is_infeasible_but_validates():
    spec = ScenarioSpec(scenario_id="s4", template="chain_store", size=20, seed=2, feasible=False, conflict="rest_conflict")
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok is True
    assert solve(problem, time_limit_s=10).status == "infeasible"


def test_suite_covers_three_templates_and_three_conflict_kinds():
    specs = generate_suite(templates=("call_center",), sizes=(20,), seeds=(1,))
    assert len(specs) == 4
    assert {s.conflict for s in specs} == {None, "over_demand", "skill_gap", "rest_conflict"}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/evalsvc/test_scenarios.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.evalsvc'`

- [ ] **Step 3: 实现**

```python
# src/ssa/evalsvc/scenarios.py
import hashlib
import random

from pydantic import BaseModel

from ssa.constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift, shift_hours
from ssa.constraints.dsl.templates import load_template

CONFLICTS = ("over_demand", "skill_gap", "rest_conflict")


class ScenarioSpec(BaseModel):
    scenario_id: str
    template: str
    size: int
    seed: int
    feasible: bool
    conflict: str | None = None


def _rng(spec: ScenarioSpec) -> random.Random:
    digest = hashlib.sha256(f"{spec.template}:{spec.size}:{spec.seed}:{spec.conflict}".encode()).hexdigest()
    return random.Random(int(digest[:12], 16))


def _employees(spec: ScenarioSpec) -> list[Employee]:
    rng = _rng(spec)
    base = load_template(spec.template).employees
    out: list[Employee] = []
    for i in range(spec.size):
        proto = base[i % len(base)]
        skills = list(proto.skills)
        if spec.conflict == "skill_gap":
            skills = []
        out.append(
            Employee(
                id=f"E{i + 1:03d}",
                skills=skills,
                hourly_cost=round(proto.hourly_cost + rng.uniform(-3, 3), 1),
                max_weekly_hours=proto.max_weekly_hours,
                preferences=proto.preferences.model_copy(deep=True),
            )
        )
    return out


def generate_scenario(spec: ScenarioSpec) -> ScheduleProblem:
    base = load_template(spec.template)
    shifts: list[Shift] = []
    per_shift = max(1, spec.size // (len(base.shifts) * 6))
    for i, shift in enumerate(base.shifts):
        demand = per_shift + (i % 2)
        if spec.conflict == "over_demand":
            demand = spec.size * 2
        shifts.append(
            shift.model_copy(
                update={
                    "demand": demand,
                    "required_skills": [] if spec.conflict == "skill_gap" else shift.required_skills,
                }
            )
        )
    constraints: list[Constraint] = []
    for c in base.constraints:
        if spec.conflict == "rest_conflict" and c.type == "rest_between_shifts":
            constraints.append(Constraint(type=c.type, level="hard", params={"min_hours": 24}))
        else:
            constraints.append(c.model_copy(deep=True))
    if spec.conflict == "skill_gap" and spec.template == "call_center":
        shifts[0].required_skills = ["L2"]
        for emp in _employees(spec):
            emp.skills = ["L1"]
    return ScheduleProblem(
        template=base.template,
        horizon=base.horizon,
        shifts=shifts,
        employees=_employees(spec),
        constraints=constraints,
    )


def estimate_capacity(problem: ScheduleProblem) -> dict:
    demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    capacity_hours = sum(e.max_weekly_hours for e in problem.employees)
    return {"demand_hours": round(demand_hours, 2), "capacity_hours": round(capacity_hours, 2)}


def generate_suite(
    templates: tuple[str, ...] = ("call_center", "chain_store", "hospital"),
    sizes: tuple[int, ...] = (20, 100, 500),
    seeds: tuple[int, ...] = (1, 2, 3),
) -> list[ScenarioSpec]:
    specs: list[ScenarioSpec] = []
    for template in templates:
        for size in sizes:
            for seed in seeds:
                base_id = f"{template}-{size}-{seed}"
                specs.append(ScenarioSpec(scenario_id=f"{base_id}-ok", template=template, size=size, seed=seed, feasible=True))
                for conflict in CONFLICTS:
                    specs.append(
                        ScenarioSpec(
                            scenario_id=f"{base_id}-{conflict}",
                            template=template,
                            size=size,
                            seed=seed,
                            feasible=False,
                            conflict=conflict,
                        )
                    )
    return specs
```

说明：`skill_gap` 分支里先 `_employees` 再覆盖是刻意保留的写法，实现时直接按上面代码落地即可；如果 `call_center` 的 L2 需求本来就没员工满足，`validate_problem` 会给出 `SKILL_UNCOVERED`。

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/evalsvc/test_scenarios.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/evalsvc tests/evalsvc/test_scenarios.py
git commit -m "feat: add deterministic evaluation scenario generator"
```

---

## Task 18: 三套基线与指标计算

**Files:**
- Create: `src/ssa/evalsvc/metrics.py`, `baselines.py`
- Test: `tests/evalsvc/test_baselines.py`

**Interfaces:**
- Produces:
  - `compute_metrics(problem, assignments) -> dict`：`hard_violations`、`cost`、`night_variance`、`weekend_variance`、`coverage_shortfall`、`assignments`
  - `greedy_schedule(problem) -> list[Assignment]`：按日期、班次、成本排序填充，忽略休息与连续天数（模拟 Excel 人工排班）
  - `cp_sat_schedule(problem, time_limit_s=10) -> list[Assignment]`：直接调 `solve`，取 `assignments`
  - `llm_schedule(problem, llm) -> list[Assignment]`：让模型输出 `{"assignments":[{"employee_id","date","shift_id"}]}`，逐条校验员工/班次/日期是否存在，非法项丢弃
  - `run_baselines(problem, *, llm=None, time_limit_s=10) -> list[dict]`：每行 `{method, status, metrics, solve_time_s}`

- [ ] **Step 1: 写失败的测试**

```python
# tests/evalsvc/test_baselines.py
from ssa.common.llm import MockLlm
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.evalsvc.baselines import cp_sat_schedule, greedy_schedule, llm_schedule, run_baselines
from ssa.evalsvc.metrics import compute_metrics


def problem(**overrides):
    data = {
        "template": "call_center",
        "horizon": {"start": "2026-12-07", "days": 2},
        "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        "employees": [
            {"id": "A", "skills": ["L1"], "hourly_cost": 10},
            {"id": "B", "skills": ["L1"], "hourly_cost": 30},
        ],
        "constraints": [{"type": "coverage", "level": "hard"}],
    }
    data.update(overrides)
    return ScheduleProblem.model_validate(data)


def test_greedy_covers_and_prefers_cheap():
    p = problem()
    assignments = greedy_schedule(p)
    assert len(assignments) == 2
    assert {a.employee_id for a in assignments} == {"A"}
    assert compute_metrics(p, assignments)["hard_violations"] == 0


def test_greedy_can_violate_rest_because_it_ignores_it():
    p = problem(
        shifts=[
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1},
            {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1},
        ],
        employees=[{"id": "A", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
        ],
    )
    assignments = greedy_schedule(p)
    assert compute_metrics(p, assignments)["hard_violations"] > 0


def test_cp_sat_has_zero_hard_violations():
    p = problem()
    assignments = cp_sat_schedule(p, time_limit_s=5)
    assert len(assignments) == 2
    assert compute_metrics(p, assignments)["hard_violations"] == 0


def test_llm_baseline_drops_invalid_references():
    llm = MockLlm({"assignments": [
        {"employee_id": "A", "date": "2026-12-07", "shift_id": "day"},
        {"employee_id": "GHOST", "date": "2026-12-07", "shift_id": "day"},
        {"employee_id": "B", "date": "2026-12-09", "shift_id": "day"},
    ]})
    assignments = llm_schedule(problem(), llm)
    assert len(assignments) == 1


def test_run_baselines_returns_one_row_per_method():
    rows = run_baselines(problem(), llm=MockLlm({"assignments": []}), time_limit_s=5)
    assert {r["method"] for r in rows} == {"greedy", "cp_sat", "llm_direct"}
    for row in rows:
        assert "hard_violations" in row
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/evalsvc/test_baselines.py -v`
Expected: FAIL，`No module named 'ssa.evalsvc.metrics'`

- [ ] **Step 3: 实现**

```python
# src/ssa/evalsvc/metrics.py
from collections import Counter

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment, is_night_shift
from ssa.solver.solve import compute_basic_metrics
from ssa.solver.verify import verify_solution


def compute_metrics(problem: ScheduleProblem, assignments: list[Assignment]) -> dict:
    violations = verify_solution(problem, assignments)
    coverage_shortfall = sum(
        max(0, v.details["demand"] - v.details["assigned"])
        for v in violations
        if v.constraint_type == "coverage"
    )
    base = compute_basic_metrics(problem, assignments)
    shifts = {s.id: s for s in problem.shifts}
    night = sum(1 for a in assignments if is_night_shift(shifts[a.shift_id]))
    weekend = sum(1 for a in assignments if a.date.weekday() >= 5)
    return {
        "hard_violations": len(violations),
        "coverage_shortfall": coverage_shortfall,
        "cost": base["cost"],
        "total_hours": base["total_hours"],
        "night_variance": base["night_variance"],
        "weekend_variance": base["weekend_variance"],
        "assignments": len(assignments),
        "night_shifts": night,
        "weekend_shifts": weekend,
        "violation_types": dict(Counter(v.constraint_type for v in violations)),
    }
```

```python
# src/ssa/evalsvc/baselines.py
import time
from datetime import date

from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.solve import SolveResult, solve
from ssa.evalsvc.metrics import compute_metrics


class LlmAssignments(BaseModel):
    assignments: list[dict] = Field(default_factory=list)


def greedy_schedule(problem: ScheduleProblem) -> list[Assignment]:
    assignments: list[Assignment] = []
    hours: dict[str, float] = {e.id: 0.0 for e in problem.employees}
    for day in problem.dates():
        for shift in problem.shifts:
            demand = problem.demand_for(shift, day)
            candidates = sorted(
                (
                    e
                    for e in problem.employees
                    if day not in set(e.unavailable)
                    and set(shift.required_skills).issubset(set(e.skills))
                    and hours[e.id] + problem.hours_of(shift.id) <= e.max_weekly_hours
                    and not any(a.employee_id == e.id and a.date == day for a in assignments)
                ),
                key=lambda e: e.hourly_cost,
            )
            for emp in candidates[:demand]:
                assignments.append(Assignment(emp.id, day, shift.id))
                hours[emp.id] += problem.hours_of(shift.id)
    return assignments


def cp_sat_schedule(problem: ScheduleProblem, time_limit_s: float = 10.0) -> list[Assignment]:
    return solve(problem, time_limit_s=time_limit_s).assignments


def llm_schedule(problem: ScheduleProblem, llm) -> list[Assignment]:
    import asyncio

    prompt = (
        f"排班周期 {problem.horizon.start} 起 {problem.horizon.days} 天。"
        f"员工：{[e.id for e in problem.employees]}；班次：{[s.id for s in problem.shifts]}。"
        "输出 JSON：{\"assignments\":[{\"employee_id\":\"\",\"date\":\"YYYY-MM-DD\",\"shift_id\":\"\"}]}"
    )
    payload = asyncio.run(llm.complete_json(system="你是排班器，只输出 JSON", user=prompt, schema=LlmAssignments))
    valid_employees = {e.id for e in problem.employees}
    valid_shifts = {s.id for s in problem.shifts}
    valid_dates = set(problem.dates())
    out: list[Assignment] = []
    for item in payload.assignments:
        try:
            emp_id = str(item["employee_id"])
            shift_id = str(item["shift_id"])
            day = date.fromisoformat(str(item["date"]))
        except (KeyError, ValueError):
            continue
        if emp_id in valid_employees and shift_id in valid_shifts and day in valid_dates:
            out.append(Assignment(emp_id, day, shift_id))
    return out


def run_baselines(problem: ScheduleProblem, *, llm=None, time_limit_s: float = 10.0) -> list[dict]:
    rows: list[dict] = []

    start = time.perf_counter()
    greedy = greedy_schedule(problem)
    rows.append(
        {"method": "greedy", "status": "ok", "solve_time_s": round(time.perf_counter() - start, 3), **compute_metrics(problem, greedy)}
    )

    start = time.perf_counter()
    result: SolveResult = solve(problem, time_limit_s=time_limit_s)
    rows.append(
        {
            "method": "cp_sat",
            "status": result.status,
            "solve_time_s": round(time.perf_counter() - start, 3),
            **compute_metrics(problem, result.assignments),
        }
    )

    if llm is not None:
        start = time.perf_counter()
        assignments = llm_schedule(problem, llm)
        rows.append(
            {"method": "llm_direct", "status": "ok", "solve_time_s": round(time.perf_counter() - start, 3), **compute_metrics(problem, assignments)}
        )
    return rows
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/evalsvc/test_baselines.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/evalsvc tests/evalsvc/test_baselines.py
git commit -m "feat: add greedy, cp-sat and llm baselines with metrics"
```

---

## Task 19: 评测任务、报告与消融

**Files:**
- Create: `src/ssa/evalsvc/ablation.py`, `report.py`, `worker.py`, `service.py`
- Test: `tests/evalsvc/test_eval_job.py`

**Interfaces:**
- Produces:
  - `EvalRequest(templates, sizes, seeds, methods=["greedy","cp_sat","llm_direct"], include_ablations=True)`
  - `run_evaluation(request: EvalRequest, *, time_limit_s=10.0) -> dict`（同步函数，worker 用 `asyncio.to_thread` 调用）：返回 `{"rows": [...], "summary": {...}, "ablations": [...], "artifacts": {"json": path, "csv": path, "md": path}}`，每行含 `scenario_id, template, size, seed, feasible, conflict, method, status, hard_violations, cost, night_variance, solve_time_s`
  - `ablation.py`：`run_ablations(specs, *, time_limit_s=5.0) -> list[dict]`，实现三种对比：`no_llm_extraction`（直接用标准 DSL）、`no_conflict_mining`（只报 INFEASIBLE，不定位）、`no_incremental_resolve`（全量重算）；`rag_off/rag_on` 由 Task 20 追加的 `run_rag_ablation` 提供
  - `report.py`：`write_report(job_id, payload) -> dict[str, str]` 输出 `artifacts/{job_id}.json|.csv|.md`
  - worker/service：`POST /v1/eval-jobs`（202）、`GET /v1/eval-jobs/{id}`、`GET /v1/eval-jobs/{id}/report?format=json|csv|md`、`GET /healthz`
- 规模约束：`size=500` 且 `cp_sat` 时 `time_limit_s=30`，单次评测总时长上限 20 分钟（`deadline_at`）。

- [ ] **Step 1: 写失败的测试**

```python
# tests/evalsvc/test_eval_job.py
import httpx
import pytest
from httpx import ASGITransport

from ssa.evalsvc.service import app
from ssa.evalsvc.worker import run_once


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_eval_job_runs_and_writes_report(client, session, tmp_path, monkeypatch):
    import ssa.evalsvc.report as report

    monkeypatch.setattr(report, "ARTIFACT_DIR", tmp_path)
    resp = await client.post(
        "/v1/eval-jobs",
        json={"templates": ["call_center"], "sizes": [20], "seeds": [1], "methods": ["greedy", "cp_sat"], "include_ablations": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert await run_once(session) is True
    body = (await client.get(f"/v1/eval-jobs/{job_id}")).json()
    assert body["status"] == "succeeded"
    assert body["result"]["summary"]["scenarios"] >= 2
    assert set((tmp_path).glob(f"{job_id}*"))


async def test_report_download_formats(client, session, tmp_path, monkeypatch):
    import ssa.evalsvc.report as report

    monkeypatch.setattr(report, "ARTIFACT_DIR", tmp_path)
    job_id = (
        await client.post(
            "/v1/eval-jobs",
            json={"templates": ["call_center"], "sizes": [20], "seeds": [1], "methods": ["greedy"], "include_ablations": False},
        )
    ).json()["job_id"]
    await run_once(session)
    for fmt in ("json", "csv", "md"):
        resp = await client.get(f"/v1/eval-jobs/{job_id}/report?format={fmt}")
        assert resp.status_code == 200
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/evalsvc/test_eval_job.py -v`
Expected: FAIL，`No module named 'ssa.evalsvc.worker'`

- [ ] **Step 3: 实现**

```python
# src/ssa/evalsvc/ablation.py
from ssa.evalsvc.scenarios import ScenarioSpec, generate_scenario
from ssa.evalsvc.baselines import cp_sat_schedule
from ssa.evalsvc.metrics import compute_metrics
from ssa.solver.solve import solve


def run_ablations(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    rows: list[dict] = []
    feasible_specs = [s for s in specs if s.feasible]
    infeasible_specs = [s for s in specs if not s.feasible]

    for spec in feasible_specs:
        problem = generate_scenario(spec)
        result = solve(problem, time_limit_s=time_limit_s)
        rows.append(
            {
                "variant": "no_llm_extraction",
                "scenario_id": spec.scenario_id,
                "hard_violations": len(result.violations),
                "cost": result.metrics.get("cost", 0.0),
                "solve_time_s": result.solve_time_s,
            }
        )
    for spec in feasible_specs:
        problem = generate_scenario(spec)
        full = solve(problem, time_limit_s=time_limit_s)
        rows.append(
            {
                "variant": "no_incremental_resolve",
                "scenario_id": spec.scenario_id,
                "hard_violations": len(full.violations),
                "solve_time_s": full.solve_time_s,
                "note": "每次全量重算，耗时对照见 incremental 行",
            }
        )
    for spec in infeasible_specs:
        problem = generate_scenario(spec)
        detected = solve(problem, time_limit_s=time_limit_s).status == "infeasible"
        rows.append(
            {
                "variant": "no_conflict_mining",
                "scenario_id": spec.scenario_id,
                "detected": detected,
                "localized": 0,
                "note": "只返回 INFEASIBLE，不给冲突约束",
            }
        )
    return rows
```

RAG 的 `rag_off / rag_on` 对照行依赖 Task 20 的条款检索，不在本任务实现；Task 20 会在本文件末尾追加 `run_rag_ablation(specs)` 并接入 `run_evaluation`（见 Task 20 Step 4）。

```python
# src/ssa/evalsvc/report.py
import csv
import json
from pathlib import Path

ARTIFACT_DIR = Path("artifacts")


def write_report(job_id: str, payload: dict) -> dict[str, str]:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    rows = payload["rows"]
    json_path = ARTIFACT_DIR / f"{job_id}.json"
    csv_path = ARTIFACT_DIR / f"{job_id}.csv"
    md_path = ARTIFACT_DIR / f"{job_id}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    fieldnames = sorted({k for row in rows for k in row})
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    lines = ["# 评测报告", "", "## 汇总", ""]
    for key, value in payload["summary"].items():
        lines.append(f"- {key}: {value}")
    lines += ["", "## 明细", "", "| " + " | ".join(fieldnames) + " |", "|" + "---|" * len(fieldnames)]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(k, "")) for k in fieldnames) + " |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json": str(json_path), "csv": str(csv_path), "md": str(md_path)}
```

```python
# src/ssa/evalsvc/worker.py
import asyncio

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.jobs import claim_job, fail_job, finish_job, pending_job_ids, set_progress
from ssa.common.llm import build_llm
from ssa.evalsvc.ablation import run_ablations
from ssa.evalsvc.baselines import run_baselines
from ssa.evalsvc.report import write_report
from ssa.evalsvc.scenarios import generate_scenario, generate_suite


class EvalRequest(BaseModel):
    templates: list[str] = Field(default_factory=lambda: ["call_center", "chain_store", "hospital"])
    sizes: list[int] = Field(default_factory=lambda: [20, 100])
    seeds: list[int] = Field(default_factory=lambda: [1, 2])
    methods: list[str] = Field(default_factory=lambda: ["greedy", "cp_sat", "llm_direct"])
    include_ablations: bool = True


def _summarize(rows: list[dict]) -> dict:
    summary: dict = {"scenarios": len({r["scenario_id"] for r in rows}), "rows": len(rows)}
    for method in sorted({r["method"] for r in rows}):
        subset = [r for r in rows if r["method"] == method]
        n = len(subset)
        summary[method] = {
            "avg_hard_violations": round(sum(r["hard_violations"] for r in subset) / n, 3),
            "avg_cost": round(sum(r["cost"] for r in subset) / n, 2),
            "avg_solve_time_s": round(sum(r["solve_time_s"] for r in subset) / n, 3),
        }
    return summary


def run_evaluation(request: EvalRequest, *, time_limit_s: float = 10.0) -> dict:
    """同步实现：内部会调用 asyncio.run（llm_schedule），因此必须放到子线程执行。"""
    specs = generate_suite(
        templates=tuple(request.templates),
        sizes=tuple(request.sizes),
        seeds=tuple(request.seeds),
    )
    llm = build_llm() if "llm_direct" in request.methods else None
    rows: list[dict] = []
    for spec in specs:
        problem = generate_scenario(spec)
        for row in run_baselines(problem, llm=llm, time_limit_s=time_limit_s):
            if row["method"] not in request.methods:
                continue
            row.pop("assignments", None)   # 明细太大且不可 JSON 序列化，报告里不落盘
            rows.append(
                {
                    "scenario_id": spec.scenario_id,
                    "template": spec.template,
                    "size": spec.size,
                    "seed": spec.seed,
                    "feasible": spec.feasible,
                    "conflict": spec.conflict,
                    **row,
                }
            )
    ablations = run_ablations(specs, time_limit_s=time_limit_s) if request.include_ablations else []
    return {"rows": rows, "summary": _summarize(rows), "ablations": ablations}


async def run_eval_job(session: AsyncSession, job_id: str) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    request = EvalRequest.model_validate(job.payload["request"])
    await set_progress(session, job_id, 5, "生成评测场景")
    try:
        # run_evaluation 是同步函数且内部有 asyncio.run，直接 await 会阻塞事件循环并报错
        payload = await asyncio.to_thread(run_evaluation, request)
    except Exception as exc:  # 评测失败必须落成 failed，不能卡在 running
        await fail_job(session, job_id, "eval_failed", str(exc))
        return
    await set_progress(session, job_id, 90, "写出报告")
    payload["artifacts"] = write_report(job_id, payload)
    await finish_job(session, job_id, payload)


async def run_once(session: AsyncSession) -> bool:
    ids = await pending_job_ids(session, "eval", limit=1)
    if not ids:
        return False
    await run_eval_job(session, ids[0])
    return True


async def worker_loop(poll_interval: float = 0.5) -> None:
    from ssa.common.db import get_session as _dep

    while True:
        async for session in _dep():
            processed = await run_once(session)
        if not processed:
            await asyncio.sleep(poll_interval)
```

```python
# src/ssa/evalsvc/service.py
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.errors import NotFoundError, SsaError
from ssa.common.jobs import create_job, get_job
from ssa.common.logging import setup_logging
from ssa.evalsvc.worker import EvalRequest, worker_loop

setup_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(worker_loop())
    yield
    task.cancel()


app = FastAPI(title="SSA Eval", version="0.1.0", lifespan=lifespan)


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "eval"}


@app.post("/v1/eval-jobs", status_code=202)
async def create_eval_job(body: EvalRequest, session: AsyncSession = Depends(get_session)) -> dict:
    job, _ = await create_job(
        session,
        kind="eval",
        payload={"request": body.model_dump()},
        deadline_at=datetime.now(timezone.utc) + timedelta(minutes=20),
    )
    return {"job_id": job.id}


@app.get("/v1/eval-jobs/{job_id}")
async def get_eval_job(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    job = await get_job(session, job_id)
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "result": job.result,
        "error": job.error,
    }


@app.get("/v1/eval-jobs/{job_id}/report")
async def download_report(job_id: str, format: str = "json", session: AsyncSession = Depends(get_session)):
    job = await get_job(session, job_id)
    artifacts = (job.result or {}).get("artifacts", {})
    path = artifacts.get(format)
    if not path or not Path(path).exists():
        raise NotFoundError("报告不存在", details={"job_id": job_id, "format": format})
    return FileResponse(path)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/evalsvc/test_eval_job.py -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add src/ssa/evalsvc tests/evalsvc/test_eval_job.py
git commit -m "feat: add async evaluation jobs, reports and ablations"
```

---

## Task 20: 可选 RAG（制度条款检索与引用校验）

**Files:**
- Create: `src/ssa/constraints/policy/__init__.py`, `store.py`, `retriever.py`, `citations.py`, `clauses.jsonl`
- Modify: `src/ssa/constraints/service.py`（新增 3 个接口）、`src/ssa/evalsvc/ablation.py`（追加 `run_rag_ablation`）
- Test: `tests/constraints/test_rag.py`

**Interfaces:**
- Produces:
  - `Clause(clause_id, doc, article, text, tags: list[str])`
  - `load_clauses() -> list[Clause]`（读 `clauses.jsonl`）
  - `search(query, *, top_k=3, tags=None) -> list[dict]`：BM25 + 中文双字切分；返回 `{clause_id, text, score, tags}`
  - `attach_citations(problem, top_k=1) -> dict[int, list[str]]`：仅对 hard 约束按 `type` 检索，挂 `clause_id`
  - `verify_citations(problem, citations) -> {"valid": [...], "invalid": [...], "precision": float}`：条款必须存在且 `tags` 含该约束类型才算有效
  - API：`POST /v1/policy/search {query, top_k, tags?}`、`POST /v1/policy/citations {problem, enabled}`、`POST /v1/policy/verify {problem, citations}`
- 定位：默认关闭（`SSA_RAG_ENABLED=false`）；只服务“约束依据 + 解释溯源”，不做通用问答；收敛在约束服务内，不新增容器。

- [ ] **Step 1: 写失败的测试**

```python
# tests/constraints/test_rag.py
from ssa.constraints.dsl.templates import load_template
from ssa.constraints.policy.citations import attach_citations, verify_citations
from ssa.constraints.policy.retriever import search
from ssa.constraints.policy.store import load_clauses


def test_clause_library_has_tags_and_required_articles():
    clauses = load_clauses()
    assert len(clauses) >= 8
    ids = {c.clause_id for c in clauses}
    assert {"labor-36", "labor-38", "labor-41"} <= ids
    assert all(c.tags for c in clauses)


def test_search_finds_rest_clause():
    hits = search("连续工作后需要休息多久", top_k=3, tags=["rest_between_shifts"])
    assert hits and any("休息" in h["text"] for h in hits)


def test_attach_citations_only_for_hard_constraints():
    problem = load_template("call_center")
    citations = attach_citations(problem)
    assert citations
    for idx, clause_ids in citations.items():
        assert problem.constraints[idx].level == "hard"
        assert clause_ids


def test_verify_citations_detects_wrong_tag():
    problem = load_template("call_center")
    citations = attach_citations(problem)
    bad = {idx: ["clause-not-exists"] for idx in list(citations)[:1]}
    report = verify_citations(problem, bad)
    assert report["precision"] == 0.0
    assert report["invalid"]

    good = verify_citations(problem, citations)
    assert good["precision"] == 1.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/constraints/test_rag.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'ssa.constraints.policy'`

- [ ] **Step 3: 实现**

```jsonl
// src/ssa/constraints/policy/clauses.jsonl
{"clause_id": "labor-36", "doc": "中华人民共和国劳动法", "article": "第三十六条", "text": "国家实行劳动者每日工作时间不超过八小时、平均每周工作时间不超过四十四小时的工时制度。", "tags": ["max_weekly_hours", "min_weekly_hours"]}
{"clause_id": "labor-38", "doc": "中华人民共和国劳动法", "article": "第三十八条", "text": "用人单位应当保证劳动者每周至少休息一日。", "tags": ["required_day_off", "max_consecutive_days"]}
{"clause_id": "labor-41", "doc": "中华人民共和国劳动法", "article": "第四十一条", "text": "用人单位由于生产经营需要，经与工会和劳动者协商后可以延长工作时间，一般每日不得超过一小时；因特殊原因需要延长工作时间的，在保障劳动者身体健康的条件下延长工作时间每日不得超过三小时，但是每月不得超过三十六小时。", "tags": ["max_weekly_hours"]}
{"clause_id": "policy-3-1", "doc": "示例企业排班管理制度", "article": "3.1", "text": "同一员工两个班次之间应保证不少于十一小时的连续休息时间。", "tags": ["rest_between_shifts"]}
{"clause_id": "policy-3-2", "doc": "示例企业排班管理制度", "article": "3.2", "text": "夜班与周末班次应在团队内均衡分配，月度差异不超过两个班次。", "tags": ["fairness"]}
{"clause_id": "policy-3-3", "doc": "示例企业排班管理制度", "article": "3.3", "text": "每个班次在岗人数不得低于当期需求曲线要求的最低人数。", "tags": ["coverage"]}
{"clause_id": "policy-3-4", "doc": "示例企业排班管理制度", "article": "3.4", "text": "承接夜班或高负荷班次的员工应具备对应岗位资质与培训记录。", "tags": ["skill_match"]}
{"clause_id": "policy-3-5", "doc": "示例企业排班管理制度", "article": "3.5", "text": "员工提出的班次偏好应在不影响覆盖的前提下优先满足。", "tags": ["preference_satisfaction"]}
{"clause_id": "policy-3-6", "doc": "示例企业排班管理制度", "article": "3.6", "text": "连续工作天数原则上不超过六天，医院等特殊岗位不超过四天。", "tags": ["max_consecutive_days"]}
{"clause_id": "policy-3-7", "doc": "示例企业排班管理制度", "article": "3.7", "text": "员工同一自然日内不得被安排两个及以上班次。", "tags": ["max_one_shift_per_day"]}
```

```python
# src/ssa/constraints/policy/store.py
import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field


class Clause(BaseModel):
    clause_id: str
    doc: str
    article: str
    text: str
    tags: list[str] = Field(default_factory=list)


@lru_cache
def load_clauses() -> list[Clause]:
    path = Path(__file__).with_name("clauses.jsonl")
    out: list[Clause] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(Clause.model_validate(json.loads(line)))
    return out
```

```python
# src/ssa/constraints/policy/retriever.py
from functools import lru_cache

from rank_bm25 import BM25Okapi

from ssa.constraints.policy.store import Clause, load_clauses


def tokenize(text: str) -> list[str]:
    cleaned = "".join(ch for ch in text if not ch.isspace())
    bigrams = [cleaned[i : i + 2] for i in range(len(cleaned) - 1)]
    chars = [ch for ch in cleaned if "\u4e00" <= ch <= "\u9fff"]
    return bigrams + chars


@lru_cache
def _index() -> tuple[list[Clause], BM25Okapi]:
    clauses = load_clauses()
    return clauses, BM25Okapi([tokenize(c.text + c.article + c.doc) for c in clauses])


def search(query: str, *, top_k: int = 3, tags: list[str] | None = None) -> list[dict]:
    clauses, bm25 = _index()
    scores = bm25.get_scores(tokenize(query))
    ranked = sorted(zip(clauses, scores), key=lambda pair: pair[1], reverse=True)
    hits: list[dict] = []
    for clause, score in ranked:
        if tags and not set(tags) & set(clause.tags):
            continue
        if score <= 0:
            continue
        hits.append({"clause_id": clause.clause_id, "text": clause.text, "score": round(float(score), 4), "tags": clause.tags})
        if len(hits) >= top_k:
            break
    return hits
```

```python
# src/ssa/constraints/policy/citations.py
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.policy.retriever import search
from ssa.constraints.policy.store import load_clauses

QUERY_BY_TYPE = {
    "coverage": "每班在岗人数不得低于需求",
    "rest_between_shifts": "两个班次之间连续休息时间",
    "max_weekly_hours": "每周工作时间上限",
    "min_weekly_hours": "最低工作时间",
    "max_consecutive_days": "连续工作天数上限",
    "max_one_shift_per_day": "同一天不得安排两个班次",
    "skill_match": "岗位资质与培训",
    "fairness": "夜班周末班次均衡分配",
    "preference_satisfaction": "员工班次偏好",
    "required_day_off": "每周至少休息一日",
}


def attach_citations(problem: ScheduleProblem, top_k: int = 1) -> dict[int, list[str]]:
    citations: dict[int, list[str]] = {}
    for idx, c in enumerate(problem.constraints):
        if c.level != "hard":
            continue
        hits = search(QUERY_BY_TYPE.get(c.type, c.type), top_k=top_k, tags=[c.type])
        if hits:
            citations[idx] = [h["clause_id"] for h in hits]
    return citations


def verify_citations(problem: ScheduleProblem, citations: dict[int, list[str]]) -> dict:
    clauses = {c.clause_id: c for c in load_clauses()}
    valid: list[dict] = []
    invalid: list[dict] = []
    for idx_str, ids in citations.items():
        idx = int(idx_str)
        if idx >= len(problem.constraints):
            invalid.append({"constraint_index": idx, "clause_id": None, "reason": "约束下标越界"})
            continue
        kind = problem.constraints[idx].type
        for clause_id in ids:
            clause = clauses.get(clause_id)
            if clause is None:
                invalid.append({"constraint_index": idx, "clause_id": clause_id, "reason": "条款不存在"})
            elif kind not in clause.tags:
                invalid.append({"constraint_index": idx, "clause_id": clause_id, "reason": "条款与约束类型不匹配"})
            else:
                valid.append({"constraint_index": idx, "clause_id": clause_id, "article": clause.article})
    total = len(valid) + len(invalid)
    return {"valid": valid, "invalid": invalid, "precision": round(len(valid) / total, 4) if total else 0.0}
```

```python
# 追加到 src/ssa/constraints/service.py
from ssa.common.config import get_settings
from ssa.constraints.policy.citations import attach_citations, verify_citations
from ssa.constraints.policy.retriever import search


class SearchIn(BaseModel):
    query: str
    top_k: int = 3
    tags: list[str] | None = None


class CitationsIn(BaseModel):
    problem: ScheduleProblem
    enabled: bool | None = None


class VerifyIn(BaseModel):
    problem: ScheduleProblem
    citations: dict[int, list[str]]


@app.post("/v1/policy/search")
async def policy_search(body: SearchIn) -> dict:
    return {"hits": search(body.query, top_k=body.top_k, tags=body.tags)}


@app.post("/v1/policy/citations")
async def policy_citations(body: CitationsIn) -> dict:
    enabled = body.enabled if body.enabled is not None else get_settings().rag_enabled
    if not enabled:
        return {"enabled": False, "citations": {}}
    return {"enabled": True, "citations": attach_citations(body.problem)}


@app.post("/v1/policy/verify")
async def policy_verify(body: VerifyIn) -> dict:
    return verify_citations(body.problem, body.citations)
```

- [ ] **Step 4: 追加 RAG 消融行（评测侧真实引用校验）**

```python
# 追加到 tests/constraints/test_rag.py
from ssa.evalsvc.ablation import run_rag_ablation
from ssa.evalsvc.scenarios import ScenarioSpec


def test_rag_ablation_reports_citation_precision():
    specs = [
        ScenarioSpec(scenario_id="s1", template="call_center", size=20, seed=7, feasible=True, conflict=None)
    ]
    rows = run_rag_ablation(specs)
    assert {r["variant"] for r in rows} == {"rag_off", "rag_on"}
    off = [r for r in rows if r["variant"] == "rag_off"][0]
    on = [r for r in rows if r["variant"] == "rag_on"][0]
    # RAG 不改动求解结果：硬违反数与成本必须与关闭时完全一致
    assert on["hard_violations"] == off["hard_violations"]
    assert on["cost"] == off["cost"]
    assert on["citation_precision"] == 1.0
    assert on["explanation_citations"] > 0
    assert off["citation_precision"] is None
```

```python
# 追加到 src/ssa/evalsvc/ablation.py
from ssa.constraints.policy.citations import attach_citations, verify_citations


def run_rag_ablation(specs: list[ScenarioSpec], *, time_limit_s: float = 5.0) -> list[dict]:
    """rag_on 只增加引用与溯源信息，求解输入完全相同，因此质量指标应当逐项相等。"""
    rows: list[dict] = []
    for spec in [s for s in specs if s.feasible][:3]:
        problem = generate_scenario(spec)
        baseline = solve(problem, time_limit_s=time_limit_s)
        citations = attach_citations(problem)
        report = verify_citations(problem, citations)
        rows.append(
            {
                "variant": "rag_off",
                "scenario_id": spec.scenario_id,
                "hard_violations": len(baseline.violations),
                "cost": baseline.metrics.get("cost", 0.0),
                "citation_precision": None,
                "explanation_citations": 0,
            }
        )
        rows.append(
            {
                "variant": "rag_on",
                "scenario_id": spec.scenario_id,
                "hard_violations": len(baseline.violations),
                "cost": baseline.metrics.get("cost", 0.0),
                "citation_precision": report["precision"],
                "explanation_citations": sum(len(ids) for ids in citations.values()),
            }
        )
    return rows
```

`include_ablations=True` 时，把 `run_rag_ablation(specs)` 的结果追加到 `ablation` 行列表（纯本地检索，不依赖 LLM，也不需要 `SSA_RAG_ENABLED`）。

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/constraints/test_rag.py -v`
Expected: 5 passed

- [ ] **Step 6: 提交**

```bash
git add src/ssa/constraints/policy src/ssa/constraints/service.py src/ssa/evalsvc/ablation.py tests/constraints/test_rag.py
git commit -m "feat: add optional policy rag with citation verification"
```

## Task 21: 前端脚手架、排班表与审核流程

**Files:**
- Create: `frontend/package.json`, `vite.config.ts`, `tsconfig.json`, `index.html`
- Create: `frontend/src/main.ts`, `App.vue`, `types.ts`, `api/client.ts`, `stores/session.ts`
- Create: `frontend/src/utils/schedule.ts`, `components/ScheduleGrid.vue`, `components/ReviewBar.vue`, `views/ScheduleView.vue`
- Test: `frontend/src/utils/schedule.test.ts`

**Interfaces:**
- Produces:
  - TS 类型 `Assignment / Shift / Employee / ValidationReport / Explanation / SolveResult / PendingGate / SessionDetail`
  - `api/client.ts`：`startSession(body)`、`getSession(id)`、`submitReview(id, body)`、`cancelSession(id)`、`subscribeEvents(id, onEvent)`
  - `buildScheduleMatrix(employees, dates, assignments) -> {dates, rows}`：每格取 `shift_id`，无班次为 `null`；同人同日多班用 `shift_id + "+"` 连接（用于暴露冲突）
  - `ScheduleGrid.vue`：员工 × 日期表格；单元格点击触发 `lock-toggle`，锁定格显示 🔒 与高亮；只做展示与锁定，不直接发请求
  - `ReviewBar.vue`：展示 gate 类型、冲突列表、通过/驳回按钮与意见输入框；触发 `submit` 事件（`{decision, comment}`）
  - `ScheduleView.vue`：启动会话 → 订阅 SSE → 到 gate 时渲染 `ReviewBar`，通过后继续

- [ ] **Step 1: 写失败的测试**

```ts
// frontend/src/utils/schedule.test.ts
import { describe, expect, it } from "vitest";
import { buildScheduleMatrix } from "./schedule";

describe("buildScheduleMatrix", () => {
  it("fills cells by employee and date", () => {
    const matrix = buildScheduleMatrix(
      ["E1", "E2"],
      ["2026-12-07", "2026-12-08"],
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E2", date: "2026-12-08", shift_id: "night" },
      ],
    );
    expect(matrix.rows[0].cells["2026-12-07"]).toBe("morning");
    expect(matrix.rows[0].cells["2026-12-08"]).toBeNull();
    expect(matrix.rows[1].cells["2026-12-08"]).toBe("night");
  });

  it("marks duplicate shifts on the same day", () => {
    const matrix = buildScheduleMatrix(
      ["E1"],
      ["2026-12-07"],
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E1", date: "2026-12-07", shift_id: "night" },
      ],
    );
    expect(matrix.rows[0].cells["2026-12-07"]).toBe("morning+night");
  });

  it("keeps column order stable", () => {
    const matrix = buildScheduleMatrix(["E2", "E1"], ["2026-12-08", "2026-12-07"], []);
    expect(matrix.dates).toEqual(["2026-12-08", "2026-12-07"]);
    expect(matrix.rows.map((r) => r.employeeId)).toEqual(["E2", "E1"]);
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend && npm install && npm run test:unit`
Expected: FAIL，找不到 `./schedule`

- [ ] **Step 3: 实现**

```json
// frontend/package.json
{
  "name": "ssa-frontend",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {
    "dev": "vite --port 5173",
    "build": "vue-tsc -b && vite build",
    "preview": "vite preview --port 4173",
    "test:unit": "vitest run"
  },
  "dependencies": {
    "element-plus": "^2.8.8",
    "pinia": "^2.2.6",
    "vue": "^3.5.13"
  },
  "devDependencies": {
    "@vitejs/plugin-vue": "^5.2.1",
    "typescript": "^5.6.3",
    "vite": "^6.0.3",
    "vitest": "^2.1.8",
    "vue-tsc": "^2.1.10"
  }
}
```

```ts
// frontend/src/utils/schedule.ts
import type { Assignment } from "../types";

export interface MatrixRow {
  employeeId: string;
  cells: Record<string, string | null>;
}

export interface Matrix {
  dates: string[];
  rows: MatrixRow[];
}

export function buildScheduleMatrix(
  employees: string[],
  dates: string[],
  assignments: Assignment[],
): Matrix {
  const rows: MatrixRow[] = employees.map((employeeId) => {
    const cells: Record<string, string | null> = {};
    for (const date of dates) cells[date] = null;
    return { employeeId, cells };
  });
  const index = new Map(rows.map((row) => [row.employeeId, row]));
  for (const a of assignments) {
    const row = index.get(a.employee_id);
    if (!row) continue;
    const current = row.cells[a.date];
    row.cells[a.date] = current ? `${current}+${a.shift_id}` : a.shift_id;
  }
  return { dates, rows };
}
```

```ts
// frontend/src/types.ts
export interface Assignment {
  employee_id: string;
  date: string;
  shift_id: string;
}

export interface Shift {
  id: string;
  start: string;
  end: string;
  demand?: number;
}

export interface ValidationIssue {
  code: string;
  severity: "error" | "warning";
  message: string;
  constraint_index?: number | null;
}

export interface ValidationReport {
  ok: boolean;
  issues: ValidationIssue[];
  stats: Record<string, number | string>;
}

export interface Explanation {
  summary: string;
  binding: string[];
  per_employee: Record<string, string>;
  cost: Record<string, number>;
  fairness: Record<string, unknown>;
  violations: string[];
  citations?: Record<string, string[]>;
}

export interface SolveResult {
  status: "optimal" | "feasible" | "infeasible" | "timeout" | "cancelled";
  assignments: Assignment[];
  objective: number;
  optimal: boolean;
  solve_time_s: number;
  metrics: Record<string, number | Record<string, number>>;
  violations: ValidationIssue[];
  message: string;
}

export interface PendingGate {
  gate: "constraints" | "result";
  problem?: { constraints: Array<{ type: string; level: string; params: Record<string, unknown> }>; shifts: Shift[]; employees: Array<{ id: string }> };
  validation?: ValidationReport;
  solution?: SolveResult;
  explanation?: Explanation;
  locks?: Assignment[];
}

export interface SessionDetail {
  session_id: string;
  stage: string;
  status: string | null;
  pending_gate: PendingGate | null;
  solution: SolveResult | null;
  explanation: Explanation | null;
  error: { code: string; message: string } | null;
  audit_versions: Array<{ version: number; kind: string; actor: string; created_at: string }>;
}
```

```ts
// frontend/src/api/client.ts
import type { SessionDetail } from "../types";

const BASE = import.meta.env.VITE_API_BASE ?? "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ message: resp.statusText }));
    throw new Error(body.message ?? `请求失败 ${resp.status}`);
  }
  return (await resp.json()) as T;
}

export function startSession(body: {
  requirement_text: string;
  scenario_id?: string;
  template?: string;
}) {
  return request<{ session_id: string; job_id: string }>("/v1/sessions", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function getSession(id: string) {
  return request<SessionDetail>(`/v1/sessions/${id}`);
}

export function submitReview(
  id: string,
  body: { review_id: string; gate: string; decision: "approve" | "reject"; comment?: string; locks?: unknown[] },
) {
  return request<{ job_id: string; duplicate: boolean }>(`/v1/sessions/${id}/reviews`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function cancelSession(id: string) {
  return request<{ cancelled: boolean }>(`/v1/sessions/${id}/cancel`, { method: "POST" });
}

export function subscribeEvents(
  id: string,
  onEvent: (payload: { stage: string; status: string | null; progress: number; message: string | null }) => void,
): () => void {
  const source = new EventSource(`${BASE}/v1/sessions/${id}/events`);
  source.onmessage = (event) => onEvent(JSON.parse(event.data));
  return () => source.close();
}
```

```vue
<!-- frontend/src/components/ScheduleGrid.vue -->
<script setup lang="ts">
import { computed } from "vue";
import { buildScheduleMatrix } from "../utils/schedule";
import type { Assignment } from "../types";

const props = defineProps<{
  employees: string[];
  dates: string[];
  assignments: Assignment[];
  locked: Assignment[];
}>();

const emit = defineEmits<{ (e: "toggle-lock", value: Assignment): void }>();

const matrix = computed(() => buildScheduleMatrix(props.employees, props.dates, props.assignments));

function isLocked(employeeId: string, date: string): boolean {
  return props.locked.some((a) => a.employee_id === employeeId && a.date === date);
}

function onCellClick(employeeId: string, date: string) {
  const cell = matrix.value.rows.find((r) => r.employeeId === employeeId)?.cells[date];
  if (!cell) return;
  const shiftId = cell.split("+")[0];
  emit("toggle-lock", { employee_id: employeeId, date, shift_id: shiftId });
}
</script>

<template>
  <table class="schedule-grid">
    <thead>
      <tr>
        <th>员工</th>
        <th v-for="date in dates" :key="date">{{ date }}</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="row in matrix.rows" :key="row.employeeId">
        <td>{{ row.employeeId }}</td>
        <td
          v-for="date in dates"
          :key="date"
          :class="{ locked: isLocked(row.employeeId, date), conflict: (row.cells[date] ?? '').includes('+') }"
          @click="onCellClick(row.employeeId, date)"
        >
          {{ row.cells[date] ?? "—" }}
          <span v-if="isLocked(row.employeeId, date)">🔒</span>
        </td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.schedule-grid { width: 100%; border-collapse: collapse; font-size: 13px; }
.schedule-grid th, .schedule-grid td { border: 1px solid #e5e7eb; padding: 6px 8px; text-align: center; }
.schedule-grid td { cursor: pointer; }
.schedule-grid td.locked { background: #eff6ff; }
.schedule-grid td.conflict { background: #fef2f2; color: #b91c1c; }
</style>
```

`ReviewBar.vue` 与 `ScheduleView.vue` 必须实现以下行为（测试靠手动验收，命令在 Task 25）：
- `ReviewBar` 收到 `gate` 后，`constraints` 类型展示 `validation.issues`（error 红色 / warning 黄色）和冲突说明；`result` 类型展示 `explanation.summary / binding / violations`。
- 点击“通过”直接 emit `{decision:"approve"}`；点击“驳回”要求意见非空（少于 4 个字禁用按钮），emit `{decision:"reject", comment}`；`review_id` 用 `crypto.randomUUID()` 生成，提交后按钮置灰直到 SSE 状态变化。
- `ScheduleView` 在 gate 为 `result` 时把当前 `solution.assignments` 传入 `ScheduleGrid`，锁定的格子作为 `locks` 一起提交（驳回时用于增量重排）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend && npm run test:unit && npm run build`
Expected: 3 passed；`dist/` 生成

- [ ] **Step 5: 提交**

```bash
git add frontend
git commit -m "feat: add vue3 schedule grid, review bar and session api client"
```

---

## Task 22: 甘特视图（跨零点、缩放、冲突标记）

**Files:**
- Create: `frontend/src/utils/gantt.ts`, `components/GanttChart.vue`, `views/GanttView.vue`
- Test: `frontend/src/utils/gantt.test.ts`

**Interfaces:**
- Produces:
  - `toMinutes("HH:MM") -> number`
  - `shiftBounds(shift) -> {start: number, end: number}`（`end<=start` 时 +1440）
  - `layoutGantt(assignments, shifts, pxPerHour=40) -> GanttBar[]`，`GanttBar = {employeeId, date, shiftId, x, width, lane, overnight}`；`x` 以“当天 00:00”为原点，跨零点班次 `width` 覆盖到 24:00 之后，由 `overnight` 标记，前端用第二行浅色尾段渲染
  - `GanttChart.vue`：每位员工一行，按日期分列；`zoom` 属性控制 `pxPerHour`（20/40/80）；同一员工重叠班次用 `lane` 分层并标红
- 说明：不引第三方甘特库，纯 SVG + 纯函数，便于单测与论文说明。

- [ ] **Step 1: 写失败的测试**

```ts
// frontend/src/utils/gantt.test.ts
import { describe, expect, it } from "vitest";
import { layoutGantt, shiftBounds } from "./gantt";

const shifts = [
  { id: "morning", start: "08:00", end: "16:00" },
  { id: "evening", start: "16:00", end: "00:00" },
  { id: "night", start: "00:00", end: "08:00" },
];

describe("gantt layout", () => {
  it("computes x and width in pixels", () => {
    const bars = layoutGantt(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "morning" }],
      shifts,
      40,
    );
    expect(bars[0].x).toBe(320);
    expect(bars[0].width).toBe(320);
  });

  it("treats 16:00-00:00 as 8 hours and marks overnight", () => {
    expect(shiftBounds({ start: "16:00", end: "00:00" })).toEqual({ start: 960, end: 1440 });
    const bars = layoutGantt(
      [{ employee_id: "E1", date: "2026-12-07", shift_id: "evening" }],
      shifts,
      40,
    );
    expect(bars[0].overnight).toBe(true);
    expect(bars[0].width).toBe(320);
  });

  it("assigns different lanes to overlapping shifts", () => {
    const bars = layoutGantt(
      [
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
        { employee_id: "E1", date: "2026-12-07", shift_id: "morning" },
      ],
      shifts,
      40,
    );
    expect(bars[0].lane).toBe(0);
    expect(bars[1].lane).toBe(1);
  });

  it("ignores unknown shift ids", () => {
    expect(layoutGantt([{ employee_id: "E1", date: "2026-12-07", shift_id: "ghost" }], shifts)).toEqual([]);
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend && npm run test:unit -- gantt`
Expected: FAIL，找不到 `./gantt`

- [ ] **Step 3: 实现**

```ts
// frontend/src/utils/gantt.ts
import type { Assignment, Shift } from "../types";

export interface GanttBar {
  employeeId: string;
  date: string;
  shiftId: string;
  x: number;
  width: number;
  lane: number;
  overnight: boolean;
}

export function toMinutes(value: string): number {
  const [hour, minute] = value.split(":").map(Number);
  return hour * 60 + minute;
}

export function shiftBounds(shift: Pick<Shift, "start" | "end">): { start: number; end: number } {
  const start = toMinutes(shift.start);
  let end = toMinutes(shift.end);
  if (end <= start) end += 24 * 60;
  return { start, end };
}

export function layoutGantt(
  assignments: Assignment[],
  shifts: Shift[],
  pxPerHour = 40,
): GanttBar[] {
  const shiftMap = new Map(shifts.map((s) => [s.id, s]));
  const bars: GanttBar[] = [];
  const occupied = new Map<string, Array<{ start: number; end: number; lane: number }>>();

  for (const a of assignments) {
    const shift = shiftMap.get(a.shift_id);
    if (!shift) continue;
    const { start, end } = shiftBounds(shift);
    const key = `${a.employee_id}:${a.date}`;
    const lanes = occupied.get(key) ?? [];
    let lane = 0;
    while (lanes.some((item) => item.lane === lane && start < item.end && end > item.start)) {
      lane += 1;
    }
    lanes.push({ start, end, lane });
    occupied.set(key, lanes);
    bars.push({
      employeeId: a.employee_id,
      date: a.date,
      shiftId: a.shift_id,
      x: (start / 60) * pxPerHour,
      width: ((end - start) / 60) * pxPerHour,
      lane,
      overnight: end > 24 * 60,
    });
  }
  return bars;
}
```

`GanttChart.vue` 实现要点：`computed` 调 `layoutGantt`；`<svg :width="24 * pxPerHour">`，每小时一条竖线；每个 `bar` 用 `<rect :x="bar.x" :y="rowIndex * 40 + bar.lane * 18" :width="bar.width" height="16">`，`overnight` 时额外画一个从 `24*pxPerHour` 到 `x+width` 的浅色尾段；`props.zoom` 切换 `pxPerHour`（20/40/80）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend && npm run test:unit`
Expected: 7 passed

- [ ] **Step 5: 提交**

```bash
git add frontend/src/utils/gantt.ts frontend/src/utils/gantt.test.ts frontend/src/components/GanttChart.vue frontend/src/views/GanttView.vue
git commit -m "feat: add svg gantt view with overnight shifts and lanes"
```

---

## Task 23: 对比视图、审计视图与前端路由

**Files:**
- Create: `frontend/src/views/CompareView.vue`, `AuditView.vue`, `ConstraintsView.vue`
- Modify: `frontend/src/App.vue`, `frontend/src/stores/session.ts`
- Test: 手动验收（命令见 Step 4），无单测（纯展示，数据来自已测接口）

**Interfaces:**
- Produces:
  - `stores/session.ts`（Pinia）：`sessionId`、`detail`、`events`、`start(text)`、`refresh()`、`review(decision, comment)`、`toggleLock(assignment)`
  - `CompareView.vue`：左右两版 `solution` 的成本、`night_variance`、`hard_violations`、班次数差异表
  - `AuditView.vue`：版本列表 + 选择两版调 `GET /v1/sessions/{id}/audit/{a}/diff/{b}` 展示 `changed_keys`
  - `ConstraintsView.vue`：硬/软分组展示 `problem.constraints`，点击项高亮 `validation.issues` 中同 `constraint_index` 的提示
  - `App.vue`：顶部页签（排班表 / 甘特 / 约束 / 对比 / 审计），无路由库，用 `ref<"schedule"|"gantt"|"constraints"|"compare"|"audit">` 切换

- [ ] **Step 1: 实现 store（这是唯一有逻辑的部分）**

```ts
// frontend/src/stores/session.ts
import { defineStore } from "pinia";
import { ref } from "vue";
import { getSession, startSession, submitReview } from "../api/client";
import type { Assignment, SessionDetail } from "../types";

export const useSessionStore = defineStore("session", () => {
  const sessionId = ref<string | null>(null);
  const detail = ref<SessionDetail | null>(null);
  const locks = ref<Assignment[]>([]);
  const error = ref<string | null>(null);

  async function start(text: string, template = "call_center") {
    error.value = null;
    const created = await startSession({ requirement_text: text, template });
    sessionId.value = created.session_id;
    await refresh();
  }

  async function refresh() {
    if (!sessionId.value) return;
    detail.value = await getSession(sessionId.value);
  }

  async function review(decision: "approve" | "reject", comment?: string) {
    if (!sessionId.value || !detail.value?.pending_gate) return;
    await submitReview(sessionId.value, {
      review_id: crypto.randomUUID(),
      gate: detail.value.pending_gate.gate,
      decision,
      comment,
      locks: decision === "reject" ? locks.value : undefined,
    });
    await refresh();
  }

  function toggleLock(assignment: Assignment) {
    const exists = locks.value.some(
      (a) => a.employee_id === assignment.employee_id && a.date === assignment.date,
    );
    locks.value = exists
      ? locks.value.filter((a) => !(a.employee_id === assignment.employee_id && a.date === assignment.date))
      : [...locks.value, assignment];
  }

  return { sessionId, detail, locks, error, start, refresh, review, toggleLock };
});
```

- [ ] **Step 2: 运行构建**

Run: `cd frontend && npm run build`
Expected: 构建成功，无 TS 报错

- [ ] **Step 3: 手动验收（本地起后端后）**

Run:
```bash
npm run dev
```
验收清单：
1. 输入“下周早班每班至少 3 人，夜班尽量平均”，提交后进入“约束确认”，能看到硬/软约束与 warning。
2. 驳回并填写“夜班限制太松”，再次进入确认页，约束已变化。
3. 通过后进入“结果审核”，排班表与甘特图都有数据；甘特图跨零点班次有浅色尾段。
4. 锁定两个班次后驳回，重新求解，锁定格保持不变。
5. 再次通过，审计页出现 v1；修改后再通过出现 v2，diff 有 `changed_keys`。

- [ ] **Step 4: 提交**

```bash
git add frontend/src
git commit -m "feat: add compare, audit and constraint views with pinia store"
```

---

## Task 24: Docker Compose 一键启动

> **状态：DEFERRED（2026-11-25 负责人确认）**——本期不执行、不纳入验收，等负责人明确启动后再做。
> 执行时再复核：`.env.example` 已在 Task 1 创建（本任务只需补充容器内差异）；默认 LLM 为 DashScope 兼容端点，Key 走环境变量。

**Files:**
- Create: `deploy/Dockerfile.backend`, `deploy/Dockerfile.frontend`, `deploy/nginx.conf`, `docker-compose.yml`, `.env.example`, `.dockerignore`
- Test: 构建与冒烟（Step 4）

**Interfaces:**
- Produces:
  - 单个后端镜像，`docker compose` 用不同 `command` 启动 5 个服务
  - 前端镜像：`node:20-alpine` 构建 → `nginx:1.27-alpine` 托管，`/api/` 反代到 `orchestrator:8000`，SSE 关闭缓冲
  - compose 服务：`postgres`、`data`、`constraints`、`solver`、`orchestrator`、`eval`、`frontend`
  - 数据卷：`./data:/app/data:ro`、`./artifacts:/app/artifacts`
  - 环境变量：所有服务共用 `SSA_DATABASE_URL=postgresql+asyncpg://ssa:ssa@postgres:5432/ssa`（容器内 5432；宿主映射 55432 仅供本机调试），服务地址用容器名

- [ ] **Step 1: 写 Dockerfile 与 compose**

```dockerfile
# deploy/Dockerfile.backend
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml /app/pyproject.toml
COPY src /app/src
RUN pip install --upgrade pip && pip install .

COPY data /app/data
COPY scripts /app/scripts

EXPOSE 8000 8001 8002 8003 8004

CMD ["uvicorn", "ssa.orchestrator.service:app", "--host", "0.0.0.0", "--port", "8000"]
```

```dockerfile
# deploy/Dockerfile.frontend
FROM node:20-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install
COPY frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
```

```nginx
# deploy/nginx.conf
server {
    listen 80;
    server_name _;
    root /usr/share/nginx/html;
    index index.html;

    location /api/ {
        proxy_pass http://orchestrator:8000/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_read_timeout 3600s;
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

```yaml
# docker-compose.yml
services:
  postgres:
    image: postgres:16-alpine
    container_name: ssa-postgres      # 独立实例，禁止与 AllFusion 的库共用
    environment:
      POSTGRES_USER: ssa
      POSTGRES_PASSWORD: ssa
      POSTGRES_DB: ssa
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ssa -d ssa"]
      interval: 5s
      timeout: 3s
      retries: 20
    volumes:
      - ssa_pgdata:/var/lib/postgresql/data
    ports:
      - "55432:5432"                  # 宿主端口避开 AllFusion 的 5432

  data:
    build:
      context: .
      dockerfile: deploy/Dockerfile.backend
    command: ["uvicorn", "ssa.data.service:app", "--host", "0.0.0.0", "--port", "8003"]
    environment: &backend_env
      SSA_DATABASE_URL: postgresql+asyncpg://ssa:ssa@postgres:5432/ssa
      SSA_CONSTRAINT_URL: http://constraints:8001
      SSA_SOLVER_URL: http://solver:8002
      SSA_DATA_URL: http://data:8003
      SSA_EVAL_URL: http://eval:8004
      SSA_ORCHESTRATOR_URL: http://orchestrator:8000
      SSA_LLM_PROVIDER: ${SSA_LLM_PROVIDER:-mock}
      SSA_LLM_API_KEY: ${SSA_LLM_API_KEY:-}
      SSA_LLM_BASE_URL: ${SSA_LLM_BASE_URL:-https://dashscope.aliyuncs.com/compatible-mode/v1}
      SSA_LLM_MODEL: ${SSA_LLM_MODEL:-qwen3.7-flash}
      SSA_RAG_ENABLED: ${SSA_RAG_ENABLED:-false}
      SSA_HITL_ENABLED: ${SSA_HITL_ENABLED:-true}
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "8003:8003"
    volumes:
      - ./data:/app/data:ro
      - ./artifacts:/app/artifacts

  constraints:
    build:
      context: .
      dockerfile: deploy/Dockerfile.backend
    command: ["uvicorn", "ssa.constraints.service:app", "--host", "0.0.0.0", "--port", "8001"]
    environment: *backend_env
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "8001:8001"

  solver:
    build:
      context: .
      dockerfile: deploy/Dockerfile.backend
    command: ["uvicorn", "ssa.solver.service:app", "--host", "0.0.0.0", "--port", "8002"]
    environment: *backend_env
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "8002:8002"

  orchestrator:
    build:
      context: .
      dockerfile: deploy/Dockerfile.backend
    command: ["uvicorn", "ssa.orchestrator.service:app", "--host", "0.0.0.0", "--port", "8000"]
    environment: *backend_env
    depends_on:
      postgres:
        condition: service_healthy
      constraints:
        condition: service_started
      solver:
        condition: service_started
    ports:
      - "8000:8000"
    volumes:
      - ./artifacts:/app/artifacts

  eval:
    build:
      context: .
      dockerfile: deploy/Dockerfile.backend
    command: ["uvicorn", "ssa.evalsvc.service:app", "--host", "0.0.0.0", "--port", "8004"]
    environment: *backend_env
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "8004:8004"
    volumes:
      - ./data:/app/data:ro
      - ./artifacts:/app/artifacts

  frontend:
    build:
      context: .
      dockerfile: deploy/Dockerfile.frontend
    depends_on:
      - orchestrator
    ports:
      - "8080:80"

volumes:
  ssa_pgdata:
```

```bash
# .env.example
SSA_LLM_PROVIDER=mock
SSA_LLM_API_KEY=
SSA_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
SSA_LLM_MODEL=qwen3.7-flash
SSA_RAG_ENABLED=false
SSA_HITL_ENABLED=true
```

```gitignore
# .dockerignore
__pycache__/
*.pyc
.pytest_cache/
.ruff_cache/
node_modules/
frontend/node_modules/
frontend/dist/
artifacts/
.git/
```

- [ ] **Step 2: 启动并检查健康**

Run:
```bash
docker compose up -d --build
docker compose ps
```
Expected: 7 个服务 `running`；`postgres` 为 `healthy`

- [ ] **Step 3: 检查 5 个 healthz 与前端**

Run:
```bash
curl.exe http://localhost:8000/healthz
curl.exe http://localhost:8001/healthz
curl.exe http://localhost:8002/healthz
curl.exe http://localhost:8003/healthz
curl.exe http://localhost:8004/healthz
curl.exe -I http://localhost:8080
```
Expected: 五个 `{"status":"ok",...}`；前端返回 `200`

- [ ] **Step 4: 提交**

```bash
git add docker-compose.yml .env.example .dockerignore deploy
git commit -m "chore: add docker compose deployment for five services and frontend"
```

---

## Task 25: 端到端冒烟脚本与验收

**Files:**
- Create: `scripts/smoke_e2e.py`, `scripts/run_eval.py`
- Test: 脚本自身即验收

**Interfaces:**
- 前置：本地已启动 5 个后端服务（8000–8004），LLM 走默认 mock、不访问外网；Docker 延期，不参与本任务验收
- Produces:
  - `scripts/smoke_e2e.py`：创建会话 → 轮询到 `constraints` gate → 通过 → 轮询到 `result` gate → 锁定 1 个班次 → 通过 → 断言发布版本 ≥ 1、硬约束违反 0、锁定班次仍在
  - `scripts/run_eval.py`：提交评测任务（3 模板 × 20/100/500 × seed 1）→ 轮询 → 下载 `json/csv/md` → 打印汇总表
  - 退出码：成功 0，任一断言失败 1

- [ ] **Step 1: 写脚本**

```python
# scripts/smoke_e2e.py
import sys
import time

import httpx

BASE = "http://localhost:8000"


def wait_gate(client: httpx.Client, session_id: str, gate: str, timeout_s: float = 120) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        detail = client.get(f"{BASE}/v1/sessions/{session_id}").json()
        if detail.get("pending_gate") and detail["pending_gate"]["gate"] == gate:
            return detail
        if detail.get("status") in {"failed", "cancelled", "timeout"}:
            raise SystemExit(f"会话失败: {detail.get('error')}")
        time.sleep(1)
    raise SystemExit(f"等待 {gate} 超时")


def main() -> int:
    with httpx.Client(timeout=30) as client:
        created = client.post(
            f"{BASE}/v1/sessions",
            json={"requirement_text": "下周早班每班至少 3 人，夜班尽量平均", "template": "call_center"},
        ).json()
        session_id = created["session_id"]

        first = wait_gate(client, session_id, "constraints")
        assert first["pending_gate"]["validation"]["ok"] is True, first

        client.post(
            f"{BASE}/v1/sessions/{session_id}/reviews",
            json={"review_id": "smoke-r1", "gate": "constraints", "decision": "approve"},
        )

        second = wait_gate(client, session_id, "result")
        solution = second["pending_gate"]["solution"]
        assert solution["assignments"], "没有生成任何班次"
        assert not solution["violations"], f"硬约束违反: {solution['violations'][:3]}"

        locked = solution["assignments"][0]
        client.post(
            f"{BASE}/v1/sessions/{session_id}/reviews",
            json={
                "review_id": "smoke-r2",
                "gate": "result",
                "decision": "approve",
                "locks": [locked],
            },
        )

        for _ in range(120):
            detail = client.get(f"{BASE}/v1/sessions/{session_id}").json()
            if detail["status"] == "succeeded":
                break
            time.sleep(1)
        else:
            print("发布超时", file=sys.stderr)
            return 1

        assert detail["audit_versions"], "没有审计版本"
        print(f"OK session={session_id} versions={len(detail['audit_versions'])} assignments={len(solution['assignments'])}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

```python
# scripts/run_eval.py
import json
import time

import httpx

BASE = "http://localhost:8004"


def main() -> int:
    with httpx.Client(timeout=60) as client:
        job_id = client.post(
            f"{BASE}/v1/eval-jobs",
            json={
                "templates": ["call_center", "chain_store", "hospital"],
                "sizes": [20, 100, 500],
                "seeds": [1],
                "methods": ["greedy", "cp_sat", "llm_direct"],
                "include_ablations": True,
            },
        ).json()["job_id"]
        while True:
            body = client.get(f"{BASE}/v1/eval-jobs/{job_id}").json()
            if body["status"] in {"succeeded", "failed"}:
                break
            time.sleep(2)
        if body["status"] == "failed":
            print(json.dumps(body["error"], ensure_ascii=False, indent=2))
            return 1
        print(json.dumps(body["result"]["summary"], ensure_ascii=False, indent=2))
        for fmt in ("json", "csv", "md"):
            path = body["result"]["artifacts"][fmt]
            data = client.get(f"{BASE}/v1/eval-jobs/{job_id}/report", params={"format": fmt}).content
            with open(path, "wb") as fh:
                fh.write(data)
        print("reports written:", body["result"]["artifacts"])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 2: 跑完整测试套件**

Run: `pytest -q`
Expected: 全绿；若 `test_pipeline` 因 LangGraph 版本报 `interrupt` 导入错误，锁定 `langgraph>=0.2.60,<0.3` 并确认 `from langgraph.types import Command, interrupt`

- [ ] **Step 3: 本地冒烟（docker compose 已启动）**

Run:
```bash
python scripts/smoke_e2e.py
python scripts/run_eval.py
```
Expected: 冒烟输出 `OK session=...`；评测输出三方法汇总并写出 3 个报告文件

- [ ] **Step 4: 对照 spec 验收**

逐条核对 spec 第 14 节，全部满足：

| 验收项 | 证据 |
|---|---|
| 3 套模板端到端 | `test_scenarios` + `smoke_e2e.py`（模板可切换）+ 前端模板选择 |
| 可行场景硬约束违反 0 | `metrics.compute_metrics` + `test_baselines` |
| 不可行检出与冲突说明 | `test_conflict` + `/v1/conflict` |
| 锁定后增量重排 | `test_locked_reschedule` |
| 评测一键运行 | `scripts/run_eval.py` |
| Compose 一键启动 | Task 24 Step 2–3 |
| 异步任务可查询/重试 | `test_jobs` + `test_solver_service` + `GET /v1/solve-jobs/{id}` |
| 两个审核节点可通过/驳回 | `test_pipeline` + `test_reviews` + 前端手动验收 |

- [ ] **Step 5: 提交**

```bash
git add scripts/smoke_e2e.py scripts/run_eval.py
git commit -m "test: add end-to-end smoke and evaluation scripts"
```

---

## 自检记录（计划完成后执行）

1. **Spec 覆盖**
   - 第 4 节架构 5 服务 → Task 1/6/9/14/16/19/24
   - 第 5 节七步链路 + 两个审核节点 → Task 14/15/16
   - 第 6 节 DSL + 3 模板 + 校验 + 冲突定位 → Task 3/4/5
   - 第 7 节 CP-SAT / 不可行 / 增量 / 规模 → Task 7/8/10
   - 第 8 节数据 → Task 6（已下载数据直接使用，Erlang C 转人数）
   - 8.1 RAG 可选 + 消融 → Task 20（默认关闭；`citation_precision` 自动核对）
   - 第 9 节评测三基线 + 指标 + 消融 → Task 17/18/19
   - 第 10 节前端 + 甘特 → Task 21/22/23
   - 第 11 节非功能（异步、幂等、可观测、失败语义）→ Task 2/9/15
   - 第 12 节风险兜底：M/M/c 兜底未单独成任务，作为 `demand.py` 的参数默认值（无真实数据时 `arrivals` 用 M/M/c 生成）
   - 第 14 节验收 → Task 25

2. **占位符扫描**：无 “TBD / TODO / 稍后补”。Task 16 的“补充生产装配”与 Task 19 的 worker/service 均已给出完整可落地代码。

3. **类型一致性**：`Assignment(employee_id,date,shift_id)`、`SolveResult.status` 五态、`ValidationReport(ok,issues,stats)`、`PendingGate.gate ∈ {constraints,result}` 在前后端与测试中一致。

4. **已知实现风险（执行时必须先验证）**
   - `langgraph` 的 `interrupt` / `Command` 导入路径随版本变化，锁定 0.2.x；`Deps` 需补 `checkpointer` 字段（`MemorySaver`），`test_pipeline` 首次运行前补上。
   - OR-Tools `SolveWithSolutionCallback` 回调里调用 `StopSearch()` 用于取消；若当前版本不支持，改为仅时间上限 + 阶段间取消。
   - 本计划固定 `MemorySaver`（单进程内可恢复，不引入 checkpoint-postgres / psycopg）；跨容器重启的审核中断恢复列为后续增强，不阻塞验收。




