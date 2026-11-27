# SSA Workforce Phase 1 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付 workforce 平台第一期：独立服务与数据库、复用 SSA 登录、团队/员工目录、账号开通、偏好可用性、团队排班快照、发布版本与员工确认、站内通知。

**Architecture:** 新增 FastAPI `workforce` 服务（端口 8005）与独立 PostgreSQL 容器；浏览器通过 nginx `/workforce-api/` 访问，workforce 把 `ssa_session` Cookie 转发给 orchestrator `/v1/auth/me` 解析身份。orchestrator 在团队排班时拉取 workforce 员工快照，排班通过审核后把结果发布为 workforce 版本。

**Tech Stack:** FastAPI、SQLAlchemy async、PostgreSQL/SQLite(测试)、httpx、Vue 3、Pinia、vue-router 4、Vitest。

**Spec:** `docs/superpowers/specs/2026-11-27-ssa-workforce-platform-design.md`

## Global Constraints

- 用户可见文案简体中文；代码、日志、commit message 英文。
- TDD：每步先写失败测试，再实现，再实际运行。
- 一个任务一个 commit，前缀 `feat:` / `test:` / `chore:` / `docs:`。
- 禁止连接或复用 AllFusion 数据库；workforce 只连自己的 `workforce-db`。
- workforce 不保存密码；账号创建走 orchestrator 内部接口，临时密码只返回一次。
- 内部接口必须校验 `X-SSA-Service-Token`；令牌未配置时返回 503 `service_token_not_configured`。
- 所有权限先过滤团队/本人，越权返回 404。
- 发布快照不可变，新版本将旧版本置为 `superseded`。
- 测试全离线；不访问外网、不调用真实模型。

## Review Focus

- 员工没有账号（`employees.user_id` 为空）时发布不得崩溃，也不得给该员工发通知。
- `team_id` 对应团队没有员工时，orchestrator 必须 422，不能静默回退到模板员工。
- 同一 `session_id + result_hash` 重复发布必须返回同一 publication，不能产生两个版本。
- 员工拒绝确认必须填 ≥4 字原因；空原因返回 422。
- workforce 不可达时，团队排班/发布返回 503 `workforce_unavailable`，不能回退或伪造结果。

---

## 文件结构

**新增**
- `workforce/__init__.py`、`workforce/config.py`、`workforce/db.py`、`workforce/models.py`、`workforce/main.py`
- `workforce/auth.py`、`workforce/clients.py`、`workforce/teams_api.py`、`workforce/employees_api.py`
- `workforce/availability_api.py`、`workforce/internal_api.py`、`workforce/publications_api.py`
- `workforce/notifications_api.py`、`workforce/me_api.py`
- `workforce/tests/conftest.py`、`workforce/tests/test_health.py`、`workforce/tests/test_teams_api.py`
- `workforce/tests/test_employees_api.py`、`workforce/tests/test_availability_api.py`
- `workforce/tests/test_snapshot_api.py`、`workforce/tests/test_publications_api.py`
- `workforce/tests/test_me_api.py`
- `orchestrator/internal_api.py`、`orchestrator/workforce_client.py`
- `orchestrator/tests/test_internal_users.py`、`orchestrator/tests/test_team_snapshot.py`
- `orchestrator/tests/test_publish_api.py`
- `frontend/src/api/workforce.ts`
- `frontend/src/stores/workforce.ts`、`frontend/src/views/WorkforcePage.vue`
- `frontend/src/views/EmployeePortalPage.vue`、`frontend/src/components/NotificationBell.vue`
- `frontend/src/views/workforce/TeamsPanel.vue`、`EmployeesPanel.vue`、`AvailabilityPanel.vue`、`employeeForm.ts`

**修改**
- `common/models.py`（`User.must_change_password`、`ScheduleSession.team_id`）
- `common/db.py`（列补齐迁移）
- `common/config.py`（`workforce_url`、`service_token`）
- `orchestrator/auth.py`（`is_admin`、强制改密、清标记、`require_admin`）
- `orchestrator/settings_api.py`（LLM 设置仅管理员）
- `orchestrator/service.py`（团队快照、发布接口、include 新路由）
- `Dockerfile`、`docker-compose.yml`、`frontend/nginx.conf`、`frontend/vite.config.ts`
- `.env.example`、`.env.docker.example`、`README.md`
- `frontend/src/api/client.ts`、`frontend/src/types.ts`、`frontend/src/router.ts`
- `frontend/src/layouts/MainLayout.vue`
- `frontend/src/views/ScheduleView.vue`

---

### Task 1: workforce 服务骨架与独立数据库

**Files:**
- Create: `workforce/__init__.py`、`workforce/config.py`、`workforce/db.py`、`workforce/models.py`、`workforce/main.py`
- Create: `workforce/tests/conftest.py`、`workforce/tests/test_health.py`
- Modify: `pyproject.toml`、`Dockerfile`、`docker-compose.yml`、`frontend/nginx.conf`、`frontend/vite.config.ts`
- Modify: `.env.example`、`.env.docker.example`

**Interfaces:**
- Produces: `workforce.main.app`；`workforce.db.Base`、`get_session`、`init_db`；`workforce.models` 全部表；`get_workforce_settings()`。

- [ ] **Step 1: 写失败测试** `workforce/tests/conftest.py`

```python
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from workforce.db import Base, init_db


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

`workforce/tests/test_health.py`：

```python
import httpx
from httpx import ASGITransport

from workforce.main import app


async def test_healthz():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "workforce"}
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_health.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'workforce'`。

- [ ] **Step 3: 实现配置与数据库**

`workforce/config.py`：

```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkforceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    workforce_database_url: str = "sqlite+aiosqlite:///./workforce.db"
    orchestrator_url: str = "http://localhost:8000"
    service_token: str = ""


@lru_cache
def get_workforce_settings() -> WorkforceSettings:
    return WorkforceSettings()
```

`workforce/db.py`：

```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from workforce.config import get_workforce_settings


class Base(DeclarativeBase):
    pass


async def init_db(engine: AsyncEngine) -> None:
    from workforce import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def make_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or get_workforce_settings().workforce_database_url, pool_pre_ping=True)


_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


async def get_session() -> AsyncIterator[AsyncSession]:
    global _engine, _maker
    if _engine is None:
        _engine = make_engine()
        _maker = async_sessionmaker(_engine, expire_on_commit=False)
        await init_db(_engine)
    assert _maker is not None
    async with _maker() as session:
        yield session
```

`workforce/models.py`：

```python
from datetime import UTC, date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from workforce.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TeamManager(Base):
    __tablename__ = "team_managers"

    team_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), primary_key=True)


