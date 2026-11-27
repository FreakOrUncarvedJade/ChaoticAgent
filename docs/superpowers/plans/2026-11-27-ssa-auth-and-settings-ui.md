# SSA 登录与 LLM 配置界面 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 SmartSchedulingAgent 增加真实后端登录、LLM 配置界面、个人中心与深色模式，使系统具备身份与可配置能力。

**Architecture:** 后端在 orchestrator 内新增 `/v1/auth/*` 与 `/v1/settings/llm*` 两组接口，会话走 httpOnly Cookie + `user_sessions` 表，密码用标准库 scrypt，API Key 用 Fernet 加密存 `app_settings`；LLM 客户端改为按请求解析数据库配置（60 秒缓存，保存后失效）。前端引入 `vue-router@4`，拆出 AuthLayout/MainLayout 与 4 个页面，新增 auth/settings/toast/theme 四个 store，`client.ts` 统一带 Cookie、解析错误、401 跳登录。

**Tech Stack:** FastAPI、SQLAlchemy async、PostgreSQL/SQLite(测试)、cryptography(Fernet)、Vue 3、Vite、Pinia、vue-router 4。

**Spec:** `docs/superpowers/specs/2026-11-27-ssa-auth-and-settings-ui-design.md`

## Global Constraints

- 用户可见文案用简体中文；代码、日志、commit message 用英文。
- TDD：每个任务先写失败测试，再实现，最后实际运行测试。
- fail-loud：禁止静默降级、禁止把 API Key 明文写入数据库/日志/响应/前端。
- 禁止复用 AllFusion 数据库；`SSA_DATABASE_URL` 只能指向 ssa 实例。
- 一个任务一个 commit，前缀 `feat:` / `test:` / `chore:` / `docs:`。
- 新增依赖仅限：`cryptography>=42,<46`（后端）、`vue-router@4`（前端）。
- 测试全离线：不得访问外网、不得调用真实模型。
- Cookie：名 `ssa_session`、`HttpOnly`、`SameSite=Lax`、`Path=/`、7 天，`Secure` 由 `SSA_COOKIE_SECURE` 控制。
- 接口路径前缀 `/v1/auth` 与 `/v1/settings`。

## Review Focus

- 两个浏览器同时登录时改密：当前会话必须保留、其他会话必须失效。
- SQLite 返回 naive datetime，会话过期判断必须先补 UTC，否则 `TypeError` 而不是 401。
- PUT 配置未传 `api_key` 时必须保留原密文；切到 mock 再切回真实 provider 不能丢 Key。
- `SSA_SETTINGS_KEY` 缺失或轮换：PUT 返回 500 且文案可操作；GET 仍要能返回脱敏值而不是 500。
- 登录接口自身的 401 不能触发全局跳转循环；业务接口 401 必须带 `redirect` 回跳。

---

### Task 1: 加密与密码原语

**Files:**
- Create: `common/security.py`
- Modify: `common/errors.py`（新增 `ConfigurationError`）
- Modify: `pyproject.toml`（新增 cryptography）
- Test: `common/tests/test_security.py`

**Interfaces:**
- Produces: `hash_password(str) -> str`、`verify_password(str, str) -> bool`、`new_session_token() -> str`、`hash_session_token(str) -> str`、`encrypt_secret(key: str, plaintext: str) -> str`、`decrypt_secret(key: str, token: str) -> str`、`mask_secret(str | None) -> str`。

- [ ] **Step 1: 写失败测试** `common/tests/test_security.py`

```python
import pytest
from cryptography.fernet import Fernet

from common.errors import ConfigurationError
from common.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    hash_session_token,
    mask_secret,
    new_session_token,
    verify_password,
)


def test_password_roundtrip_and_rejection():
    encoded = hash_password("secret-pass")
    assert encoded.startswith("scrypt$")
    assert verify_password("secret-pass", encoded) is True
    assert verify_password("wrong-pass", encoded) is False
    assert verify_password("secret-pass", "garbage") is False


def test_session_token_is_random_and_hash_is_stable():
    first, second = new_session_token(), new_session_token()
    assert first != second
    assert hash_session_token(first) == hash_session_token(first)
    assert len(hash_session_token(first)) == 64


def test_encrypt_roundtrip_and_missing_key_fails_loud():
    key = Fernet.generate_key().decode()
    token = encrypt_secret(key, "sk-test-1234567890")
    assert "sk-test" not in token
    assert decrypt_secret(key, token) == "sk-test-1234567890"
    with pytest.raises(ConfigurationError):
        encrypt_secret("", "sk-test")
    with pytest.raises(ConfigurationError):
        decrypt_secret("", token)


def test_mask_secret_keeps_only_edges():
    assert mask_secret(None) == ""
    assert mask_secret("") == ""
    assert mask_secret("short") == "****"
    assert mask_secret("sk-1234567890abcdef") == "sk-1****cdef"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest common/tests/test_security.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'cryptography'` 或 `common.security`。

- [ ] **Step 3: 安装依赖并登记到 pyproject**

```powershell
python -m pip install "cryptography>=42,<46"
```

在 `pyproject.toml` 的 `dependencies` 末尾加入 `"cryptography>=42,<46",`。

- [ ] **Step 4: 实现**

`common/errors.py` 末尾追加：

```python
class ConfigurationError(SsaError):
    code, http_status = "configuration_error", 500
```

`common/security.py`：

```python
import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken

from common.errors import ConfigurationError

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value.encode("ascii"))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def encrypt_secret(key: str, plaintext: str) -> str:
    if not key:
        raise ConfigurationError(
            "未配置 SSA_SETTINGS_KEY，无法保存密钥", details={"env": "SSA_SETTINGS_KEY"}
        )
    try:
        return Fernet(key.encode("ascii")).encrypt(plaintext.encode("utf-8")).decode("ascii")
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(
            "SSA_SETTINGS_KEY 不是合法的 Fernet 密钥", details={"env": "SSA_SETTINGS_KEY"}
        ) from exc


def decrypt_secret(key: str, token: str) -> str:
    if not key:
        raise ConfigurationError(
            "未配置 SSA_SETTINGS_KEY，无法读取密钥", details={"env": "SSA_SETTINGS_KEY"}
        )
    try:
        return Fernet(key.encode("ascii")).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ConfigurationError(
            "SSA_SETTINGS_KEY 无法解密已保存的密钥", details={"env": "SSA_SETTINGS_KEY"}
        ) from exc


def mask_secret(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest common/tests/test_security.py -v`
Expected: 4 passed。

- [ ] **Step 6: Commit**

```bash
git add common/security.py common/errors.py common/tests/test_security.py pyproject.toml
git commit -m "feat: add password hashing and secret encryption primitives"
```

---

### Task 2: 数据表与配置项

**Files:**
- Modify: `common/models.py`
- Modify: `common/config.py`
- Test: `common/tests/test_config.py`（追加断言）

**Interfaces:**
- Produces: `User(id, username, password_hash, created_at, last_login_at)`、`UserSession(id, user_id, token_hash, created_at, expires_at)`、`AppSetting(key, value, updated_at)`；`Settings.admin_username/admin_password/settings_key/cookie_secure`。

- [ ] **Step 1: 追加失败测试** 到 `common/tests/test_config.py`

```python
def test_auth_settings_defaults():
    s = Settings(_env_file=None)
    assert s.admin_username == "admin"
    assert s.admin_password
    assert s.settings_key == ""
    assert s.cookie_secure is False
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest common/tests/test_config.py -v`
Expected: FAIL，`AttributeError: 'Settings' object has no attribute 'admin_username'`。

- [ ] **Step 3: 实现**

