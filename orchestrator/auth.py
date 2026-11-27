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
        "is_admin": user.username == get_settings().admin_username,
        "must_change_password": bool(user.must_change_password),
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
    allowed = {"/v1/auth/me", "/v1/auth/password", "/v1/auth/logout"}
    if user.must_change_password and request.url.path not in allowed:
        raise HTTPException(status_code=403, detail="password_change_required")
    return user


async def require_admin(user: Annotated[User, Depends(current_user)]) -> User:
    if user.username != get_settings().admin_username:
        raise HTTPException(status_code=403, detail="admin_required")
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
    user.must_change_password = False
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
            must_change_password=False,
        )
    )
    await session.commit()
    logger.warning("admin initialized username=%s, please change password", cfg.admin_username)