class Employee(Base):
    __tablename__ = "employees"
    __table_args__ = (UniqueConstraint("team_id", "employee_no", name="ux_employee_team_no"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(40), unique=True, index=True, nullable=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    employee_no: Mapped[str] = mapped_column(String(40), index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    skills: Mapped[list] = mapped_column(JSON, default=list)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    hourly_cost: Mapped[float] = mapped_column(Float, default=0.0)
    max_weekly_hours: Mapped[float] = mapped_column(Float, default=40.0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Availability(Base):
    __tablename__ = "availability"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(40), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default="unavailable")
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Publication(Base):
    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("team_id", "period_start", "version", name="ux_publication_version"),
        UniqueConstraint("result_hash", name="ux_publication_result_hash"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[int] = mapped_column(Integer)
    period_start: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="published")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result_hash: Mapped[str] = mapped_column(String(64), index=True)
    published_by: Mapped[str] = mapped_column(String(40), default="")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("publication_id", "employee_id", "date", "shift_id", name="ux_assignment"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    publication_id: Mapped[str] = mapped_column(String(40), index=True)
    employee_id: Mapped[str] = mapped_column(String(40), index=True)
    date: Mapped[date] = mapped_column(Date)
    shift_id: Mapped[str] = mapped_column(String(40))
    start_time: Mapped[str] = mapped_column(String(5))
    end_time: Mapped[str] = mapped_column(String(5))
    locked: Mapped[bool] = mapped_column(Boolean, default=False)


class Confirmation(Base):
    __tablename__ = "publication_confirmations"

    publication_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reason: Mapped[str] = mapped_column(String(300), default="")
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(500), default="")
    link: Mapped[str] = mapped_column(String(200), default="")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    actor_user_id: Mapped[str] = mapped_column(String(40), index=True)
    action: Mapped[str] = mapped_column(String(40))
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

`workforce/main.py`：

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from common.errors import SsaError
from workforce.db import init_db, make_engine


@asynccontextmanager
async def lifespan(_app: FastAPI):
    engine = make_engine()
    await init_db(engine)
    yield
    await engine.dispose()


app = FastAPI(title="SSA Workforce", version="0.1.0", lifespan=lifespan)


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request: Request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "workforce"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_health.py -v`
Expected: 1 passed。

- [ ] **Step 5: 接入打包与部署**

`pyproject.toml` 的 `include` 增加 `"workforce*"`。

`Dockerfile`：

```dockerfile
COPY workforce ./workforce
EXPOSE 8000 8001 8002 8003 8004 8005
```

`docker-compose.yml` 增加：

```yaml
x-backend-env: &backend-env
  # 保留原有内容，追加：
  SSA_WORKFORCE_URL: http://workforce:8005
  SSA_SERVICE_TOKEN: ${SSA_SERVICE_TOKEN:-ssa-internal-dev}

services:
  workforce-db:
    image: postgres:16-alpine
    container_name: ssa-workforce-db
    restart: unless-stopped
    environment:
      POSTGRES_USER: workforce
      POSTGRES_PASSWORD: ${WORKFORCE_POSTGRES_PASSWORD:-workforce}
      POSTGRES_DB: workforce
    ports:
      - "55433:5432"
    volumes:
      - ssa_workforce_pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U workforce -d workforce"]
      interval: 5s
      timeout: 3s
      retries: 20

  workforce:
    <<: *backend-base
    container_name: ssa-workforce
    command: ["python", "-m", "uvicorn", "workforce.main:app", "--host", "0.0.0.0", "--port", "8005"]
    environment:
      <<: *backend-env
      SSA_WORKFORCE_DATABASE_URL: postgresql+asyncpg://workforce:${WORKFORCE_POSTGRES_PASSWORD:-workforce}@workforce-db:5432/workforce
      SSA_ORCHESTRATOR_URL: http://orchestrator:8000
    ports:
      - "8005:8005"
    depends_on:
      workforce-db:
        condition: service_healthy
      orchestrator:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8005/healthz', timeout=2).status == 200 else 1)"]
      interval: 10s
      timeout: 5s
      retries: 12
      start_period: 20s
```

`frontend` 的 `depends_on` 追加 workforce 健康依赖：

```yaml
  frontend:
    # 保留原有配置，depends_on 改为：
    depends_on:
      orchestrator:
        condition: service_healthy
      workforce:
        condition: service_healthy
```

`volumes` 增加 `ssa_workforce_pgdata: { name: ssa_workforce_pgdata }`。

`frontend/nginx.conf` 增加：

```nginx
location /workforce-api/ {
    proxy_pass http://workforce:8005/workforce/api/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_read_timeout 60s;
}
```

`frontend/vite.config.ts` 增加：

```ts
"/workforce-api": {
  target: "http://localhost:8005",
  changeOrigin: true,
  rewrite: (path) => path.replace(/^\/workforce-api/, "/workforce/api"),
},
```

`.env.example` 和 `.env.docker.example` 增加：

```
SSA_SERVICE_TOKEN=ssa-internal-dev
WORKFORCE_POSTGRES_PASSWORD=workforce
```

- [ ] **Step 6: 校验 compose 并提交**

Run: `docker compose config --quiet`
Expected: 无输出、退出码 0。

```bash
git add pyproject.toml Dockerfile docker-compose.yml frontend/nginx.conf frontend/vite.config.ts workforce .env.example .env.docker.example
git commit -m "feat: scaffold workforce service with isolated database"
```

---

### Task 2: orchestrator 强制改密与内部账号创建

**Files:**
- Modify: `common/models.py`、`common/db.py`、`common/config.py`、`orchestrator/auth.py`、`orchestrator/settings_api.py`、`orchestrator/service.py`
- Create: `orchestrator/internal_api.py`
- Test: `orchestrator/tests/test_auth_api.py`（追加）、`orchestrator/tests/test_internal_users.py`

**Interfaces:**
- Produces: `User.must_change_password: bool`；`GET /v1/auth/me` 返回 `is_admin`、`must_change_password`；`POST /v1/internal/users` 返回 `{user_id, username, temporary_password}`；`require_service_token`、`require_admin`。

- [ ] **Step 1: 追加失败测试** `orchestrator/tests/test_internal_users.py`

```python
import httpx
import pytest
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from orchestrator.service import app


@pytest.fixture
async def client(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_internal_user_requires_service_token(client):
    resp = await client.post("/v1/internal/users", json={"username": "emp001"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "service_token_invalid"


async def test_create_employee_user_returns_temp_password_once(client):
    resp = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["username"] == "emp001"
    assert len(body["temporary_password"]) >= 12

    again = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert again.status_code == 409
```

在 `test_auth_api.py` 追加：

```python
async def test_me_reports_admin_and_password_flag(client, session):
    user = await _create_user(session)
    user.must_change_password = True
    await session.commit()
    assert (await _login(client)).status_code == 204
    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["is_admin"] is True
    assert me.json()["must_change_password"] is True
    blocked = await client.get("/v1/templates")
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "password_change_required"


async def test_change_password_clears_flag(client, session):
    user = await _create_user(session)
    user.must_change_password = True
    await session.commit()
    assert (await _login(client)).status_code == 204
    resp = await client.post(
        "/v1/auth/password",
        json={"old_password": PASSWORD, "new_password": "new-secret-pass"},
    )
    assert resp.status_code == 204
    me = await client.get("/v1/auth/me")
    assert me.json()["must_change_password"] is False


async def test_employee_cannot_change_llm_settings(client, session):
    await _create_user(session, username="emp001")
    assert (await _login(client, username="emp001")).status_code == 204
    resp = await client.get("/v1/settings/llm")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "admin_required"
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_internal_users.py orchestrator/tests/test_auth_api.py -v`
Expected: FAIL，404 或缺少字段。

- [ ] **Step 3: 实现模型、迁移与配置**

`common/models.py` 的 `User` 增加：

```python
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
```

`common/config.py` 增加：

```python
    workforce_url: str = "http://localhost:8005"
    service_token: str = ""
```

`common/db.py` 的 `init_db` 改为：

```python
async def init_db(engine: AsyncEngine) -> None:
    from common import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_columns)


def _ensure_columns(sync_conn) -> None:
    from sqlalchemy import inspect, text

    inspector = inspect(sync_conn)
    user_columns = {col["name"] for col in inspector.get_columns("users")}
    if "must_change_password" not in user_columns:
        sync_conn.execute(
            text("ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE")
        )
    session_columns = {col["name"] for col in inspector.get_columns("schedule_sessions")}
    if "team_id" not in session_columns:
        sync_conn.execute(text("ALTER TABLE schedule_sessions ADD COLUMN team_id VARCHAR(40)"))
```

`common/models.py` 的 `ScheduleSession` 增加：

```python
    team_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
```

- [ ] **Step 4: 实现 auth 变更**

`orchestrator/auth.py` 的 `_user_payload` 改为：

```python
def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "is_admin": user.username == get_settings().admin_username,
        "must_change_password": bool(user.must_change_password),
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }
```

`current_user` 末尾：

```python
    user = await session.get(User, record.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    allowed = {"/v1/auth/me", "/v1/auth/password", "/v1/auth/logout"}
    if user.must_change_password and request.url.path not in allowed:
        raise HTTPException(status_code=403, detail="password_change_required")
    return user
```

`change_password` 在 `commit` 前：

```python
    user.must_change_password = False
```

`ensure_admin` 创建时显式 `must_change_password=False`。

新增管理员依赖：

```python
async def require_admin(user: Annotated[User, Depends(current_user)]) -> User:
    if user.username != get_settings().admin_username:
        raise HTTPException(status_code=403, detail="admin_required")
    return user
```

`orchestrator/settings_api.py` 导入 `require_admin`，新增 `AdminDep = Annotated[User, Depends(require_admin)]`，删除 `UserDep`，并把三个端点的签名改为：

```python
async def get_llm_settings(session: SessionDep, _admin: AdminDep) -> dict:
async def save_llm_settings(body: LlmSettingsIn, session: SessionDep, _admin: AdminDep) -> dict:
async def test_llm_settings(session: SessionDep, _admin: AdminDep) -> dict:
```

- [ ] **Step 5: 实现内部账号接口**

`orchestrator/internal_api.py`：

```python
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.ids import new_id
from common.models import User
from common.security import hash_password

router = APIRouter(prefix="/v1/internal", tags=["internal"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class CreateUserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")


async def require_service_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_settings().service_token
    if not expected:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    if token != expected:
        raise HTTPException(status_code=401, detail="service_token_invalid")


@router.post("/users", status_code=201, dependencies=[Depends(require_service_token)])
async def create_user(body: CreateUserIn, session: SessionDep) -> dict:
    exists = await session.scalar(select(User).where(User.username == body.username))
    if exists is not None:
        raise HTTPException(status_code=409, detail="username_exists")
    temporary_password = secrets.token_urlsafe(12)
    user = User(
        id=new_id("usr_"),
        username=body.username,
        password_hash=hash_password(temporary_password),
        must_change_password=True,
    )
    session.add(user)
    await session.commit()
    return {
        "user_id": user.id,
        "username": user.username,
        "temporary_password": temporary_password,
    }
```

`orchestrator/service.py`：

```python
from orchestrator import assistant_api, auth, internal_api, periods, reviews, settings_api, template_api
...
app.include_router(internal_api.router)
```

- [ ] **Step 6: 运行测试确认通过**

Run: `python -m pytest orchestrator/tests/test_internal_users.py orchestrator/tests/test_auth_api.py -v`
Expected: 全部 passed。

- [ ] **Step 7: Commit**

```bash
git add common/models.py common/db.py common/config.py orchestrator/auth.py orchestrator/settings_api.py orchestrator/internal_api.py orchestrator/service.py orchestrator/tests/test_internal_users.py orchestrator/tests/test_auth_api.py
git commit -m "feat: add forced password change and internal user provisioning"
```

---

### Task 3: workforce 身份桥与团队权限

**Files:**
- Create: `workforce/auth.py`
- Test: `workforce/tests/test_auth.py`

**Interfaces:**
- Consumes: orchestrator `/v1/auth/me`；`TeamManager`。
- Produces: `Identity(user_id, username, is_admin)`；`get_identity`、`require_admin`、`require_team_manager(session, identity, team_id)`、`employee_for_user(session, user_id)`。

- [ ] **Step 1: 写失败测试**

```python
import httpx
import pytest
import respx
from starlette.requests import Request

from workforce.auth import Identity, get_identity, require_team_manager
from workforce.models import Team, TeamManager


def _request(cookie: str) -> Request:
    return Request({"type": "http", "headers": [(b"cookie", f"ssa_session={cookie}".encode())]})


async def test_get_identity_forwards_cookie(monkeypatch):
    from workforce import auth

    monkeypatch.setattr(auth.get_workforce_settings(), "orchestrator_url", "http://orch")
    with respx.mock:
        route = respx.get("http://orch/v1/auth/me").mock(
            return_value=httpx.Response(
                200, json={"id": "usr_1", "username": "u1", "is_admin": False}
            )
        )
        identity = await get_identity(_request("tok"))
    assert identity == Identity(user_id="usr_1", username="u1", is_admin=False)
    assert route.calls[0].request.headers["cookie"] == "ssa_session=tok"


async def test_get_identity_maps_401_to_401(monkeypatch):
    from fastapi import HTTPException
    from workforce import auth

    monkeypatch.setattr(auth.get_workforce_settings(), "orchestrator_url", "http://orch")
    with respx.mock:
        respx.get("http://orch/v1/auth/me").mock(return_value=httpx.Response(401))
        with pytest.raises(HTTPException) as err:
            await get_identity(_request("bad"))
    assert err.value.status_code == 401


async def test_require_team_manager_rejects_outsider(session):
    session.add(Team(id="team_1", name="A店"))
    session.add(TeamManager(team_id="team_1", user_id="usr_1"))
    await session.commit()
    identity = Identity(user_id="usr_2", username="u2", is_admin=False)
    with pytest.raises(Exception) as err:
        await require_team_manager(session, identity, "team_1")
    assert getattr(err.value, "status_code", None) == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_auth.py -v`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现**

```python
from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.config import get_workforce_settings
from workforce.models import Employee, TeamManager


@dataclass(frozen=True)
class Identity:
    user_id: str
    username: str
    is_admin: bool


async def get_identity(request: Request) -> Identity:
    token = request.cookies.get("ssa_session")
    if not token:
        raise HTTPException(status_code=401, detail="not authenticated")
    settings = get_workforce_settings()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{settings.orchestrator_url}/v1/auth/me",
                cookies={"ssa_session": token},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="auth_unavailable") from exc
    if resp.status_code == 401:
        raise HTTPException(status_code=401, detail="not authenticated")
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="auth_upstream_error")
    data = resp.json()
    return Identity(
        user_id=str(data["id"]),
        username=str(data["username"]),
        is_admin=bool(data.get("is_admin")),
    )


async def require_admin(identity: Annotated[Identity, Depends(get_identity)]) -> Identity:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="not_found")
    return identity


async def require_team_manager(
    session: AsyncSession, identity: Identity, team_id: str
) -> None:
    if identity.is_admin:
        return
    row = await session.get(TeamManager, {"team_id": team_id, "user_id": identity.user_id})
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")


async def employee_for_user(session: AsyncSession, user_id: str) -> Employee | None:
    return await session.scalar(select(Employee).where(Employee.user_id == user_id))
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_auth.py -v`
Expected: 3 passed。

- [ ] **Step 5: Commit**

```bash
git add workforce/auth.py workforce/tests/test_auth.py
git commit -m "feat: bridge workforce auth to orchestrator sessions"
```

---

### Task 4: 团队与主管 API

**Files:**
- Create: `workforce/teams_api.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_teams_api.py`

**Interfaces:**
- Consumes: `get_identity`、`require_admin`。
- Produces: `/workforce/api/teams` 的 GET/POST/PATCH、`PUT /teams/{id}/managers`。

- [ ] **Step 1: 写失败测试**

```python
import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_admin_creates_team_and_assigns_manager(client, session):
    created = await client.post("/workforce/api/teams", json={"name": "A店"})
    assert created.status_code == 201
    team_id = created.json()["id"]

    assigned = await client.put(
        f"/workforce/api/teams/{team_id}/managers", json={"user_ids": ["usr_m1"]}
    )
    assert assigned.status_code == 200
    assert assigned.json()["managers"] == ["usr_m1"]
    assert await session.scalar(select(TeamManager)) is not None
    assert (await session.get(Team, team_id)).name == "A店"


async def test_duplicate_name_conflicts(client):
    await client.post("/workforce/api/teams", json={"name": "A店"})
    resp = await client.post("/workforce/api/teams", json={"name": "A店"})
    assert resp.status_code == 409


async def test_manager_sees_only_own_teams(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="usr_m1"))
    await session.commit()
    app.dependency_overrides[get_identity] = lambda: Identity("usr_m1", "m1", False)
    resp = await client.get("/workforce/api/teams")
    assert resp.status_code == 200
    assert [item["id"] for item in resp.json()["items"]] == ["t1"]
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_teams_api.py -v`
Expected: FAIL，404。

- [ ] **Step 3: 实现**

```python
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_admin
from workforce.db import get_session
from workforce.models import Employee, Team, TeamManager

router = APIRouter(prefix="/workforce/api/teams", tags=["workforce-teams"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[Identity, Depends(require_admin)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)


class TeamPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    timezone: str | None = Field(default=None, max_length=64)
    active: bool | None = None


class ManagersIn(BaseModel):
    user_ids: list[str] = Field(default_factory=list, max_length=50)


def _team_payload(team: Team, managers: list[str], employee_count: int) -> dict:
    return {
        "id": team.id,
        "name": team.name,
        "description": team.description,
        "timezone": team.timezone,
        "active": team.active,
        "managers": managers,
        "employee_count": employee_count,
    }


async def _manager_ids(session: AsyncSession, team_id: str) -> list[str]:
    rows = await session.scalars(select(TeamManager.user_id).where(TeamManager.team_id == team_id))
    return list(rows)


@router.get("")
async def list_teams(session: SessionDep, identity: IdentityDep) -> dict:
    if identity.is_admin:
        teams = (await session.scalars(select(Team).order_by(Team.name))).all()
    else:
        team_ids = select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
        teams = (
            await session.scalars(select(Team).where(Team.id.in_(team_ids)).order_by(Team.name))
        ).all()
    items = []
    for team in teams:
        count = await session.scalar(
            select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
        )
        items.append(_team_payload(team, await _manager_ids(session, team.id), int(count or 0)))
    return {"items": items}


@router.post("", status_code=201)
async def create_team(body: TeamIn, session: SessionDep, _admin: AdminDep) -> dict:
    exists = await session.scalar(select(Team).where(Team.name == body.name))
    if exists is not None:
        raise HTTPException(status_code=409, detail="team_name_exists")
    team = Team(id=new_id("team_"), name=body.name, description=body.description, timezone=body.timezone)
    session.add(team)
    await session.commit()
    return _team_payload(team, [], 0)


@router.patch("/{team_id}")
async def update_team(
    team_id: str, body: TeamPatch, session: SessionDep, identity: IdentityDep
) -> dict:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    if not identity.is_admin:
        row = await session.get(TeamManager, {"team_id": team_id, "user_id": identity.user_id})
        if row is None:
            raise HTTPException(status_code=404, detail="not_found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"] != team.name:
        exists = await session.scalar(select(Team).where(Team.name == data["name"]))
        if exists is not None:
            raise HTTPException(status_code=409, detail="team_name_exists")
    for key, value in data.items():
        setattr(team, key, value)
    await session.commit()
    count = await session.scalar(
        select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
    )
    return _team_payload(team, await _manager_ids(session, team.id), int(count or 0))


@router.put("/{team_id}/managers")
async def set_managers(
    team_id: str, body: ManagersIn, session: SessionDep, _admin: AdminDep
) -> dict:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    await session.execute(delete(TeamManager).where(TeamManager.team_id == team_id))
    for user_id in sorted(set(body.user_ids)):
        session.add(TeamManager(team_id=team_id, user_id=user_id))
    await session.commit()
    count = await session.scalar(
        select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
    )
    return _team_payload(team, sorted(set(body.user_ids)), int(count or 0))
```

`workforce/main.py` 增加 `from workforce import teams_api` 和 `app.include_router(teams_api.router)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_teams_api.py -v`
Expected: 3 passed。

- [ ] **Step 5: Commit**

```bash
git add workforce/teams_api.py workforce/main.py workforce/tests/test_teams_api.py
git commit -m "feat: add workforce teams and manager assignment api"
```

---

### Task 5: 员工目录与账号开通

**Files:**
- Create: `workforce/clients.py`、`workforce/employees_api.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_employees_api.py`

**Interfaces:**
- Consumes: `POST /v1/internal/users`。
- Produces: `/workforce/api/employees` 的 GET/POST/PATCH、`POST /employees/{id}/invite`。

- [ ] **Step 1: 写失败测试**

```python
import httpx
import pytest
from httpx import ASGITransport

from workforce import employees_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Employee

ADMIN = Identity("usr_admin", "admin", True)


@pytest.fixture
async def client(session, monkeypatch):
    async def dep():
        yield session

    async def fake_create_user(username: str) -> dict:
        return {"user_id": "usr_emp1", "username": username, "temporary_password": "TempPass123456"}

    monkeypatch.setattr(employees_api, "create_user", fake_create_user)
    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: ADMIN
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_create_employee_and_invite(client, session):
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    created = await client.post(
        "/workforce/api/employees",
        json={
            "team_id": team_id,
            "employee_no": "E001",
            "display_name": "张三",
            "skills": ["cashier"],
            "attributes": {"门店": "A"},
            "hourly_cost": 22,
            "max_weekly_hours": 40,
        },
    )
    assert created.status_code == 201
    employee_id = created.json()["id"]
    assert created.json()["user_id"] is None

    invited = await client.post(f"/workforce/api/employees/{employee_id}/invite")
    assert invited.status_code == 200
    assert invited.json()["username"] == "E001"
    assert invited.json()["temporary_password"] == "TempPass123456"
    row = await session.get(Employee, employee_id)
    assert row.user_id == "usr_emp1"


async def test_duplicate_employee_no_conflicts(client):
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    body = {"team_id": team_id, "employee_no": "E001", "display_name": "张三"}
    assert (await client.post("/workforce/api/employees", json=body)).status_code == 201
    assert (await client.post("/workforce/api/employees", json=body)).status_code == 409
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_employees_api.py -v`
Expected: FAIL，404。

- [ ] **Step 3: 实现客户端**

`workforce/clients.py`：

```python
import httpx
from fastapi import HTTPException

from workforce.config import get_workforce_settings


async def create_user(username: str) -> dict:
    settings = get_workforce_settings()
    if not settings.service_token:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{settings.orchestrator_url}/v1/internal/users",
                json={"username": username},
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="orchestrator_unavailable") from exc
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail="username_exists")
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="orchestrator_upstream_error")
    return resp.json()
```

- [ ] **Step 4: 实现员工 API**

```python
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.clients import create_user
from workforce.db import get_session
from workforce.models import Employee, Team

router = APIRouter(prefix="/workforce/api/employees", tags=["workforce-employees"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class EmployeeIn(BaseModel):
    team_id: str
    employee_no: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    skills: list[str] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)
    hourly_cost: float = Field(default=0.0, ge=0)
    max_weekly_hours: float = Field(default=40.0, ge=0, le=1344)


class EmployeePatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    skills: list[str] | None = None
    attributes: dict[str, str] | None = None
    hourly_cost: float | None = Field(default=None, ge=0)
    max_weekly_hours: float | None = Field(default=None, ge=0, le=1344)
    active: bool | None = None


def _payload(row: Employee) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "team_id": row.team_id,
        "employee_no": row.employee_no,
        "display_name": row.display_name,
        "skills": row.skills,
        "attributes": row.attributes,
        "hourly_cost": row.hourly_cost,
        "max_weekly_hours": row.max_weekly_hours,
        "active": row.active,
    }


@router.get("")
async def list_employees(
    team_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, team_id)
    rows = (
        await session.scalars(
            select(Employee).where(Employee.team_id == team_id).order_by(Employee.employee_no)
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.post("", status_code=201)
async def create_employee(
    body: EmployeeIn, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, body.team_id)
    if await session.get(Team, body.team_id) is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = Employee(
        id=new_id("emp_"),
        team_id=body.team_id,
        employee_no=body.employee_no,
        display_name=body.display_name,
        skills=body.skills,
        attributes=body.attributes,
        hourly_cost=body.hourly_cost,
        max_weekly_hours=body.max_weekly_hours,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="employee_no_exists") from exc
    return _payload(row)


@router.patch("/{employee_id}")
async def update_employee(
    employee_id: str, body: EmployeePatch, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, row.team_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    await session.commit()
    return _payload(row)


@router.post("/{employee_id}/invite")
async def invite_employee(
    employee_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, row.team_id)
    if row.user_id:
        raise HTTPException(status_code=409, detail="account_exists")
    account = await create_user(row.employee_no)
    row.user_id = account["user_id"]
    await session.commit()
    return {
        "user_id": account["user_id"],
        "username": account["username"],
        "temporary_password": account["temporary_password"],
    }

```

`workforce/main.py` include 该 router。

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_employees_api.py -v`
Expected: 2 passed。

- [ ] **Step 6: Commit**

```bash
git add workforce/clients.py workforce/employees_api.py workforce/main.py workforce/tests/test_employees_api.py
git commit -m "feat: add workforce employee directory and account invite"
```

---

### Task 6: 偏好与可用性 API

**Files:**
- Create: `workforce/availability_api.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_availability_api.py`

**Interfaces:**
- Produces: `/workforce/api/availability` 的 GET/POST、`POST /availability/{id}/cancel`。

- [ ] **Step 1: 写失败测试**

```python
import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _employee(client) -> str:
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    emp = await client.post(
        "/workforce/api/employees",
        json={"team_id": team_id, "employee_no": "E001", "display_name": "张三"},
    )
    return emp.json()["id"]


async def test_create_and_list_availability(client):
    employee_id = await _employee(client)
    created = await client.post(
        "/workforce/api/availability",
        json={
            "employee_id": employee_id,
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "start_time": "09:00",
            "end_time": "13:00",
            "kind": "unavailable",
            "note": "上课",
        },
    )
    assert created.status_code == 201
    listed = await client.get(
        "/workforce/api/availability",
        params={"employee_id": employee_id, "start": "2026-12-01", "end": "2026-12-31"},
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1


async def test_time_must_be_half_hour_grid(client):
    employee_id = await _employee(client)
    resp = await client.post(
        "/workforce/api/availability",
        json={
            "employee_id": employee_id,
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "start_time": "09:10",
            "end_time": "13:00",
            "kind": "unavailable",
        },
    )
    assert resp.status_code == 422
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_availability_api.py -v`
Expected: FAIL，404。

- [ ] **Step 3: 实现**

```python
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import Availability, Employee

router = APIRouter(prefix="/workforce/api/availability", tags=["workforce-availability"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _valid_time(value: str | None) -> str | None:
    if value is None:
        return None
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError("时间必须为 HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59 or minute % 30 != 0:
        raise ValueError("时间必须对齐 30 分钟网格")
    return f"{hour:02d}:{minute:02d}"


class AvailabilityIn(BaseModel):
    employee_id: str
    start_date: date
    end_date: date
    start_time: str | None = None
    end_time: str | None = None
    kind: str = Field(default="unavailable", pattern="^(unavailable|preferred)$")
    note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _check(self):
        if self.end_date < self.start_date:
            raise ValueError("结束日期不能早于开始日期")
        self.start_time = _valid_time(self.start_time)
        self.end_time = _valid_time(self.end_time)
        if (self.start_time is None) != (self.end_time is None):
            raise ValueError("开始与结束时间必须同时提供")
        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValueError("开始时间必须早于结束时间")
        return self


def _payload(row: Availability) -> dict:
    return {
        "id": row.id,
        "employee_id": row.employee_id,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "start_time": row.start_time,
        "end_time": row.end_time,
        "kind": row.kind,
        "note": row.note,
        "status": row.status,
    }


async def _authorize(session: AsyncSession, identity: Identity, employee_id: str) -> Employee:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    if identity.is_admin:
        return row
    if row.user_id == identity.user_id:
        return row
    await require_team_manager(session, identity, row.team_id)
    return row


@router.get("")
async def list_availability(
    employee_id: str,
    start: date,
    end: date,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    await _authorize(session, identity, employee_id)
    rows = (
        await session.scalars(
            select(Availability)
            .where(
                Availability.employee_id == employee_id,
                Availability.start_date <= end,
                Availability.end_date >= start,
                Availability.status == "active",
            )
            .order_by(Availability.start_date)
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.post("", status_code=201)
async def create_availability(
    body: AvailabilityIn, session: SessionDep, identity: IdentityDep
) -> dict:
    await _authorize(session, identity, body.employee_id)
    if body.start_time is None:
        overlap = await session.scalar(
            select(Availability).where(
                Availability.employee_id == body.employee_id,
                Availability.start_date <= body.end_date,
                Availability.end_date >= body.start_date,
                Availability.start_time.is_(None),
                Availability.status == "active",
            )
        )
        if overlap is not None:
            raise HTTPException(status_code=409, detail="availability_overlap")
    row = Availability(
        id=new_id("av_"),
        employee_id=body.employee_id,
        start_date=body.start_date,
        end_date=body.end_date,
        start_time=body.start_time,
        end_time=body.end_time,
        kind=body.kind,
        note=body.note,
        created_by=identity.user_id,
    )
    session.add(row)
    await session.commit()
    return _payload(row)


@router.post("/{availability_id}/cancel")
async def cancel_availability(
    availability_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Availability, availability_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await _authorize(session, identity, row.employee_id)
    row.status = "cancelled"
    await session.commit()
    return _payload(row)
```

`workforce/main.py` include `availability_api.router`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_availability_api.py -v`
Expected: 2 passed。

- [ ] **Step 5: Commit**

```bash
git add workforce/availability_api.py workforce/main.py workforce/tests/test_availability_api.py
git commit -m "feat: add employee availability and preference api"
```

---

### Task 7: 员工快照与团队排班接入

**Files:**
- Create: `workforce/internal_api.py`、`orchestrator/workforce_client.py`
- Modify: `workforce/main.py`、`orchestrator/service.py`
- Test: `workforce/tests/test_snapshot_api.py`、`orchestrator/tests/test_team_snapshot.py`

**Interfaces:**
- Produces: `GET /internal/snapshot?team_id&start&days`；`orchestrator.workforce_client.fetch_snapshot(team_id, start, days)`；`StartIn.team_id`。

- [ ] **Step 1: 写失败测试** `workforce/tests/test_snapshot_api.py`

```python
import httpx
import pytest
from httpx import ASGITransport

from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Availability, Employee

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_snapshot_requires_token(client):
    resp = await client.get("/internal/snapshot", params={"team_id": "t1", "start": "2026-12-07", "days": 7})
    assert resp.status_code == 401


async def test_snapshot_maps_unavailable_and_preferred(client, session):
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三",
                         skills=["cashier"], attributes={"门店": "A"}, hourly_cost=22, max_weekly_hours=40))
    session.add(Employee(id="emp_2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Availability(id="av1", employee_id="emp_1", start_date="2026-12-08", end_date="2026-12-08",
                             kind="unavailable", status="active"))
    session.add(Availability(id="av2", employee_id="emp_2", start_date="2026-12-09", end_date="2026-12-09",
                             kind="preferred", status="active"))
    await session.commit()

    resp = await client.get(
        "/internal/snapshot",
        params={"team_id": "t1", "start": "2026-12-07", "days": 7},
        headers=TOKEN,
    )
    assert resp.status_code == 200
    employees = resp.json()["employees"]
    assert employees[0]["id"] == "emp_1"
    assert employees[0]["unavailable"] == ["2026-12-08"]
    assert employees[1]["preferences"]["wanted_dates"] == ["2026-12-09"]
```

`orchestrator/tests/test_team_snapshot.py`：

```python
import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from orchestrator.service import app


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_team_snapshot_replaces_employees(client, session, monkeypatch):
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        respx.get("http://wf/internal/snapshot").mock(
            return_value=httpx.Response(
                200,
                json={
                    "employees": [
                        {
                            "id": "emp_1",
                            "skills": ["cashier"],
                            "attributes": {},
                            "hourly_cost": 20,
                            "max_weekly_hours": 40,
                            "unavailable": ["2026-12-08"],
                            "preferences": {"wanted_dates": []},
                        }
                    ]
                },
            )
        )
        resp = await client.post(
            "/v1/sessions",
            json={"requirement_text": "按团队排班", "team_id": "t1", "template": "call_center"},
        )
    assert resp.status_code == 202


async def test_workforce_down_returns_503(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        respx.get("http://wf/internal/snapshot").mock(side_effect=httpx.ConnectError("down"))
        resp = await client.post(
            "/v1/sessions",
            json={"requirement_text": "按团队排班", "team_id": "t1", "template": "call_center"},
        )
    assert resp.status_code == 503
    assert resp.json()["code"] == "workforce_unavailable"
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_snapshot_api.py orchestrator/tests/test_team_snapshot.py -v`
Expected: FAIL，404 / 422。

- [ ] **Step 3: 实现 workforce 快照**

`workforce/internal_api.py`：

```python
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.config import get_workforce_settings
from workforce.db import get_session
from workforce.models import Availability, Employee

router = APIRouter(prefix="/internal", tags=["workforce-internal"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def require_service_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_workforce_settings().service_token
    if not expected:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    if token != expected:
        raise HTTPException(status_code=401, detail="service_token_invalid")


@router.get("/snapshot", dependencies=[Depends(require_service_token)])
async def snapshot(
    team_id: str,
    start: date,
    days: int = Query(default=7, ge=1, le=56),
    session: AsyncSession = Depends(get_session),
) -> dict:
    end = start + timedelta(days=days - 1)
    employees = (
        await session.scalars(
            select(Employee).where(Employee.team_id == team_id, Employee.active.is_(True))
            .order_by(Employee.employee_no)
        )
    ).all()
    items = []
    for employee in employees:
        rows = (
            await session.scalars(
                select(Availability).where(
                    Availability.employee_id == employee.id,
                    Availability.status == "active",
                    Availability.start_date <= end,
                    Availability.end_date >= start,
                )
            )
        ).all()
        unavailable: list[str] = []
        wanted_dates: list[str] = []
        for row in rows:
            current = row.start_date
            while current <= row.end_date:
                if row.kind == "unavailable" and row.start_time is None:
                    unavailable.append(current.isoformat())
                elif row.kind == "preferred" and row.start_time is None:
                    wanted_dates.append(current.isoformat())
                current += timedelta(days=1)
        items.append(
            {
                "id": employee.id,
                "skills": employee.skills,
                "attributes": employee.attributes,
                "hourly_cost": employee.hourly_cost,
                "max_weekly_hours": employee.max_weekly_hours,
                "unavailable": sorted(set(unavailable)),
                "preferences": {"wanted_dates": sorted(set(wanted_dates))},
            }
        )
    return {"team_id": team_id, "employees": items}
```

`workforce/main.py` include `internal_api.router`。

- [ ] **Step 4: 实现 orchestrator 客户端与集成**

`orchestrator/workforce_client.py`：

```python
from datetime import date

import httpx

from common.config import get_settings
from common.errors import UpstreamError, ValidationError


class WorkforceUnavailable(UpstreamError):
    code, http_status = "workforce_unavailable", 503


async def fetch_snapshot(team_id: str, start: date, days: int) -> dict:
    settings = get_settings()
    if not settings.workforce_url:
        raise WorkforceUnavailable(
            "workforce 服务未配置", details={"code": "workforce_not_configured"}
        )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{settings.workforce_url}/internal/snapshot",
                params={"team_id": team_id, "start": start.isoformat(), "days": days},
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code >= 400:
        raise WorkforceUnavailable(
            "workforce 快照返回异常", details={"status": resp.status_code}
        )
    data = resp.json()
    if not data.get("employees"):
        raise ValidationError("团队没有可排班员工", details={"team_id": team_id})
    return data
```

`orchestrator/service.py` 的 `StartIn` 增加：

```python
    team_id: str | None = Field(default=None, max_length=40)
```

在 `start_session` 校验：

```python
    if body.team_id and not (body.template_id or body.problem):
        raise ValidationError("team_id 需要同时提供 template_id 或 problem")
```

在拿到 `base` 之后、计算 history 之前：

```python
    if body.team_id:
        from constraints.dsl.models import Employee
        from orchestrator.workforce_client import fetch_snapshot

        start, _end = periods.period_bounds(base)
        snapshot = await fetch_snapshot(body.team_id, start, base.horizon.days)
        employees = [Employee.model_validate(item) for item in snapshot["employees"]]
        base = base.model_copy(update={"employees": employees})
```

`ScheduleSession` 创建增加 `team_id=body.team_id`。

`session_detail` 返回 `"team_id": record.team_id`。

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_snapshot_api.py orchestrator/tests/test_team_snapshot.py -v`
Expected: passed。

- [ ] **Step 6: Commit**

```bash
git add workforce/internal_api.py workforce/main.py orchestrator/workforce_client.py orchestrator/service.py common/models.py workforce/tests/test_snapshot_api.py orchestrator/tests/test_team_snapshot.py
git commit -m "feat: feed workforce roster snapshots into team scheduling"
```

---

### Task 8: 发布版本、员工确认与站内通知

**Files:**
- Create: `workforce/publications_api.py`、`workforce/notifications_api.py`、`workforce/me_api.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_publications_api.py`、`workforce/tests/test_me_api.py`

**Interfaces:**
- Produces: `POST /internal/publications`；`GET /workforce/api/publications`；`GET /workforce/api/me/profile`；`GET /workforce/api/me/schedule`；`POST /workforce/api/publications/{id}/confirmations`；`GET /workforce/api/notifications`、`POST /workforce/api/notifications/{id}/read`。

- [ ] **Step 1: 写失败测试** `workforce/tests/test_publications_api.py`

```python
import hashlib
import json

import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Assignment, Confirmation, Employee, Notification, Publication

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(
        Employee(id="emp_2", user_id=None, team_id="t1", employee_no="E2", display_name="李四")
    )
    await session.commit()


def _body(session_id: str) -> dict:
    solution = {
        "assignments": [
            {"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"},
            {"employee_id": "emp_2", "date": "2026-12-07", "shift_id": "morning"},
        ]
    }
    raw = json.dumps(solution, sort_keys=True).encode()
    return {
        "team_id": "t1",
        "session_id": session_id,
        "period_start": "2026-12-07",
        "days": 7,
        "problem": {"shifts": [{"id": "morning", "start": "08:00", "end": "16:00"}]},
        "solution": solution,
        "result_hash": hashlib.sha256(raw).hexdigest(),
        "published_by": "usr_admin",
    }


async def test_publish_is_idempotent_and_notifies_accounts(client, session):
    await _seed(session)
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert first.status_code == 201
    second = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert second.status_code == 200
    assert second.json()["publication_id"] == first.json()["publication_id"]
    assert len((await session.scalars(Publication)).all()) == 1
    assert len((await session.scalars(Assignment)).all()) == 2
    notifications = (await session.scalars(Notification)).all()
    assert len(notifications) == 1
    assert notifications[0].user_id == "u1"


async def test_new_version_supersedes_old_and_inherits_confirmed(client, session):
    await _seed(session)
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    first_id = first.json()["publication_id"]
    row = await session.get(
        Confirmation, {"publication_id": first_id, "employee_id": "emp_1"}
    )
    row.status = "confirmed"
    await session.commit()

    body = _body("ses_2")
    body["result_hash"] = "other-hash-123456"
    second = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert second.status_code == 201
    assert second.json()["version"] == 2
    old = await session.get(Publication, first_id)
    assert old.status == "superseded"

    second_id = second.json()["publication_id"]
    inherited = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_1"}
    )
    pending = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_2"}
    )
    assert inherited.status == "confirmed"
    assert pending.status == "pending"
```

`workforce/tests/test_me_api.py`：

```python
import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import (
    Assignment,
    Confirmation,
    Employee,
    Notification,
    Publication,
    Team,
    TeamManager,
)

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _published(session):
    session.add(Team(id="t1", name="A店"))
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Publication(id="pub_1", team_id="t1", session_id="ses_1", version=1,
                            period_start="2026-12-07", days=7, payload={}, result_hash="h"))
    session.add(Assignment(id="as_1", publication_id="pub_1", employee_id="emp_1",
                           date="2026-12-07", shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Confirmation(publication_id="pub_1", employee_id="emp_1"))
    await session.commit()


async def test_employee_sees_own_schedule_and_confirms(client, session):
    await _published(session)
    schedule = await client.get("/workforce/api/me/schedule")
    assert schedule.status_code == 200
    assert len(schedule.json()["assignments"]) == 1
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations", json={"action": "confirm"}
    )
    assert resp.status_code == 200
    assert (await session.get(Confirmation, {"publication_id": "pub_1", "employee_id": "emp_1"})).status == "confirmed"


async def test_decline_requires_reason(client, session):
    await _published(session)
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations",
        json={"action": "decline", "reason": ""},
    )
    assert resp.status_code == 422


async def test_decline_notifies_team_managers(client, session):
    await _published(session)
    session.add(TeamManager(team_id="t1", user_id="mgr_1"))
    await session.commit()
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations",
        json={"action": "decline", "reason": "家里有事"},
    )
    assert resp.status_code == 200
    rows = (await session.scalars(Notification)).all()
    assert len(rows) == 1
    assert rows[0].user_id == "mgr_1"
    assert rows[0].type == "decline"
    assert "家里有事" in rows[0].body


async def test_employee_profile_returns_team(client, session):
    await _published(session)
    resp = await client.get("/workforce/api/me/profile")
    assert resp.status_code == 200
    assert resp.json() == {
        "role": "employee",
        "teams": [{"id": "t1", "name": "A店"}],
        "employee_id": "emp_1",
    }


async def test_manager_profile_lists_managed_teams(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()
    resp = await client.get("/workforce/api/me/profile")
    assert resp.status_code == 200
    assert resp.json()["role"] == "manager"
    assert [item["id"] for item in resp.json()["teams"]] == ["t1"]
    assert resp.json()["employee_id"] is None
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest workforce/tests/test_publications_api.py workforce/tests/test_me_api.py -v`
Expected: FAIL，404。

- [ ] **Step 3: 实现发布与通知**

`workforce/publications_api.py`：

```python
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.internal_api import require_service_token
from workforce.models import (
    Assignment,
    Confirmation,
    Employee,
    Notification,
    Publication,
    TeamManager,
    utcnow,
)

router = APIRouter(tags=["workforce-publications"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class PublishIn(BaseModel):
    team_id: str
    session_id: str
    period_start: date
    days: int = Field(ge=1, le=56)
    problem: dict
    solution: dict
    result_hash: str = Field(min_length=8, max_length=64)
    published_by: str = Field(default="")


class ConfirmationIn(BaseModel):
    action: str = Field(pattern="^(confirm|decline)$")
    reason: str = Field(default="", max_length=300)


def _payload(row: Publication) -> dict:
    return {
        "id": row.id,
        "team_id": row.team_id,
        "session_id": row.session_id,
        "version": row.version,
        "period_start": row.period_start.isoformat(),
        "days": row.days,
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


@router.post(
    "/internal/publications",
    status_code=201,
    dependencies=[Depends(require_service_token)],
)
async def publish(body: PublishIn, session: SessionDep, response: Response) -> dict:
    existing = await session.scalar(
        select(Publication).where(Publication.result_hash == body.result_hash)
    )
    if existing is not None:
        response.status_code = 200
        return {"publication_id": existing.id, "version": existing.version}
    shifts = {
        str(shift["id"]): (str(shift["start"]), str(shift["end"]))
        for shift in body.problem.get("shifts", [])
    }
    version = int(
        await session.scalar(
            select(func.max(Publication.version)).where(
                Publication.team_id == body.team_id,
                Publication.period_start == body.period_start,
            )
        )
        or 0
    ) + 1
    previous = await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == body.team_id,
            Publication.period_start == body.period_start,
            Publication.status == "published",
        )
        .order_by(Publication.version.desc())
        .limit(1)
    )
    previous_assignments: dict[str, list[tuple[str, str]]] = {}
    previous_confirmations: dict[str, str] = {}
    if previous is not None:
        prev_assignment_rows = (
            await session.scalars(
                select(Assignment).where(Assignment.publication_id == previous.id)
            )
        ).all()
        prev_confirmation_rows = (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == previous.id)
            )
        ).all()
        previous_confirmations = {
            row.employee_id: row.status for row in prev_confirmation_rows
        }
        for row in prev_assignment_rows:
            previous_assignments.setdefault(row.employee_id, []).append(
                (row.date.isoformat(), row.shift_id)
            )
        previous.status = "superseded"
    publication = Publication(
        id=new_id("pub_"),
        team_id=body.team_id,
        session_id=body.session_id,
        version=version,
        period_start=body.period_start,
        days=body.days,
        payload={"problem": body.problem, "solution": body.solution},
        result_hash=body.result_hash,
        published_by=body.published_by,
    )
    session.add(publication)
    await session.flush()
    employee_ids: set[str] = set()
    new_assignments: dict[str, list[tuple[str, str]]] = {}
    for item in body.solution.get("assignments", []):
        shift_id = str(item["shift_id"])
        employee_id = str(item["employee_id"])
        start, end = shifts[shift_id]
        session.add(
            Assignment(
                id=new_id("as_"),
                publication_id=publication.id,
                employee_id=employee_id,
                date=date.fromisoformat(str(item["date"])),
                shift_id=shift_id,
                start_time=start,
                end_time=end,
            )
        )
        new_assignments.setdefault(employee_id, []).append((str(item["date"]), shift_id))
        employee_ids.add(employee_id)
    employees = (
        await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
    ).all()
    for employee in employees:
        # 未受影响（班次集合不变）且上一版本已确认的员工继承确认；其余重置为 pending。
        inherited = (
            previous is not None
            and previous_confirmations.get(employee.id) == "confirmed"
            and sorted(new_assignments.get(employee.id, []))
            == sorted(previous_assignments.get(employee.id, []))
        )
        session.add(
            Confirmation(
                publication_id=publication.id,
                employee_id=employee.id,
                status="confirmed" if inherited else "pending",
                responded_at=utcnow() if inherited else None,
            )
        )
        if employee.user_id and not inherited:
            session.add(
                Notification(
                    id=new_id("ntf_"),
                    user_id=employee.user_id,
                    type="publication",
                    title="班表已发布",
                    body=f"{body.period_start.isoformat()} 起 {body.days} 天班表已发布，请确认。",
                    link="/me",
                )
            )
    await session.commit()
    return {"publication_id": publication.id, "version": publication.version}


@router.get("/workforce/api/publications")
async def list_publications(
    team_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, team_id)
    rows = (
        await session.scalars(
            select(Publication).where(Publication.team_id == team_id)
            .order_by(Publication.period_start.desc(), Publication.version.desc())
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.get("/workforce/api/publications/{publication_id}")
async def publication_detail(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)
    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication_id)
            .order_by(Assignment.date, Assignment.start_time)
        )
    ).all()
    return {
        **_payload(publication),
        "assignments": [
            {
                "id": row.id,
                "employee_id": row.employee_id,
                "date": row.date.isoformat(),
                "shift_id": row.shift_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
            }
            for row in assignments
        ],
    }


@router.post("/workforce/api/publications/{publication_id}/confirmations")
async def confirm(
    publication_id: str,
    body: ConfirmationIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = await session.get(
        Confirmation, {"publication_id": publication_id, "employee_id": employee.id}
    )
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    if body.action == "decline" and len(body.reason.strip()) < 4:
        raise HTTPException(status_code=422, detail="decline_reason_required")
    row.status = "confirmed" if body.action == "confirm" else "declined"
    row.reason = body.reason.strip()
    row.responded_at = utcnow()
    if row.status == "declined":
        publication = await session.get(Publication, publication_id)
        if publication is not None:
            manager_ids = (
                await session.scalars(
                    select(TeamManager.user_id).where(
                        TeamManager.team_id == publication.team_id
                    )
                )
            ).all()
            for manager_id in manager_ids:
                session.add(
                    Notification(
                        id=new_id("ntf_"),
                        user_id=manager_id,
                        type="decline",
                        title="员工拒绝了班表",
                        body=f"{employee.display_name} 拒绝了 {publication.period_start.isoformat()} 起的班表：{row.reason}",
                        link="/workforce",
                    )
                )
    await session.commit()
    return {"publication_id": publication_id, "status": row.status, "reason": row.reason}
```

`workforce/me_api.py`：

```python
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.auth import Identity, get_identity
from workforce.db import get_session
from workforce.models import Assignment, Confirmation, Employee, Publication, Team, TeamManager

router = APIRouter(prefix="/workforce/api/me", tags=["workforce-me"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


@router.get("/profile")
async def my_profile(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if identity.is_admin:
        role = "admin"
        teams = (await session.scalars(select(Team).order_by(Team.name))).all()
    else:
        managed_ids = (
            await session.scalars(
                select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
            )
        ).all()
        if managed_ids:
            role = "manager"
            teams = (
                await session.scalars(
                    select(Team).where(Team.id.in_(managed_ids)).order_by(Team.name)
                )
            ).all()
        else:
            role = "employee"
            teams = (
                [await session.get(Team, employee.team_id)] if employee is not None else []
            )
            teams = [team for team in teams if team is not None]
    return {
        "role": role,
        "teams": [{"id": team.id, "name": team.name} for team in teams],
        "employee_id": employee.id if employee is not None else None,
    }


@router.get("/schedule")
async def my_schedule(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    publication = await session.scalar(
        select(Publication)
        .where(Publication.team_id == employee.team_id, Publication.status == "published")
        .order_by(Publication.published_at.desc())
        .limit(1)
    )
    if publication is None:
        return {"publication": None, "assignments": [], "confirmation": None}
    assignments = (
        await session.scalars(
            select(Assignment).where(
                Assignment.publication_id == publication.id,
                Assignment.employee_id == employee.id,
            ).order_by(Assignment.date, Assignment.start_time)
        )
    ).all()
    confirmation = await session.get(
        Confirmation, {"publication_id": publication.id, "employee_id": employee.id}
    )
    return {
        "publication": {
            "id": publication.id,
            "version": publication.version,
            "period_start": publication.period_start.isoformat(),
            "days": publication.days,
        },
        "assignments": [
            {
                "id": row.id,
                "date": row.date.isoformat(),
                "shift_id": row.shift_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
            }
            for row in assignments
        ],
        "confirmation": None
        if confirmation is None
        else {"status": confirmation.status, "reason": confirmation.reason},
    }
```

`workforce/notifications_api.py`：

```python
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.auth import Identity, get_identity
from workforce.db import get_session
from workforce.models import Notification

router = APIRouter(prefix="/workforce/api/notifications", tags=["workforce-notifications"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


@router.get("")
async def list_notifications(session: SessionDep, identity: IdentityDep) -> dict:
    rows = (
        await session.scalars(
            select(Notification).where(Notification.user_id == identity.user_id)
            .order_by(Notification.created_at.desc())
            .limit(50)
        )
    ).all()
    return {
        "items": [
            {
                "id": row.id,
                "type": row.type,
                "title": row.title,
                "body": row.body,
                "link": row.link,
                "read": row.read_at is not None,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ],
        "unread": sum(1 for row in rows if row.read_at is None),
    }


@router.post("/{notification_id}/read")
async def mark_read(
    notification_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Notification, notification_id)
    if row is None or row.user_id != identity.user_id:
        raise HTTPException(status_code=404, detail="not_found")
    row.read_at = datetime.now(UTC)
    await session.commit()
    return {"id": row.id, "read": True}
```

在 `workforce/main.py` include `publications_api.router`、`me_api.router`、`notifications_api.router`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_publications_api.py workforce/tests/test_me_api.py -v`
Expected: passed。

- [ ] **Step 5: Commit**

```bash
git add workforce/publications_api.py workforce/me_api.py workforce/notifications_api.py workforce/main.py workforce/tests/test_publications_api.py workforce/tests/test_me_api.py
git commit -m "feat: publish workforce schedule versions and employee confirmations"
```

---

### Task 9: orchestrator 发布接口

**Files:**
- Modify: `orchestrator/workforce_client.py`、`orchestrator/service.py`
- Test: `orchestrator/tests/test_publish_api.py`

**Interfaces:**
- Produces: `POST /v1/sessions/{id}/publish`；`publish_publication(payload) -> dict`。

- [ ] **Step 1: 写失败测试**

```python
import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.models import ArtifactVersion, Job, ScheduleSession
from orchestrator.service import app

PROBLEM = {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": [{"id": "morning"}]}
SOLUTION = {"assignments": [{"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"}]}


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _published_session(session) -> None:
    session.add(
        ScheduleSession(
            id="ses_1",
            requirement_text="x",
            stage="published",
            team_id="t1",
            base_problem=PROBLEM,
            latest_job_id="job_1",
        )
    )
    session.add(
        Job(
            id="job_1",
            kind="orchestrate",
            status="succeeded",
            session_id="ses_1",
            result={"version": 1},
        )
    )
    session.add(
        ArtifactVersion(
            id="ver_1",
            session_id="ses_1",
            version=1,
            kind="schedule",
            payload={"problem": PROBLEM, "solution": SOLUTION, "explanation": {}},
        )
    )
    await session.commit()


async def test_publish_requires_team_session(client, session):
    session.add(ScheduleSession(id="ses_1", requirement_text="x", stage="published"))
    await session.commit()
    resp = await client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_publish_forwards_to_workforce(client, session, monkeypatch):
    await _published_session(session)
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        route = respx.post("http://wf/internal/publications").mock(
            return_value=httpx.Response(201, json={"publication_id": "pub_1", "version": 1})
        )
        resp = await client.post("/v1/sessions/ses_1/publish")
    assert resp.status_code == 200
    assert resp.json()["publication_id"] == "pub_1"
    assert route.called
    posted = route.calls[0].request.content.decode()
    assert "2026-12-07" in posted
    assert "emp_1" in posted
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_publish_api.py -v`
Expected: FAIL，404。

- [ ] **Step 3: 实现客户端与接口**

`orchestrator/workforce_client.py` 追加：

```python
import hashlib
import json


def result_hash(session_id: str, solution: dict) -> str:
    raw = json.dumps({"session_id": session_id, "solution": solution}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


async def publish_publication(payload: dict) -> dict:
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{settings.workforce_url}/internal/publications",
                json=payload,
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code >= 400:
        raise UpstreamError(
            "workforce 发布失败",
            details={"code": "workforce_publish_failed", "status": resp.status_code},
        )
    return resp.json()
```

`orchestrator/service.py`：

```python
from orchestrator.workforce_client import publish_publication, result_hash


@app.post("/v1/sessions/{session_id}/publish")
async def publish_session(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if record.team_id is None:
        raise ValidationError("该会话不是团队排班，不能发布")
    if record.stage != "published":
        raise ConflictError("排班尚未完成或未通过审核")
    job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
    version = (job.result or {}).get("version") if job else None
    if not isinstance(version, int):
        raise ConflictError("缺少可发布的排班版本")
    payload = await AuditRepo(session).get_version(session_id, version)
    problem = payload.get("problem") or record.base_problem
    solution = payload.get("solution") or {}
    horizon = problem.get("horizon") or record.base_problem["horizon"]
    body = {
        "team_id": record.team_id,
        "session_id": session_id,
        "period_start": horizon["start"],
        "days": int(horizon["days"]),
        "problem": problem,
        "solution": solution,
        "result_hash": result_hash(session_id, solution),
        "published_by": "ssa",
    }
    return await publish_publication(body)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest orchestrator/tests/test_publish_api.py -v`
Expected: 2 passed。

- [ ] **Step 5: Commit**

```bash
git add orchestrator/workforce_client.py orchestrator/service.py orchestrator/tests/test_publish_api.py
git commit -m "feat: publish team schedules to workforce"
```

---

### Task 10: 前端 workforce 客户端、角色与路由

**Files:**
- Create: `frontend/src/api/workforce.ts`、`frontend/src/stores/workforce.ts`
- Modify: `frontend/src/types.ts`、`frontend/src/router.ts`、`frontend/src/layouts/MainLayout.vue`
- Test: `frontend/src/stores/workforce.test.ts`

**Interfaces:**
- Produces: `request`、`fetchProfile`、`useWorkforceStore`（`profile`、`role`、`teams`、`load()`）、路由 `/workforce` 与 `/me`。

- [ ] **Step 1: 写失败测试**

```ts
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useWorkforceStore } from "./workforce";

describe("workforce store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("marks admins as managers", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      role: "admin",
      teams: [{ id: "t1", name: "A店" }],
    }), { status: 200, headers: { "Content-Type": "application/json" } })));
    const store = useWorkforceStore();
    await store.load();
    expect(store.role).toBe("admin");
    expect(store.teams[0].name).toBe("A店");
  });

  it("marks employees when no manager teams", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      role: "employee",
      teams: [],
    }), { status: 200, headers: { "Content-Type": "application/json" } })));
    const store = useWorkforceStore();
    await store.load();
    expect(store.role).toBe("employee");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd frontend; npm run test:unit -- workforce`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现 API 与 store**

`frontend/src/api/workforce.ts`：

```ts
const BASE = import.meta.env.VITE_WORKFORCE_API_BASE ?? "/workforce-api";