`common/config.py` 在 `llm_timeout_s` 后加入：

```python
    admin_username: str = "admin"
    admin_password: str = "ssa-admin-dev"
    settings_key: str = ""
    cookie_secure: bool = False
```

`common/models.py` 末尾追加：

```python
class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest common/tests/test_config.py -v`
Expected: 3 passed。

- [ ] **Step 5: Commit**

```bash
git add common/config.py common/models.py common/tests/test_config.py
git commit -m "feat: add users, sessions and app settings tables plus auth config"
```

---

### Task 3: 登录 / 登出 / 当前用户 / 改密

**Files:**
- Create: `orchestrator/auth.py`
- Modify: `orchestrator/service.py`（注册路由、lifespan 初始化管理员、`build_deps` 用 `DbLlm`）
- Test: `orchestrator/tests/test_auth_api.py`

**Interfaces:**
- Consumes: Task 1 的 security 函数、Task 2 的模型与配置。
- Produces: `auth.router`、`auth.current_user`（FastAPI 依赖）、`auth.ensure_admin(session)`、`auth.reset_login_rate_limit()`、`SESSION_COOKIE = "ssa_session"`。

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_auth_api.py`

```python
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from common.config import get_settings
from common.db import get_session as db_dep
from common.ids import new_id
from common.models import User, UserSession
from common.security import hash_password, verify_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _create_user(session, username: str = "admin") -> User:
    user = User(id=new_id("usr_"), username=username, password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()
    return user


async def _login(client: httpx.AsyncClient, username: str = "admin", password: str = PASSWORD):
    return await client.post("/v1/auth/login", json={"username": username, "password": password})


async def test_login_sets_cookie_and_me_returns_user(client, session):
    await _create_user(session)
    resp = await _login(client)
    assert resp.status_code == 204
    assert resp.cookies.get("ssa_session")
    set_cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in set_cookie and "SameSite=lax" in set_cookie.replace("samesite", "SameSite")

    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "admin"


async def test_login_rejects_bad_password_and_unknown_user(client, session):
    await _create_user(session)
    assert (await _login(client, password="wrong")).status_code == 401
    assert (await _login(client, username="ghost")).status_code == 401


async def test_me_requires_session(client):
    resp = await client.get("/v1/auth/me")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "not authenticated"


async def test_expired_session_is_rejected(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    row = await session.scalar(select(UserSession))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()
    assert (await client.get("/v1/auth/me")).status_code == 401


async def test_logout_clears_session(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    resp = await client.post("/v1/auth/logout")
    assert resp.status_code == 204
    assert (await client.get("/v1/auth/me")).status_code == 401
    assert (await session.scalars(select(UserSession))).all() == []


async def test_change_password_keeps_current_session_and_drops_others(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        assert (await _login(other)).status_code == 204
        assert (await other.get("/v1/auth/me")).status_code == 200

        bad = await client.post(
            "/v1/auth/password", json={"old_password": "wrong", "new_password": "new-secret-pass"}
        )
        assert bad.status_code == 400

        ok = await client.post(
            "/v1/auth/password", json={"old_password": PASSWORD, "new_password": "new-secret-pass"}
        )
        assert ok.status_code == 204

        assert (await other.get("/v1/auth/me")).status_code == 401
        assert (await client.get("/v1/auth/me")).status_code == 200

        assert (await _login(client, password=PASSWORD)).status_code == 401
        assert (await _login(client, password="new-secret-pass")).status_code == 204


async def test_login_is_rate_limited(client, session):
    await _create_user(session)
    for _ in range(10):
        assert (await _login(client, password="wrong")).status_code == 401
    assert (await _login(client, password="wrong")).status_code == 429


async def test_ensure_admin_creates_once(session):
    await auth.ensure_admin(session)
    users = (await session.scalars(select(User))).all()
    assert len(users) == 1
    assert users[0].username == get_settings().admin_username
    assert verify_password(get_settings().admin_password, users[0].password_hash)

    await auth.ensure_admin(session)
    assert len((await session.scalars(select(User))).all()) == 1
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_auth_api.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'orchestrator.auth'`。

- [ ] **Step 3: 实现** `orchestrator/auth.py`

```python
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.ids import new_id
from common.models import User, UserSession
from common.security import hash_password, hash_session_token, new_session_token, verify_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/auth", tags=["auth"])
SESSION_COOKIE = "ssa_session"
SESSION_TTL = timedelta(days=7)
LOGIN_LIMIT = 10
LOGIN_WINDOW_S = 60.0

_login_attempts: dict[str, list[float]] = {}

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


def reset_login_rate_limit() -> None:
    _login_attempts.clear()


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _check_rate_limit(ip: str) -> None:
    now = time.monotonic()
    attempts = [stamp for stamp in _login_attempts.get(ip, []) if now - stamp < LOGIN_WINDOW_S]
    if len(attempts) >= LOGIN_LIMIT:
        _login_attempts[ip] = attempts
        raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试")
    attempts.append(now)
    _login_attempts[ip] = attempts


def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=get_settings().cookie_secure,
        path="/",
    )


async def current_user(request: Request, session: SessionDep) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="not authenticated")
    record = await session.scalar(
        select(UserSession).where(UserSession.token_hash == hash_session_token(token))
    )
    if record is None or _aware(record.expires_at) <= _now():
        raise HTTPException(status_code=401, detail="not authenticated")
    user = await session.get(User, record.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    return user


@router.post("/login", status_code=204)
async def login(body: LoginIn, request: Request, response: Response, session: SessionDep):
    ip = request.client.host if request.client else "unknown"
    _check_rate_limit(ip)
    user = await session.scalar(select(User).where(User.username == body.username))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="账号或密码错误")
    now = _now()
    await session.execute(delete(UserSession).where(UserSession.expires_at <= now))
    token = new_session_token()
    session.add(
        UserSession(
            id=new_id("us_"),
            user_id=user.id,
            token_hash=hash_session_token(token),
            expires_at=now + SESSION_TTL,
        )
    )
    user.last_login_at = now
    await session.commit()
    _set_session_cookie(response, token)
    response.status_code = 204
    return response


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    session: SessionDep,
    _user: Annotated[User, Depends(current_user)],
):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await session.execute(
            delete(UserSession).where(UserSession.token_hash == hash_session_token(token))
        )
        await session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.status_code = 204
    return response


@router.get("/me")
async def me(user: Annotated[User, Depends(current_user)]) -> dict:
    return _user_payload(user)


@router.post("/password", status_code=204)
async def change_password(
    body: PasswordIn,
    request: Request,
    response: Response,
    session: SessionDep,
    user: Annotated[User, Depends(current_user)],
):
    if not verify_password(body.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="原密码错误")
    user.password_hash = hash_password(body.new_password)
    token = request.cookies.get(SESSION_COOKIE) or ""
    await session.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.token_hash != hash_session_token(token),
        )
    )
    await session.commit()
    response.status_code = 204
    return response


async def ensure_admin(session: AsyncSession) -> None:
    count = await session.scalar(select(func.count()).select_from(User))
    if count:
        return
    cfg = get_settings()
    if not cfg.admin_password:
        raise RuntimeError("SSA_ADMIN_PASSWORD is required to initialize the admin user")
    session.add(
        User(
            id=new_id("usr_"),
            username=cfg.admin_username,
            password_hash=hash_password(cfg.admin_password),
        )
    )
    await session.commit()
    logger.warning("admin initialized username=%s, please change password", cfg.admin_username)
