import hmac
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.errors import SsaError
from common.ids import new_id
from common.models import User
from common.security import hash_password

router = APIRouter(prefix="/v1/internal", tags=["internal"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class ServiceTokenNotConfigured(SsaError):
    """未配置服务令牌：内部接口一律拒绝，避免无鉴权开放。"""

    code, http_status = "service_token_not_configured", 503


class ServiceTokenInvalid(SsaError):
    code, http_status = "service_token_invalid", 401


class UsernameExistsError(SsaError):
    code, http_status = "username_exists", 409


class CreateUserIn(BaseModel):
    # 与 workforce 的 employee_no 规则保持一致，避免合法工号在开通账号时变成 502。
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")


async def require_service_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_settings().service_token
    if not expected:
        raise ServiceTokenNotConfigured("服务令牌未配置，内部接口不可用")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise ServiceTokenInvalid("服务令牌无效")


@router.post("/users", status_code=201, dependencies=[Depends(require_service_token)])
async def create_user(body: CreateUserIn, session: SessionDep) -> dict:
    exists = await session.scalar(select(User).where(User.username == body.username))
    if exists is not None:
        raise UsernameExistsError("用户名已存在", details={"username": body.username})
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