export class WorkforceApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = "WorkforceApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => null);
    const message =
      typeof body?.detail === "string" ? body.detail : `请求失败 ${resp.status}`;
    throw new WorkforceApiError(resp.status, message);
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export interface WorkforceProfile {
  role: "admin" | "manager" | "employee";
  teams: { id: string; name: string }[];
  employee_id: string | null;
}

export function fetchProfile() {
  return request<WorkforceProfile>("/me/profile");
}

export interface Team {
  id: string;
  name: string;
  description: string;
  timezone: string;
  active: boolean;
  managers: string[];
  employee_count: number;
}

export function listTeams() {
  return request<{ items: Team[] }>("/teams");
}

export function createTeam(body: { name: string; description?: string }) {
  return request<Team>("/teams", { method: "POST", body: JSON.stringify(body) });
}

export function setManagers(teamId: string, userIds: string[]) {
  return request<Team>(`/teams/${teamId}/managers`, {
    method: "PUT",
    body: JSON.stringify({ user_ids: userIds }),
  });
}

export interface Employee {
  id: string;
  user_id: string | null;
  team_id: string;
  employee_no: string;
  display_name: string;
  skills: string[];
  attributes: Record<string, string>;
  hourly_cost: number;
  max_weekly_hours: number;
  active: boolean;
}