```

- [ ] **Step 4: 接入 service**

`orchestrator/service.py`：

```python
from orchestrator import auth, periods, reviews, settings_api
```

`build_deps` 里把 `llm=build_llm(settings)` 改为 `llm=DbLlm(settings)`，并加导入：

```python
from orchestrator.llm_runtime import DbLlm
```

lifespan 开头插入：

```python
    async for db in get_session():
        await auth.ensure_admin(db)
```

`app` 创建后、异常处理器附近注册路由：

```python
app.include_router(auth.router)
app.include_router(settings_api.router)
```

> 注：`settings_api` 与 `DbLlm` 在 Task 4/5 创建；本步骤可先只写 `auth` 的导入与 `include_router(auth.router)`，把 `settings_api` 与 `DbLlm` 留到对应任务再改，保证本任务测试可独立通过。

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest orchestrator/tests/test_auth_api.py orchestrator/tests/test_session_api.py -v`
Expected: 全部 passed。

- [ ] **Step 6: Commit**

```bash
git add orchestrator/auth.py orchestrator/service.py orchestrator/tests/test_auth_api.py
git commit -m "feat: add cookie session auth endpoints and admin bootstrap"
```

---

### Task 4: 数据库驱动的 LLM 配置解析

**Files:**
- Create: `orchestrator/llm_runtime.py`
- Modify: `orchestrator/service.py`（`build_deps` 使用 `DbLlm`）
- Test: `orchestrator/tests/test_llm_runtime.py`

**Interfaces:**
- Consumes: `AppSetting`、security 解密函数、`build_llm`/`OpenAiLlm`/`MockLlm`。
- Produces: `LlmConfig`、`LLM_SETTING_KEY = "llm"`、`load_llm_config(session, *, use_cache=True) -> LlmConfig | None`、`invalidate_llm_cache()`、`DbLlm`。

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_llm_runtime.py`

```python
import pytest
from cryptography.fernet import Fernet

from common.config import get_settings
from common.errors import LlmError
from common.models import AppSetting
from orchestrator import llm_runtime


@pytest.fixture(autouse=True)
def settings_key(monkeypatch):
    monkeypatch.setenv("SSA_SETTINGS_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()
    yield
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()


async def test_missing_setting_returns_none(session):
    assert await llm_runtime.load_llm_config(session) is None


async def test_stored_config_is_decrypted_and_cached(session):
    from common.security import encrypt_secret

    key = get_settings().settings_key
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key_enc": encrypt_secret(key, "sk-secret"),
                "api_key_masked": "sk-s****cret",
            },
        )
    )
    await session.commit()

    config = await llm_runtime.load_llm_config(session)
    assert config is not None
    assert (config.provider, config.model, config.api_key) == ("dashscope", "qwen-test", "sk-secret")

    cached = await llm_runtime.load_llm_config(session)
    assert cached is config


async def test_invalidate_forces_reload(session):
    from common.security import encrypt_secret

    key = get_settings().settings_key
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={"provider": "mock", "base_url": "", "model": "", "api_key_enc": "", "api_key_masked": ""},
        )
    )
    await session.commit()
    assert (await llm_runtime.load_llm_config(session)).provider == "mock"

    row = await session.get(AppSetting, llm_runtime.LLM_SETTING_KEY)
    row.value = {
        "provider": "openai",
        "base_url": "https://example.test/v1",
        "model": "gpt-test",
        "api_key_enc": encrypt_secret(key, "sk-next"),
        "api_key_masked": "sk-n****next",
    }
    await session.commit()
    assert (await llm_runtime.load_llm_config(session)).provider == "mock"

    llm_runtime.invalidate_llm_cache()
    assert (await llm_runtime.load_llm_config(session)).provider == "openai"


async def test_db_llm_fails_loud_when_key_missing(session, monkeypatch):
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key_enc": "",
                "api_key_masked": "",
            },
        )
    )
    await session.commit()
    llm_runtime.invalidate_llm_cache()

    async def fake_get_session():
        yield session

    monkeypatch.setattr(llm_runtime, "get_session", fake_get_session)
    client = llm_runtime.DbLlm(get_settings())

    with pytest.raises(LlmError):
        await client._client()
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_llm_runtime.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'orchestrator.llm_runtime'`。

- [ ] **Step 3: 实现** `orchestrator/llm_runtime.py`

```python
import time
from dataclasses import dataclass
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from common.config import Settings, get_settings
from common.db import get_session
from common.errors import LlmError
from common.llm import LlmClient, MockLlm, OpenAiLlm, build_llm
from common.models import AppSetting
from common.security import decrypt_secret

T = TypeVar("T")

LLM_SETTING_KEY = "llm"
CACHE_TTL_S = 60.0

_cache: tuple[float, "LlmConfig | None"] | None = None


@dataclass(frozen=True)
class LlmConfig:
    provider: str
    base_url: str
    model: str
    api_key: str


def invalidate_llm_cache() -> None:
    global _cache
    _cache = None


def _parse(value: dict, key: str) -> LlmConfig:
    provider = str(value.get("provider") or "mock")
    encrypted = str(value.get("api_key_enc") or "")
    api_key = decrypt_secret(key, encrypted) if encrypted else ""
    return LlmConfig(
        provider=provider,
        base_url=str(value.get("base_url") or ""),
        model=str(value.get("model") or ""),
        api_key=api_key,
    )


async def load_llm_config(session: AsyncSession, *, use_cache: bool = True) -> LlmConfig | None:
    global _cache
    now = time.monotonic()
    if use_cache and _cache is not None and now - _cache[0] < CACHE_TTL_S:
        return _cache[1]
    row = await session.get(AppSetting, LLM_SETTING_KEY)
    config = _parse(row.value or {}, get_settings().settings_key) if row is not None else None
    _cache = (now, config)
    return config