export function listEmployees(teamId: string) {
  return request<{ items: Employee[] }>(`/employees?team_id=${encodeURIComponent(teamId)}`);
}

export function createEmployee(body: {
  team_id: string;
  employee_no: string;
  display_name: string;
  skills: string[];
  attributes: Record<string, string>;
  hourly_cost: number;
  max_weekly_hours: number;
}) {
  return request<Employee>("/employees", { method: "POST", body: JSON.stringify(body) });
}

export function inviteEmployee(id: string) {
  return request<{ user_id: string; username: string; temporary_password: string }>(
    `/employees/${id}/invite`,
    { method: "POST" },
  );
}

export interface Availability {
  id: string;
  employee_id: string;
  start_date: string;
  end_date: string;
  start_time: string | null;
  end_time: string | null;
  kind: "unavailable" | "preferred";
  note: string;
  status: string;
}

export function listAvailability(employeeId: string, start: string, end: string) {
  return request<{ items: Availability[] }>(
    `/availability?employee_id=${encodeURIComponent(employeeId)}&start=${start}&end=${end}`,
  );
}

export function createAvailability(body: {
  employee_id: string;
  start_date: string;
  end_date: string;
  start_time?: string;
  end_time?: string;
  kind: "unavailable" | "preferred";
  note?: string;
}) {
  return request<Availability>("/availability", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface Publication {
  id: string;
  version: number;
  period_start: string;
  days: number;
}

export interface MySchedule {
  publication: Publication | null;
  assignments: {
    id: string;
    date: string;
    shift_id: string;
    start_time: string;
    end_time: string;
  }[];
  confirmation: { status: string; reason: string } | null;
}

export function mySchedule() {
  return request<MySchedule>("/me/schedule");
}

export function respondConfirmation(publicationId: string, action: "confirm" | "decline", reason = "") {
  return request<{ status: string }>(
    `/publications/${publicationId}/confirmations`,
    { method: "POST", body: JSON.stringify({ action, reason }) },
  );
}
```

`frontend/src/stores/workforce.ts`：

```ts
import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/workforce";

export const useWorkforceStore = defineStore("workforce", () => {
  const profile = ref<api.WorkforceProfile | null>(null);
  const loading = ref(false);

  const role = ref<"admin" | "manager" | "employee">("employee");
  const teams = ref<{ id: string; name: string }[]>([]);

  async function load(): Promise<void> {
    loading.value = true;
    try {
      const data = await api.fetchProfile();
      profile.value = data;
      role.value = data.role;
      teams.value = data.teams;
    } catch {
      profile.value = null;
      role.value = "employee";
      teams.value = [];
    } finally {
      loading.value = false;
    }
  }

  return { profile, role, teams, loading, load };
});
```

- [ ] **Step 4: 接入路由与布局**

`frontend/src/router.ts` 增加：

```ts
import WorkforcePage from "./views/WorkforcePage.vue";
import EmployeePortalPage from "./views/EmployeePortalPage.vue";
```

在 MainLayout children 增加：

```ts
{ path: "workforce", name: "workforce", component: WorkforcePage },
{ path: "me", name: "me", component: EmployeePortalPage },
```

`router.beforeEach` 在登录检查后（仅已登录时执行 workforce 逻辑）：

```ts
  const wf = useWorkforceStore();
  if (auth.user) {
    if (!wf.profile) await wf.load();
    if (to.name === "me" && wf.role !== "employee") return { name: "workforce" };
    if (to.name === "workforce" && wf.role === "employee") return { name: "me" };
    if (auth.user.must_change_password && to.name !== "settings-profile") {
      return { name: "settings-profile", query: { force: "1" } };
    }
  }
```

并在文件顶部 `import { useWorkforceStore } from "./stores/workforce";`。

`frontend/src/types.ts` 的 `UserInfo` 增加：

```ts
  is_admin: boolean;
  must_change_password: boolean;
```

`MainLayout.vue` 增加导航：

```vue
<router-link v-if="wf.role !== 'employee'" to="/workforce" class="nav-item">团队排班</router-link>
<router-link v-if="wf.role === 'employee'" to="/me" class="nav-item">我的班表</router-link>
```

并在 script 中 `import { useWorkforceStore } from "../stores/workforce"; const wf = useWorkforceStore();`。

- [ ] **Step 5: 运行测试确认通过**

Run: `cd frontend; npm run test:unit -- workforce`
Expected: 2 passed。

- [ ] **Step 6: Commit**

```bash
git add frontend/src/api/workforce.ts frontend/src/stores/workforce.ts frontend/src/stores/workforce.test.ts frontend/src/types.ts frontend/src/router.ts frontend/src/layouts/MainLayout.vue
git commit -m "feat: add workforce frontend client and role-aware routing"
```

---

### Task 11: 主管团队/员工/偏好页面

**Files:**
- Create: `frontend/src/views/WorkforcePage.vue`
- Create: `frontend/src/views/workforce/TeamsPanel.vue`、`EmployeesPanel.vue`、`AvailabilityPanel.vue`
- Create: `frontend/src/views/workforce/employeeForm.ts`
- Test: `frontend/src/views/workforce/__tests__/employeeForm.test.ts`

**Interfaces:**
- Consumes: Task 10 的 workforce API 与 store。

- [ ] **Step 1: 写失败测试**

```ts
import { describe, expect, it } from "vitest";

import { toEmployeePayload } from "../employeeForm";

describe("toEmployeePayload", () => {
  it("trims fields and parses skills and attributes", () => {
    const payload = toEmployeePayload(
      {
        employee_no: " E001 ",
        display_name: " 张三 ",
        skills: "cashier, barista",
        attributes: "门店=A, 等级=3",
        hourly_cost: "22",
        max_weekly_hours: "40",
      },
      "t1",
    );
    expect(payload).toEqual({
      team_id: "t1",
      employee_no: "E001",
      display_name: "张三",
      skills: ["cashier", "barista"],
      attributes: { 门店: "A", 等级: "3" },
      hourly_cost: 22,
      max_weekly_hours: 40,
    });
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd frontend; npm run test:unit -- employeeForm`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现页面**

`frontend/src/views/workforce/employeeForm.ts`：

```ts
export interface EmployeeFormState {
  employee_no: string;
  display_name: string;
  skills: string;
  attributes: string;
  hourly_cost: number | string;
  max_weekly_hours: number | string;
}

export function toEmployeePayload(form: EmployeeFormState, teamId: string) {
  return {
    team_id: teamId,
    employee_no: form.employee_no.trim(),
    display_name: form.display_name.trim(),
    skills: form.skills.split(",").map((s) => s.trim()).filter(Boolean),
    attributes: Object.fromEntries(
      form.attributes
        .split(",")
        .map((pair) => pair.split("=").map((s) => s.trim()))
        .filter((pair) => pair.length === 2),
    ),
    hourly_cost: Number(form.hourly_cost),
    max_weekly_hours: Number(form.max_weekly_hours),
  };
}
```


`WorkforcePage.vue` 结构：

```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import * as api from "../api/workforce";
import { useWorkforceStore } from "../stores/workforce";
import AvailabilityPanel from "./workforce/AvailabilityPanel.vue";
import EmployeesPanel from "./workforce/EmployeesPanel.vue";
import TeamsPanel from "./workforce/TeamsPanel.vue";

const store = useWorkforceStore();
const tab = ref<"teams" | "employees" | "availability">("teams");
const activeTeamId = ref<string>("");
const employees = ref<api.Employee[]>([]);
const selectedEmployeeId = ref<string>("");
const error = ref("");

async function loadTeams() {
  await store.load();
  if (!activeTeamId.value && store.teams.length) activeTeamId.value = store.teams[0].id;
  await loadEmployees();
}

async function loadEmployees() {
  if (!activeTeamId.value) return;
  employees.value = (await api.listEmployees(activeTeamId.value)).items;
  if (!selectedEmployeeId.value && employees.value.length) {
    selectedEmployeeId.value = employees.value[0].id;
  }
}

onMounted(async () => {
  try {
    await loadTeams();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "加载失败";
  }
});
</script>

<template>
  <section class="card">
    <h1>团队排班</h1>
    <p v-if="error" class="form-error">{{ error }}</p>
    <div class="tabs">
      <button class="btn" :class="{ active: tab === 'teams' }" @click="tab = 'teams'">团队</button>
      <button class="btn" :class="{ active: tab === 'employees' }" @click="tab = 'employees'">员工</button>
      <button class="btn" :class="{ active: tab === 'availability' }" @click="tab = 'availability'">偏好</button>
    </div>
    <TeamsPanel v-if="tab === 'teams'" :teams="store.teams" @changed="loadTeams" />
    <EmployeesPanel
      v-else-if="tab === 'employees'"
      :team-id="activeTeamId"
      :employees="employees"
      @changed="loadEmployees"
    />
    <AvailabilityPanel
      v-else
      :employees="employees"
      :employee-id="selectedEmployeeId"
      @employee="selectedEmployeeId = $event"
    />
  </section>
</template>

<style scoped>
.tabs { display: flex; gap: 8px; margin: 16px 0; }
.tabs .active { background: var(--primary-weak); color: var(--primary); }
</style>
```

`TeamsPanel.vue`：渲染团队卡片、创建表单、主管 user id 输入。

`EmployeesPanel.vue`：

```vue
<script setup lang="ts">
import { ref } from "vue";
import * as api from "../../api/workforce";
import { toEmployeePayload } from "./employeeForm";

const props = defineProps<{ teamId: string; employees: api.Employee[] }>();
const emit = defineEmits<{ changed: [] }>();
const form = ref({ employee_no: "", display_name: "", skills: "", attributes: "", hourly_cost: 20, max_weekly_hours: 40 });
const error = ref("");
const inviteResult = ref("");

async function create() {
  error.value = "";
  try {
    await api.createEmployee(toEmployeePayload(form.value, props.teamId));
    emit("changed");
  } catch (err) {
    error.value = err instanceof Error ? err.message : "创建失败";
  }
}

async function invite(id: string) {
  inviteResult.value = "";
  const data = await api.inviteEmployee(id);
  inviteResult.value = `账号 ${data.username}，临时密码 ${data.temporary_password}（只显示一次）`;
  emit("changed");
}
</script>

<template>
  <div>
    <p v-if="error" class="form-error">{{ error }}</p>
    <p v-if="inviteResult" class="hint">{{ inviteResult }}</p>
    <table class="table">
      <thead><tr><th>工号</th><th>姓名</th><th>技能</th><th>账号</th><th></th></tr></thead>
      <tbody>
        <tr v-for="row in employees" :key="row.id">
          <td>{{ row.employee_no }}</td>
          <td>{{ row.display_name }}</td>
          <td>{{ row.skills.join(" / ") }}</td>
          <td>{{ row.user_id ? "已开通" : "未开通" }}</td>
          <td><button v-if="!row.user_id" class="btn" @click="invite(row.id)">开通账号</button></td>
        </tr>
      </tbody>
    </table>
    <form class="grid" @submit.prevent="create">
      <input v-model="form.employee_no" class="input" placeholder="工号" required />
      <input v-model="form.display_name" class="input" placeholder="姓名" required />
      <input v-model="form.skills" class="input" placeholder="技能，逗号分隔" />
      <input v-model="form.attributes" class="input" placeholder="维度，如 门店=A" />
      <button class="btn btn-primary" type="submit">新增员工</button>
    </form>
  </div>
</template>

<style scoped>
.table { width: 100%; border-collapse: collapse; font-size: 14px; }
.table th, .table td { padding: 8px; border-bottom: 1px solid var(--border); text-align: left; }
.grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 16px; }
</style>
```

`AvailabilityPanel.vue` 类似：选择员工、日期区间、类型（不可用/偏好）、时间，提交 `createAvailability`，列出 `listAvailability`。

- [ ] **Step 4: 运行测试与构建**

Run: `cd frontend; npm run test:unit -- employeeForm; npm run build`
Expected: 测试通过；构建成功。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/WorkforcePage.vue frontend/src/views/workforce
git commit -m "feat: add workforce team and employee management pages"
```

---

### Task 12: 发布按钮与员工端

**Files:**
- Create: `frontend/src/views/EmployeePortalPage.vue`、`frontend/src/components/NotificationBell.vue`
- Modify: `frontend/src/views/ScheduleView.vue`、`frontend/src/api/client.ts`、`frontend/src/types.ts`、`frontend/src/layouts/MainLayout.vue`
- Test: `frontend/src/api/workforce.test.ts`

**Interfaces:**
- Consumes: `mySchedule`、`respondConfirmation`；orchestrator `/v1/sessions/{id}/publish`。

- [ ] **Step 1: 写失败测试**

```ts
import { describe, expect, it, vi } from "vitest";

import { respondConfirmation } from "./workforce";

describe("respondConfirmation", () => {
  it("posts the action and reason to the confirmation endpoint", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(JSON.stringify({ status: "declined" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await respondConfirmation("pub_1", "decline", "时间冲突");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/confirmations");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      action: "decline",
      reason: "时间冲突",
    });
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd frontend; npm run test:unit -- workforce.test`
Expected: FAIL，文件不存在。

- [ ] **Step 3: 实现员工端**

```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import * as api from "../api/workforce";

const schedule = ref<api.MySchedule | null>(null);
const reason = ref("");
const message = ref("");
const error = ref("");

async function load() {
  try {
    schedule.value = await api.mySchedule();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "加载失败";
  }
}

async function respond(action: "confirm" | "decline") {
  if (!schedule.value?.publication) return;
  message.value = "";
  error.value = "";
  try {
    await api.respondConfirmation(schedule.value.publication.id, action, reason.value);
    message.value = action === "confirm" ? "已确认" : "已提交，主管会跟进";
    await load();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "提交失败";
  }
}

onMounted(load);
</script>

<template>
  <section class="card">
    <h1>我的班表</h1>
    <p v-if="error" class="form-error">{{ error }}</p>
    <p v-if="message" class="hint">{{ message }}</p>
    <p v-if="!schedule?.publication" class="hint">暂无已发布班表</p>
    <template v-else>
      <p class="hint">
        版本 {{ schedule.publication.version }} · {{ schedule.publication.period_start }} 起
        {{ schedule.publication.days }} 天
      </p>
      <ul class="list">
        <li v-for="item in schedule.assignments" :key="item.id">
          {{ item.date }} · {{ item.start_time }}–{{ item.end_time }}
        </li>
      </ul>
      <div v-if="schedule.confirmation?.status === 'pending'" class="actions">
        <button class="btn btn-primary" @click="respond('confirm')">确认班表</button>
        <input v-model="reason" class="input" placeholder="拒绝原因（至少 4 个字）" />
        <button class="btn" @click="respond('decline')">有冲突，提交修改</button>
      </div>
      <p v-else-if="schedule.confirmation" class="hint">
        当前状态：{{ schedule.confirmation.status }}
      </p>
    </template>
  </section>
</template>

<style scoped>
.list { padding-left: 18px; line-height: 1.9; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
</style>
```

- [ ] **Step 4: 发布入口**

`frontend/src/api/client.ts` 增加：

```ts
export function publishSession(id: string) {
  return request<{ publication_id: string; version: number }>(`/v1/sessions/${id}/publish`, {
    method: "POST",
  });
}
```

`frontend/src/types.ts` 的 `SessionDetail` 增加 `team_id: string | null;`。

`ScheduleView.vue` 在结果通过且 `session.team_id` 存在时显示：

```vue
<button v-if="detail.team_id && detail.stage === 'published'" class="btn btn-primary" @click="onPublish">
  发布班表
</button>
```

脚本：

```ts
import { publishSession } from "../api/client";

async function onPublish(): Promise<void> {
  if (!sessionId.value) return;
  await publishSession(sessionId.value);
  toast.push("班表已发布，员工可在「我的班表」确认");
}
```

（`toast` 使用现有 toast store；变量名按该文件现有命名调整。）

`frontend/src/components/NotificationBell.vue`：

```vue
<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";

interface Item {
  id: string;
  title: string;
  link: string;
  read: boolean;
}

const unread = ref(0);
const items = ref<Item[]>([]);
let timer: number | undefined;

async function load() {
  const resp = await fetch("/workforce-api/notifications", { credentials: "include" });
  if (!resp.ok) return;
  const data = await resp.json();
  items.value = data.items;
  unread.value = data.unread;
}

onMounted(() => {
  load();
  timer = window.setInterval(load, 60000);
});
onUnmounted(() => {
  if (timer) window.clearInterval(timer);
});
</script>

<template>
  <details class="notifications">
    <summary>通知<span v-if="unread"> ({{ unread }})</span></summary>
    <ul>
      <li v-for="item in items" :key="item.id">
        <router-link :to="item.link">{{ item.title }}</router-link>
      </li>
      <li v-if="!items.length">暂无通知</li>
    </ul>
  </details>
</template>
```

`MainLayout.vue` 在员工导航中渲染 `<NotificationBell />`：

```vue
<router-link v-if="wf.role === 'employee'" to="/me" class="nav-item">我的班表</router-link>
<NotificationBell v-if="wf.role === 'employee'" />
```

并在 script 中 `import NotificationBell from "../components/NotificationBell.vue";`。

- [ ] **Step 5: 运行测试与构建**

Run: `cd frontend; npm run test:unit -- workforce.test; npm run build`
Expected: 通过。

- [ ] **Step 6: Commit**

```bash
git add frontend/src/views/EmployeePortalPage.vue frontend/src/components/NotificationBell.vue frontend/src/views/ScheduleView.vue frontend/src/api/client.ts frontend/src/types.ts frontend/src/layouts/MainLayout.vue frontend/src/api/workforce.test.ts
git commit -m "feat: add employee schedule confirmation and publish action"
```

---

### Task 13: 全量验证与部署

**Files:**
- Modify: `README.md`
- Test: 无新增测试文件

- [ ] **Step 1: 后端全量**

Run: `python -m pytest -q`
Expected: 全部 passed。

Run: `python -m ruff check .`
Expected: 无输出、退出码 0。

- [ ] **Step 2: 前端全量**

Run: `cd frontend; npm run test:unit`
Expected: 全部 passed。

Run: `cd frontend; npm run build`
Expected: 构建成功。

- [ ] **Step 3: Compose 构建与健康**

Run: `docker compose up -d --build`
Expected: `ssa-workforce` 与 `ssa-workforce-db` healthy，其余服务 healthy。

Run: `docker compose ps`
Expected: 9 个容器（原 7 个 + workforce-db + workforce）。

- [ ] **Step 4: 浏览器端到端**

1. 登录 `admin`，进入「团队排班」，创建团队「A店」。
2. 新增员工 E001，点「开通账号」，记录临时密码。
3. 退出，用 E001 + 临时密码登录，确认被强制改密；改密后进入「我的班表」。
4. 管理员登录，选择团队 + 模板发起排班，审核通过后点「发布班表」。
5. 员工登录看到班表，点「确认班表」；主管端确认状态更新。
6. 刷新页面，确认登录、团队、班表仍在；检查深色模式可读。

- [ ] **Step 5: 更新 README 并提交**

README 增加 workforce 服务、端口 8005/55433、`SSA_SERVICE_TOKEN`、员工端 `/me`、发布流程说明。

```bash
git add README.md
git commit -m "docs: document workforce phase one workflow"
```

---

## 后续计划

Phase 2（请假/换班/审批/版本变更）与 Phase 3（缺口补位/LLM 助手）各自单独写计划，均以本计划产出的 workforce API 与数据模型为基础。