class DbLlm:
    """Resolve the LLM client from app_settings per call, falling back to environment settings."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    async def _client(self) -> LlmClient:
        config: LlmConfig | None = None
        async for session in get_session():
            config = await load_llm_config(session)
            break
        if config is None:
            return build_llm(self._settings)
        if config.provider == "mock":
            return MockLlm({"note": "mock"})
        if not config.api_key:
            raise LlmError("LLM 已启用真实 provider 但未配置 API Key")
        return OpenAiLlm(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            timeout_s=self._settings.llm_timeout_s,
            provider=config.provider,
        )

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        client = await self._client()
        return await client.complete_json(
            system=system, user=user, schema=schema, temperature=temperature
        )
```

`orchestrator/service.py`：`build_deps` 改为：

```python
def build_deps() -> Deps:
    settings = get_settings()
    return Deps(
        llm=DbLlm(settings),
        constraints=HttpConstraintClient(settings.constraint_url),
        solver=HttpSolverClient(settings.solver_url),
        audit=AuditAdapter(),
        settings=settings,
    )
```

并删除不再使用的 `from common.llm import build_llm`（若别处未用）。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest orchestrator/tests/test_llm_runtime.py orchestrator/tests/test_pipeline.py -v`
Expected: 全部 passed。

- [ ] **Step 5: Commit**

```bash
git add orchestrator/llm_runtime.py orchestrator/service.py orchestrator/tests/test_llm_runtime.py
git commit -m "feat: resolve llm config from app settings with ttl cache"
```

---

### Task 5: LLM 配置读写与连通性测试接口

**Files:**
- Create: `orchestrator/settings_api.py`
- Modify: `orchestrator/service.py`（注册 `settings_api.router`）
- Test: `orchestrator/tests/test_settings_api.py`

**Interfaces:**
- Consumes: `auth.current_user`、`llm_runtime.load_llm_config/invalidate_llm_cache/LlmConfig`、security 加密与脱敏。
- Produces: `settings_api.router`、`settings_api._probe(config, timeout_s)`。

- [ ] **Step 1: 写失败测试** `orchestrator/tests/test_settings_api.py`

```python
import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport
from sqlalchemy import select

from common.config import get_settings
from common.db import get_session as db_dep
from common.errors import LlmError
from common.ids import new_id
from common.models import AppSetting, User
from common.security import hash_password
from orchestrator import auth, llm_runtime, settings_api
from orchestrator.service import app

PASSWORD = "secret-pass"
API_KEY = "sk-1234567890abcdef"


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    monkeypatch.setenv("SSA_SETTINGS_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SSA_LLM_PROVIDER", "mock")
    monkeypatch.setenv("SSA_LLM_API_KEY", "")
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()
    yield
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()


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


async def test_settings_require_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/settings/llm")).status_code == 401
    app.dependency_overrides.clear()


async def test_get_defaults_when_nothing_saved(client):
    body = (await client.get("/v1/settings/llm")).json()
    assert body["provider"] == "mock"
    assert body["api_key_masked"] == ""
    assert body["updated_at"] is None


async def test_put_masks_key_and_never_returns_plaintext(client, session):
    resp = await client.put(
        "/v1/settings/llm",
        json={
            "provider": "dashscope",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen-test",
            "api_key": API_KEY,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["api_key_masked"] == "sk-1****cdef"
    assert API_KEY not in resp.text

    row = await session.get(AppSetting, llm_runtime.LLM_SETTING_KEY)
    assert API_KEY not in str(row.value)
    assert row.value["api_key_enc"]

    assert API_KEY not in (await client.get("/v1/settings/llm")).text


async def test_put_without_key_preserves_stored_key(client, session):
    payload = {
        "provider": "dashscope",
        "base_url": "https://example.test/v1",
        "model": "qwen-test",
    }
    assert (await client.put("/v1/settings/llm", json={**payload, "api_key": API_KEY})).status_code == 200
    resp = await client.put("/v1/settings/llm", json={**payload, "model": "qwen-next"})
    assert resp.status_code == 200
    assert resp.json()["api_key_masked"] == "sk-1****cdef"

    llm_runtime.invalidate_llm_cache()
    cfg = await llm_runtime.load_llm_config(session)
    assert cfg is not None and cfg.api_key == API_KEY and cfg.model == "qwen-next"


async def test_save_fails_loud_without_settings_key(client, monkeypatch):
    monkeypatch.delenv("SSA_SETTINGS_KEY")
    get_settings.cache_clear()
    resp = await client.put(
        "/v1/settings/llm",
        json={"provider": "dashscope", "base_url": "https://x.test/v1", "model": "m", "api_key": API_KEY},
    )
    assert resp.status_code == 500
    assert resp.json()["code"] == "configuration_error"


async def test_save_rejects_real_provider_without_key(client):
    resp = await client.put(
        "/v1/settings/llm",
        json={"provider": "dashscope", "base_url": "https://x.test/v1", "model": "m"},
    )
    assert resp.status_code == 422


async def test_mock_test_endpoint_is_ok(client):
    resp = await client.post("/v1/settings/llm/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["model"] == "mock"


async def test_test_endpoint_reports_upstream_error(client, monkeypatch):
    assert (
        await client.put(
            "/v1/settings/llm",
            json={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key": API_KEY,
            },
        )
    ).status_code == 200

    async def failing_probe(config, timeout_s):
        raise LlmError("上游鉴权失败")

    monkeypatch.setattr(settings_api, "_probe", failing_probe)
    body = (await client.post("/v1/settings/llm/test")).json()
    assert body["ok"] is False
    assert body["message"] == "上游鉴权失败"
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest orchestrator/tests/test_settings_api.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'orchestrator.settings_api'`。

- [ ] **Step 3: 实现** `orchestrator/settings_api.py`

```python
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.errors import LlmError, ValidationError
from common.llm import OpenAiLlm
from common.models import AppSetting, User
from common.security import encrypt_secret, mask_secret
from orchestrator.auth import current_user
from orchestrator.llm_runtime import (
    LLM_SETTING_KEY,
    LlmConfig,
    invalidate_llm_cache,
    load_llm_config,
)

router = APIRouter(prefix="/v1/settings", tags=["settings"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(current_user)]


class LlmSettingsIn(BaseModel):
    provider: Literal["mock", "dashscope", "openai"]
    base_url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=120)
    api_key: str | None = Field(default=None, max_length=300)


class _Ping(BaseModel):
    status: str = "ok"


def _payload(row: AppSetting | None) -> dict:
    cfg = get_settings()
    if row is None:
        return {
            "provider": cfg.llm_provider,
            "base_url": cfg.llm_base_url,
            "model": cfg.llm_model,
            "api_key_masked": mask_secret(cfg.llm_api_key),
            "updated_at": None,
        }
    value = row.value or {}
    return {
        "provider": value.get("provider", "mock"),
        "base_url": value.get("base_url", ""),
        "model": value.get("model", ""),
        "api_key_masked": value.get("api_key_masked", ""),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/llm")
async def get_llm_settings(session: SessionDep, _user: UserDep) -> dict:
    return _payload(await session.get(AppSetting, LLM_SETTING_KEY))


@router.put("/llm")
async def save_llm_settings(body: LlmSettingsIn, session: SessionDep, _user: UserDep) -> dict:
    cfg = get_settings()
    row = await session.get(AppSetting, LLM_SETTING_KEY)
    current = dict(row.value or {}) if row is not None else {}
    encrypted = str(current.get("api_key_enc") or "")
    masked = str(current.get("api_key_masked") or "")

    if body.api_key:
        encrypted = encrypt_secret(cfg.settings_key, body.api_key)
        masked = mask_secret(body.api_key)
    if body.provider != "mock" and not encrypted:
        raise ValidationError("启用真实模型时必须填写 API Key")
    if body.provider != "mock" and not body.base_url:
        raise ValidationError("启用真实模型时必须填写 Base URL")

    value = {
        "provider": body.provider,
        "base_url": body.base_url,
        "model": body.model,
        "api_key_enc": encrypted,
        "api_key_masked": masked,
    }
    if row is None:
        row = AppSetting(key=LLM_SETTING_KEY, value=value)
        session.add(row)
    else:
        row.value = value
    await session.commit()
    invalidate_llm_cache()
    return _payload(row)


async def _probe(config: LlmConfig, timeout_s: float) -> None:
    client = OpenAiLlm(
        base_url=config.base_url,
        api_key=config.api_key,
        model=config.model,
        timeout_s=timeout_s,
        provider=config.provider,
    )
    await client.complete_json(
        system='Reply with JSON {"status": "ok"} and nothing else.',
        user="ping",
        schema=_Ping,
    )


@router.post("/llm/test")
async def test_llm_settings(session: SessionDep, _user: UserDep) -> dict:
    cfg = get_settings()
    config = await load_llm_config(session, use_cache=False)
    if config is None:
        config = LlmConfig(
            provider=cfg.llm_provider,
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_key=cfg.llm_api_key,
        )
    if config.provider == "mock":
        return {"ok": True, "latency_ms": 0, "model": "mock", "message": "mock 模式无需外部调用"}
    if not config.api_key:
        return {"ok": False, "latency_ms": 0, "model": config.model, "message": "未配置 API Key"}

    started = time.perf_counter()
    try:
        await _probe(config, cfg.llm_timeout_s)
    except LlmError as exc:
        latency = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "latency_ms": latency, "model": config.model, "message": exc.message}
    latency = int((time.perf_counter() - started) * 1000)
    return {"ok": True, "latency_ms": latency, "model": config.model, "message": "连接正常"}
```

`orchestrator/service.py` 加入 `from orchestrator import auth, periods, reviews, settings_api`，并 `app.include_router(settings_api.router)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest orchestrator/tests/test_settings_api.py orchestrator/tests/test_auth_api.py -v`
Expected: 全部 passed。

- [ ] **Step 5: Commit**

```bash
git add orchestrator/settings_api.py orchestrator/service.py orchestrator/tests/test_settings_api.py
git commit -m "feat: add llm settings read, save and connectivity test endpoints"
```

---

### Task 6: 环境变量、Compose 与文档

**Files:**
- Modify: `.env.example`、`.env.docker.example`、`docker-compose.yml`
- Modify: `README.md`

**Interfaces:**
- Produces: compose 向 orchestrator 注入 `SSA_ADMIN_USERNAME`、`SSA_ADMIN_PASSWORD`、`SSA_SETTINGS_KEY`、`SSA_COOKIE_SECURE`。

- [ ] **Step 1: 生成一个可用的 Fernet 开发密钥**

Run:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

把输出作为示例值写入两个 env 模板（仅开发默认值）。

- [ ] **Step 2: 更新 `.env.example` 与 `.env.docker.example`**

在两个文件的 LLM 配置块后追加：

```ini
# 登录与会话（首个管理员由启动时的空表检查创建）
SSA_ADMIN_USERNAME=admin
SSA_ADMIN_PASSWORD=ssa-admin-dev
# Fernet key used to encrypt the stored LLM api key; required for saving settings.
SSA_SETTINGS_KEY=<生成的密钥>
# 仅 HTTPS 部署时设为 1
SSA_COOKIE_SECURE=0
```

- [ ] **Step 3: 更新 `docker-compose.yml`**

`x-backend-env` 中加入：

```yaml
  SSA_ADMIN_USERNAME: ${SSA_ADMIN_USERNAME:-admin}
  SSA_ADMIN_PASSWORD: ${SSA_ADMIN_PASSWORD:-ssa-admin-dev}
  SSA_SETTINGS_KEY: ${SSA_SETTINGS_KEY:-}
  SSA_COOKIE_SECURE: ${SSA_COOKIE_SECURE:-0}
```

- [ ] **Step 4: 更新 README**

在 Docker Compose 小节追加一段「登录与模型配置」（中文）：首次启动用 `SSA_ADMIN_USERNAME/SSA_ADMIN_PASSWORD` 登录，登录后到「API 配置」填写 provider/base_url/model/api_key，保存需要 `SSA_SETTINGS_KEY`；API Key 加密存储且不回显。

- [ ] **Step 5: 校验 compose 语法**

Run: `docker compose config --quiet`
Expected: 退出码 0。

- [ ] **Step 6: Commit**

```bash
git add .env.example .env.docker.example docker-compose.yml README.md
git commit -m "chore: wire auth and settings env vars into compose and docs"
```

---

### Task 7: 前端基础设施（路由、请求、store、主题）

**Files:**
- Modify: `frontend/package.json`（新增 vue-router）
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/main.ts`
- Modify: `frontend/src/App.vue`
- Create: `frontend/src/router.ts`
- Create: `frontend/src/views/WorkspaceView.vue`（从旧 App.vue 迁移 tab 页）
- Create: `frontend/src/stores/auth.ts`
- Create: `frontend/src/stores/settings.ts`
- Create: `frontend/src/stores/toast.ts`
- Create: `frontend/src/stores/theme.ts`
- Create: `frontend/src/styles/theme.css`

**Interfaces:**
- Produces: `router`、`onUnauthorized(handler)`、`useAuthStore`、`useSettingsStore`、`useToastStore`、`useThemeStore`；`client.ts` 导出 `login/logout/fetchMe/changePassword/getLlmSettings/saveLlmSettings/testLlmSettings`。

- [ ] **Step 1: 安装依赖**

Run: `cd frontend; npm install vue-router@4`

- [ ] **Step 2: 重写 `frontend/src/api/client.ts`**

保留原有 `startSession/getSession/submitReview/cancelSession/getAuditDiff/subscribeEvents`，并把 `request` 替换为：

```ts
const BASE = import.meta.env.VITE_API_BASE ?? "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function onUnauthorized(handler: () => void): void {
  unauthorizedHandler = handler;
}

interface ErrorBody {
  detail?: unknown;
  message?: string;
}

function errorMessage(body: ErrorBody | null, status: number): string {
  if (body) {
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return "请求参数校验失败";
    if (typeof body.message === "string") return body.message;
  }
  return `请求失败 ${status}`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    const body = (await resp.json().catch(() => null)) as ErrorBody | null;
    if (resp.status === 401 && !path.startsWith("/v1/auth/login")) unauthorizedHandler?.();
    throw new ApiError(resp.status, errorMessage(body, resp.status));
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}
```

并在文件末尾追加：

```ts
export interface UserInfo {
  id: string;
  username: string;
  created_at: string | null;
  last_login_at: string | null;
}

export interface LlmSettings {
  provider: "mock" | "dashscope" | "openai";
  base_url: string;
  model: string;
  api_key_masked: string;
  updated_at: string | null;
}

export interface LlmTestResult {
  ok: boolean;
  latency_ms: number;
  model: string;
  message: string;
}

export function login(body: { username: string; password: string }) {
  return request<void>("/v1/auth/login", { method: "POST", body: JSON.stringify(body) });
}

export function logout() {
  return request<void>("/v1/auth/logout", { method: "POST" });
}

export function fetchMe() {
  return request<UserInfo>("/v1/auth/me");
}

export function changePassword(body: { old_password: string; new_password: string }) {
  return request<void>("/v1/auth/password", { method: "POST", body: JSON.stringify(body) });
}

export function getLlmSettings() {
  return request<LlmSettings>("/v1/settings/llm");
}

export function saveLlmSettings(body: {
  provider: LlmSettings["provider"];
  base_url: string;
  model: string;
  api_key?: string;
}) {
  return request<LlmSettings>("/v1/settings/llm", { method: "PUT", body: JSON.stringify(body) });
}

export function testLlmSettings() {
  return request<LlmTestResult>("/v1/settings/llm/test", { method: "POST" });
}
```

- [ ] **Step 3: 新增 store**

`stores/auth.ts`：

```ts
import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/client";

export const useAuthStore = defineStore("auth", () => {
  const user = ref<api.UserInfo | null>(null);
  const loaded = ref(false);
  const loading = ref(false);

  async function fetchMe(): Promise<void> {
    try {
      user.value = await api.fetchMe();
    } catch {
      user.value = null;
    } finally {
      loaded.value = true;
    }
  }

  async function login(username: string, password: string): Promise<void> {
    loading.value = true;
    try {
      await api.login({ username, password });
      user.value = await api.fetchMe();
      loaded.value = true;
    } finally {
      loading.value = false;
    }
  }

  async function logout(): Promise<void> {
    try {
      await api.logout();
    } finally {
      user.value = null;
    }
  }

  async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
    await api.changePassword({ old_password: oldPassword, new_password: newPassword });
  }

  function clear(): void {
    user.value = null;
  }

  return { user, loaded, loading, fetchMe, login, logout, changePassword, clear };
});
```

`stores/toast.ts`：

```ts
import { defineStore } from "pinia";
import { ref } from "vue";

export type ToastType = "success" | "error" | "info";

export interface ToastItem {
  id: number;
  type: ToastType;
  message: string;
}

export const useToastStore = defineStore("toast", () => {
  const items = ref<ToastItem[]>([]);
  let seq = 0;

  function dismiss(id: number): void {
    items.value = items.value.filter((item) => item.id !== id);
  }

  function push(type: ToastType, message: string): void {
    const id = ++seq;
    items.value.push({ id, type, message });
    window.setTimeout(() => dismiss(id), 3000);
  }

  return { items, push, dismiss };
});
```

`stores/theme.ts`：

```ts
import { defineStore } from "pinia";
import { computed, ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";

const STORAGE_KEY = "ssa_theme";

export const useThemeStore = defineStore("theme", () => {
  const stored = localStorage.getItem(STORAGE_KEY);
  const mode = ref<ThemeMode>(stored === "light" || stored === "dark" ? stored : "system");

  const label = computed(() =>
    mode.value === "light" ? "浅色" : mode.value === "dark" ? "深色" : "跟随系统",
  );

  function apply(): void {
    const dark =
      mode.value === "dark" ||
      (mode.value === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }

  function setMode(next: ThemeMode): void {
    mode.value = next;
    localStorage.setItem(STORAGE_KEY, next);
    apply();
  }

  function cycle(): void {
    setMode(mode.value === "light" ? "dark" : mode.value === "dark" ? "system" : "light");
  }

  apply();
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (mode.value === "system") apply();
  });

  return { mode, label, apply, setMode, cycle };
});
```

`stores/settings.ts`：

```ts
import { defineStore } from "pinia";
import { ref } from "vue";
import * as api from "../api/client";
import { useToastStore } from "./toast";

export const useSettingsStore = defineStore("settings", () => {
  const llm = ref<api.LlmSettings | null>(null);
  const loading = ref(false);
  const saving = ref(false);

  async function load(): Promise<api.LlmSettings> {
    loading.value = true;
    try {
      llm.value = await api.getLlmSettings();
      return llm.value;
    } finally {
      loading.value = false;
    }
  }

  async function save(body: {
    provider: api.LlmSettings["provider"];
    base_url: string;
    model: string;
    api_key?: string;
  }): Promise<void> {
    saving.value = true;
    try {
      llm.value = await api.saveLlmSettings(body);
      useToastStore().push("success", "配置已保存");
    } finally {
      saving.value = false;
    }
  }

  async function test(): Promise<api.LlmTestResult> {
    return api.testLlmSettings();
  }

  return { llm, loading, saving, load, save, test };
});
```

- [ ] **Step 4: 新增路由与主题样式**

`frontend/src/router.ts`：

```ts
import { createRouter, createWebHistory } from "vue-router";
import AuthLayout from "./layouts/AuthLayout.vue";
import MainLayout from "./layouts/MainLayout.vue";
import LlmSettingsPage from "./views/LlmSettingsPage.vue";
import LoginPage from "./views/LoginPage.vue";
import ProfilePage from "./views/ProfilePage.vue";
import WorkspaceView from "./views/WorkspaceView.vue";
import { useAuthStore } from "./stores/auth";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/login",
      component: AuthLayout,
      children: [{ path: "", name: "login", component: LoginPage, meta: { public: true } }],
    },
    {
      path: "/",
      component: MainLayout,
      children: [
        { path: "", name: "workspace", component: WorkspaceView },
        { path: "settings/api", name: "settings-api", component: LlmSettingsPage },
        { path: "settings/profile", name: "settings-profile", component: ProfilePage },
      ],
    },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});

router.beforeEach(async (to) => {
  const auth = useAuthStore();
  if (!auth.loaded) await auth.fetchMe();
  if (!to.meta.public && !auth.user) {
    return { name: "login", query: to.fullPath === "/" ? {} : { redirect: to.fullPath } };
  }
  if (to.meta.public && auth.user) return { name: "workspace" };
  return true;
});
```

`frontend/src/styles/theme.css`（变量与基础类；深色变量挂在 `html[data-theme="dark"]`）：

```css
:root {
  --bg: #f8fafc;
  --surface: #ffffff;
  --surface-alt: #f1f5f9;
  --text: #0f172a;
  --muted: #64748b;
  --border: #e2e8f0;
  --primary: #2563eb;
  --primary-contrast: #ffffff;
  --primary-weak: #eff6ff;
  --danger: #b91c1c;
  --success: #15803d;
  --shadow: 0 12px 32px rgba(15, 23, 42, 0.08);
}

html[data-theme="dark"] {
  --bg: #0b1220;
  --surface: #151e2e;
  --surface-alt: #1c2739;
  --text: #e2e8f0;
  --muted: #94a3b8;
  --border: #2b3a4f;
  --primary: #60a5fa;
  --primary-contrast: #0b1220;
  --primary-weak: #1e3a5f;
  --danger: #f87171;
  --success: #4ade80;
  --shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}

.card {
  padding: 20px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
}

.btn {
  padding: 8px 16px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  cursor: pointer;
}

.btn:disabled { cursor: not-allowed; opacity: 0.55; }

.btn-primary {
  border-color: var(--primary);
  background: var(--primary);
  color: var(--primary-contrast);
}

.field { display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: var(--muted); }

.input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
}

.form-error { margin: 0; color: var(--danger); font-size: 13px; }
.hint { color: var(--muted); font-size: 12px; }
```

- [ ] **Step 5: 迁移业务页并改造入口**

把旧 `App.vue` 的 `<main class="app">` 整段（标题 + tabs + 5 个视图）迁到 `frontend/src/views/WorkspaceView.vue`，样式改用变量（`.tabs button` 的 `background` → `var(--surface)`、`border` → `var(--border)`、active 色 → `var(--primary)`），标题保留「智能排班 Agent」。

`frontend/src/App.vue` 改为：

```vue
<script setup lang="ts">
import ToastHost from "./components/ToastHost.vue";
</script>

<template>
  <router-view />
  <ToastHost />
</template>
```

`frontend/src/main.ts` 改为：

```ts
import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import { onUnauthorized } from "./api/client";
import { router } from "./router";
import { useAuthStore } from "./stores/auth";
import "./styles/theme.css";

const pinia = createPinia();
const app = createApp(App);
app.use(pinia).use(router);

onUnauthorized(() => {
  useAuthStore(pinia).clear();
  const current = router.currentRoute.value;
  if (current.name !== "login") {
    void router.replace({ name: "login", query: { redirect: current.fullPath } });
  }
});

app.mount("#app");
```

> `ToastHost.vue`、layouts 与三个页面在 Task 8 创建；本任务结束时 `npm run build` 会因缺少这些文件失败，因此本任务只做类型检查级别的自检：`npm run test:unit` 通过即可，build 与浏览器验证放在 Task 8 之后。

- [ ] **Step 6: 运行单元测试**

Run: `cd frontend; npm run test:unit`
Expected: 现有 utils 测试全部通过。

- [ ] **Step 7: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/src
git commit -m "feat: add router, auth-aware client, stores and theme foundation"
```

---

### Task 8: 登录页、配置页、个人中心与布局

**Files:**
- Create: `frontend/src/layouts/AuthLayout.vue`
- Create: `frontend/src/layouts/MainLayout.vue`
- Create: `frontend/src/components/ToastHost.vue`
- Create: `frontend/src/views/LoginPage.vue`
- Create: `frontend/src/views/LlmSettingsPage.vue`
- Create: `frontend/src/views/ProfilePage.vue`

**Interfaces:**
- Consumes: Task 7 的 router/stores/client。

- [ ] **Step 1: 新增布局与 Toast**

`layouts/AuthLayout.vue`：

```vue
<template>
  <div class="auth-shell">
    <div class="auth-brand">
      <div class="logo">SSA</div>
      <h1>智能排班 Agent</h1>
      <p class="hint">约束驱动、可审核、可追溯的企业排班工作台</p>
    </div>
    <div class="auth-card card"><router-view /></div>
  </div>
</template>

<style scoped>
.auth-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 24px;
  padding: 24px;
}
.auth-brand { text-align: center; }
.auth-brand h1 { margin: 8px 0 4px; font-size: 22px; }
.logo {
  width: 44px;
  height: 44px;
  margin: 0 auto;
  display: grid;
  place-items: center;
  border-radius: 12px;
  background: var(--primary);
  color: var(--primary-contrast);
  font-weight: 700;
  letter-spacing: 1px;
}
.auth-card { width: 100%; max-width: 360px; box-shadow: var(--shadow); }
</style>
```

`layouts/MainLayout.vue`：

```vue
<script setup lang="ts">
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { useThemeStore } from "../stores/theme";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const theme = useThemeStore();

async function onLogout(): Promise<void> {
  await auth.logout();
  await router.replace({ name: "login" });
}
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <router-link class="brand" to="/">智能排班</router-link>
      <nav class="nav">
        <router-link to="/" class="nav-item" :class="{ active: route.name === 'workspace' }">
          工作台
        </router-link>
        <router-link
          to="/settings/api"
          class="nav-item"
          :class="{ active: route.name === 'settings-api' }"
        >
          API 配置
        </router-link>
        <router-link
          to="/settings/profile"
          class="nav-item"
          :class="{ active: route.name === 'settings-profile' }"
        >
          个人中心
        </router-link>
      </nav>
      <div class="tools">
        <button type="button" class="btn" @click="theme.cycle()">主题：{{ theme.label }}</button>
        <span class="user">{{ auth.user?.username }}</span>
        <button type="button" class="btn" @click="onLogout">退出</button>
      </div>
    </header>
    <main class="content"><router-view /></main>
  </div>
</template>

<style scoped>
.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 10px 24px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
}
.brand { font-weight: 700; color: var(--text); text-decoration: none; }
.nav { display: flex; gap: 4px; flex: 1; }
.nav-item {
  padding: 6px 12px;
  border-radius: 8px;
  color: var(--muted);
  text-decoration: none;
  font-size: 14px;
}
.nav-item.active { background: var(--primary-weak); color: var(--primary); }
.tools { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.user { color: var(--muted); }
.content { max-width: 1200px; margin: 0 auto; padding: 20px 24px 40px; }
@media (max-width: 720px) {
  .topbar { flex-wrap: wrap; padding: 10px 16px; }
  .nav { order: 3; width: 100%; overflow-x: auto; }
  .content { padding: 16px; }
}
</style>
```

`components/ToastHost.vue`：

```vue
<script setup lang="ts">
import { useToastStore } from "../stores/toast";

const toast = useToastStore();
</script>

<template>
  <div class="toast-host">
    <div v-for="item in toast.items" :key="item.id" class="toast" :class="item.type">
      <span>{{ item.message }}</span>
      <button type="button" @click="toast.dismiss(item.id)">×</button>
    </div>
  </div>
</template>

<style scoped>
.toast-host {
  position: fixed;
  top: 16px;
  right: 16px;
  z-index: 100;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.toast {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 220px;
  max-width: 360px;
  padding: 10px 14px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--muted);
  border-radius: 8px;
  background: var(--surface);
  box-shadow: var(--shadow);
  font-size: 13px;
}
.toast.success { border-left-color: var(--success); }
.toast.error { border-left-color: var(--danger); }
.toast button {
  margin-left: auto;
  border: none;
  background: none;
  color: var(--muted);
  cursor: pointer;
  font-size: 16px;
}
</style>
```

- [ ] **Step 2: 登录页** `views/LoginPage.vue`

```vue
<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const username = ref("");
const password = ref("");
const error = ref("");
const submitting = ref(false);

async function onSubmit(): Promise<void> {
  if (!username.value.trim() || !password.value) return;
  submitting.value = true;
  error.value = "";
  try {
    await auth.login(username.value.trim(), password.value);
    const redirect = typeof route.query.redirect === "string" ? route.query.redirect : "/";
    await router.replace(redirect);
  } catch (e) {
    error.value = e instanceof Error ? e.message : "登录失败";
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <form class="login-form" @submit.prevent="onSubmit">
    <h2>登录</h2>
    <label class="field">
      账号
      <input v-model="username" class="input" autocomplete="username" placeholder="admin" />
    </label>
    <label class="field">
      密码
      <input
        v-model="password"
        class="input"
        type="password"
        autocomplete="current-password"
        placeholder="请输入密码"
      />
    </label>
    <p v-if="error" class="form-error">{{ error }}</p>
    <button class="btn btn-primary" type="submit" :disabled="submitting || !username || !password">
      {{ submitting ? "登录中…" : "登录" }}
    </button>
    <p class="hint">首次登录请使用管理员账号，并在「个人中心」修改初始密码。</p>
  </form>
</template>

<style scoped>
.login-form { display: flex; flex-direction: column; gap: 14px; }
.login-form h2 { margin: 0; font-size: 18px; }
</style>
```

- [ ] **Step 3: LLM 配置页** `views/LlmSettingsPage.vue`

```vue
<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { useSettingsStore } from "../stores/settings";
import { useToastStore } from "../stores/toast";

const store = useSettingsStore();
const toast = useToastStore();
const form = reactive({
  provider: "mock" as "mock" | "dashscope" | "openai",
  base_url: "",
  model: "",
  api_key: "",
});
const masked = ref("");
const updatedAt = ref<string | null>(null);
const testing = ref(false);
const testResult = ref<{ ok: boolean; message: string } | null>(null);
const error = ref("");

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

onMounted(async () => {
  try {
    const data = await store.load();
    form.provider = data.provider;
    form.base_url = data.base_url;
    form.model = data.model;
    masked.value = data.api_key_masked;
    updatedAt.value = data.updated_at;
  } catch (e) {
    error.value = message(e);
  }
});

async function onSave(): Promise<void> {
  error.value = "";
  try {
    await store.save({
      provider: form.provider,
      base_url: form.base_url.trim(),
      model: form.model.trim(),
      api_key: form.api_key.trim() || undefined,
    });
    const saved = store.llm;
    if (saved) {
      masked.value = saved.api_key_masked;
      updatedAt.value = saved.updated_at;
    }
    form.api_key = "";
  } catch (e) {
    error.value = message(e);
    toast.push("error", error.value);
  }
}

async function onTest(): Promise<void> {
  testing.value = true;
  testResult.value = null;
  try {
    testResult.value = await store.test();
    toast.push(
      testResult.value.ok ? "success" : "error",
      `${testResult.value.message}（${testResult.value.latency_ms} ms）`,
    );
  } catch (e) {
    toast.push("error", message(e));
  } finally {
    testing.value = false;
  }
}
</script>

<template>
  <section class="settings card">
    <header>
      <h2>模型接入配置</h2>
      <p class="hint">配置全局生效；新排班会话会自动使用最新配置，无需重启服务。</p>
    </header>

    <label class="field">
      接入方式
      <select v-model="form.provider" class="input">
        <option value="mock">mock（离线，不调用外部模型）</option>
        <option value="dashscope">DashScope（OpenAI 兼容）</option>
        <option value="openai">OpenAI 兼容端点</option>
      </select>
    </label>

    <label class="field">
      Base URL
      <input v-model="form.base_url" class="input" placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1" />
    </label>

    <label class="field">
      模型名称
      <input v-model="form.model" class="input" placeholder="qwen3.7-flash" />
    </label>

    <label class="field">
      API Key
      <input
        v-model="form.api_key"
        class="input"
        type="password"
        autocomplete="off"
        :placeholder="masked ? `已保存：${masked}（留空则不修改）` : '未保存'"
      />
      <span class="hint">Key 以加密形式存储，接口只返回脱敏值。</span>
    </label>

    <p v-if="updatedAt" class="hint">最近保存：{{ new Date(updatedAt).toLocaleString() }}</p>
    <p v-if="error" class="form-error">{{ error }}</p>
    <p v-if="testResult" class="hint">
      连通性：{{ testResult.ok ? "正常" : "失败" }} · {{ testResult.message }}
    </p>

    <div class="actions">
      <button type="button" class="btn btn-primary" :disabled="store.saving" @click="onSave">
        {{ store.saving ? "保存中…" : "保存配置" }}
      </button>
      <button type="button" class="btn" :disabled="testing" @click="onTest">
        {{ testing ? "测试中…" : "测试连接" }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.settings { display: flex; flex-direction: column; gap: 14px; max-width: 640px; }
.settings h2 { margin: 0 0 4px; font-size: 18px; }
.actions { display: flex; gap: 8px; }
</style>
```

- [ ] **Step 4: 个人中心** `views/ProfilePage.vue`

```vue
<script setup lang="ts">
import { reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { useToastStore } from "../stores/toast";

const auth = useAuthStore();
const toast = useToastStore();
const router = useRouter();
const form = reactive({ old_password: "", new_password: "", confirm: "" });
const error = ref("");
const saving = ref(false);

async function onChangePassword(): Promise<void> {
  error.value = "";
  if (form.new_password.length < 8) {
    error.value = "新密码至少 8 位";
    return;
  }
  if (form.new_password !== form.confirm) {
    error.value = "两次输入的新密码不一致";
    return;
  }
  saving.value = true;
  try {
    await auth.changePassword(form.old_password, form.new_password);
    toast.push("success", "密码已更新，其他设备的登录已失效");
    form.old_password = "";
    form.new_password = "";
    form.confirm = "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : "修改失败";
  } finally {
    saving.value = false;
  }
}

async function onLogout(): Promise<void> {
  await auth.logout();
  await router.replace({ name: "login" });
}
</script>

<template>
  <div class="profile">
    <section class="card">
      <h2>账号信息</h2>
      <dl>
        <dt>用户名</dt>
        <dd>{{ auth.user?.username }}</dd>
        <dt>创建时间</dt>
        <dd>{{ auth.user?.created_at ? new Date(auth.user.created_at).toLocaleString() : "—" }}</dd>
        <dt>上次登录</dt>
        <dd>{{ auth.user?.last_login_at ? new Date(auth.user.last_login_at).toLocaleString() : "—" }}</dd>
      </dl>
      <button type="button" class="btn" @click="onLogout">退出登录</button>
    </section>

    <section class="card">
      <h2>修改密码</h2>
      <form class="password-form" @submit.prevent="onChangePassword">
        <label class="field">
          当前密码
          <input v-model="form.old_password" class="input" type="password" autocomplete="current-password" />
        </label>
        <label class="field">
          新密码
          <input v-model="form.new_password" class="input" type="password" autocomplete="new-password" />
        </label>
        <label class="field">
          确认新密码
          <input v-model="form.confirm" class="input" type="password" autocomplete="new-password" />
        </label>
        <p v-if="error" class="form-error">{{ error }}</p>
        <button class="btn btn-primary" type="submit" :disabled="saving">
          {{ saving ? "提交中…" : "更新密码" }}
        </button>
      </form>
    </section>
  </div>
</template>

<style scoped>
.profile { display: grid; gap: 16px; max-width: 720px; }
h2 { margin: 0 0 12px; font-size: 18px; }
dl { display: grid; grid-template-columns: 96px 1fr; gap: 8px; margin: 0 0 16px; font-size: 14px; }
dt { color: var(--muted); }
dd { margin: 0; }
.password-form { display: flex; flex-direction: column; gap: 12px; }
</style>
```

- [ ] **Step 5: 构建并修复类型错误**

Run: `cd frontend; npm run build`
Expected: `vue-tsc` 与 `vite build` 均成功。

- [ ] **Step 6: Commit**

```bash
git add frontend/src/layouts frontend/src/components/ToastHost.vue frontend/src/views
git commit -m "feat: add login, llm settings and profile pages with layouts"
```

---

### Task 9: 既有视图深浅色适配

**Files:**
- Modify: `frontend/src/views/ScheduleView.vue`、`GanttView.vue`、`ConstraintsView.vue`、`CompareView.vue`、`AuditView.vue`
- Modify: `frontend/src/components/ScheduleGrid.vue`、`ReviewBar.vue`、`GanttChart.vue`

**Interfaces:** 无新增导出；仅把硬编码颜色替换为 `theme.css` 变量。

- [ ] **Step 1: 按文件替换颜色字面量**

统一规则（只替换 `<style>` 内）：

- `background: #fff` / `background: #ffffff` → `background: var(--surface)`
- `background: #f8fafc` → `background: var(--surface-alt)`
- `border: 1px solid #e5e7eb` 与 `#d1d5db` → `border: 1px solid var(--border)`
- `color: #0f172a` → `color: var(--text)`
- `color: #475569` / `#64748b` / `#6b7280` → `color: var(--muted)`
- `border-color: #2563eb` / `color: #2563eb` → `var(--primary)`
- 语义红/绿/黄（`#b91c1c`、`#b45309`、`#15803d`、`#fca5a5`、`#fee2e2`、`#fef3c7`）保持不变。

`GanttChart.vue` 的 `svg { background: #fff; border: 1px solid #e5e7eb; }` 同样替换为 `var(--surface)` / `var(--border)`；`AuditView.vue` 的 `.changes` 深色代码块保持 `#0f172a/#e2e8f0` 不动。

- [ ] **Step 2: 构建确认**

Run: `cd frontend; npm run build`
Expected: 成功。

- [ ] **Step 3: Commit**

```bash
git add frontend/src/views frontend/src/components
git commit -m "style: use theme variables across existing views for dark mode"
```

---

### Task 10: 全链路验证

**Files:** 无（只运行命令与浏览器验证）

- [ ] **Step 1: 后端全量测试**

Run: `python -m pytest -q`
Expected: 全部通过（含新增 3 个测试文件）。

- [ ] **Step 2: 静态检查**

Run: `python -m ruff check common constraints solver data_service evalsvc orchestrator scripts`
Expected: 无告警。

- [ ] **Step 3: 前端构建与单测**

Run: `cd frontend; npm run test:unit; npm run build`
Expected: 全部成功。

- [ ] **Step 4: 容器重建**

Run: `docker compose up -d --build`
Expected: 7 个容器启动；`docker compose ps` 中 orchestrator/frontend 为 healthy。

- [ ] **Step 5: 浏览器验收（http://localhost:8080）**

依次确认：

1. 访问 `/` 未登录被重定向到 `/login`。
2. 用 `SSA_ADMIN_USERNAME/SSA_ADMIN_PASSWORD` 登录后回到 `/`。
3. 刷新页面仍保持登录。
4. `/settings/api` 显示脱敏 Key；保存 mock 配置成功；「测试连接」返回 ok。
5. 切到深色模式后刷新仍为深色。
6. `/settings/profile` 修改密码成功后，用新密码重新登录。
7. 退出登录后访问 `/settings/api` 被重定向登录页。

- [ ] **Step 6: 修正发现的问题并提交**

发现问题按最小改动修复、补测试；全部通过后：

```bash
git add -A
git commit -m "test: verify auth and settings flows end to end"
```
