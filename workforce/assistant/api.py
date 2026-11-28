import time
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.assistant import scenes
from workforce.assistant.clients import KbClient, LlmGateway
from workforce.assistant.loop import run_turn
from workforce.assistant.tools import ToolContext
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.config import get_workforce_settings
from workforce.db import get_session
from workforce.models import Team

router = APIRouter(prefix="/workforce/api/assistant", tags=["workforce-assistant"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

_LIMIT = 20
_WINDOW_S = 60.0
_attempts: dict[str, list[float]] = {}


def reset_rate_limit() -> None:
    _attempts.clear()


def _check_rate_limit(user_id: str) -> None:
    now = time.monotonic()
    stamps = [stamp for stamp in _attempts.get(user_id, []) if now - stamp < _WINDOW_S]
    if len(stamps) >= _LIMIT:
        raise HTTPException(status_code=429, detail="assistant_rate_limited")
    stamps.append(now)
    _attempts[user_id] = stamps


def build_gateway() -> LlmGateway:
    settings = get_workforce_settings()
    return LlmGateway(settings.orchestrator_url, settings.service_token)


def build_kb() -> KbClient | None:
    settings = get_workforce_settings()
    if not settings.kb_url:
        return None
    return KbClient(settings.kb_url, settings.service_token)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)
    team_id: str = Field(min_length=1, max_length=40)


@router.post("/chat")
async def chat(body: ChatIn, session: SessionDep, identity: IdentityDep) -> dict:
    _check_rate_limit(identity.user_id)
    await require_team_manager(session, identity, body.team_id)
    team = await session.get(Team, body.team_id)
    team_name = (team.name if team is not None else "") or ""
    # The manager lookup autobegins a read transaction; close it before the LLM turn
    # so the connection is not held "idle in transaction" across gateway calls.
    await session.commit()
    ctx = ToolContext(session=session, identity=identity, kb=build_kb())
    result = await run_turn(
        [message.model_dump() for message in body.messages],
        ctx,
        build_gateway(),
        team_id=body.team_id,
        team_name=team_name,
    )
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="assistant.turn",
        entity="team",
        entity_id=body.team_id,
        detail={
            "purpose": "supervisor_turn",
            "tools": [trace["name"] for trace in result["tool_calls"]],
            "model": result["model"],
            "prompt_version": result["prompt_version"],
            "latency_ms": result["latency_ms"],
            "citations": [item["chunk_id"] for item in result["citations"]],
            "citations_valid": result["citations_valid"],
        },
    )
    await session.commit()
    return result


class BriefIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    date: date


class HandoverIn(BriefIn):
    shift_id: str | None = Field(default=None, max_length=40)
    free_text: str = Field(default="", max_length=4000)


class NoticeIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    tone: str = Field(default="concise", max_length=20)


@router.post("/brief")
async def generate_brief(body: BriefIn, session: SessionDep, identity: IdentityDep) -> dict:
    _check_rate_limit(identity.user_id)
    await require_team_manager(session, identity, body.team_id)
    await session.commit()
    return await scenes.brief(session, identity, body.team_id, body.date, build_gateway())


@router.post("/handover/draft")
async def generate_handover(body: HandoverIn, session: SessionDep, identity: IdentityDep) -> dict:
    _check_rate_limit(identity.user_id)
    await require_team_manager(session, identity, body.team_id)
    await session.commit()
    return await scenes.handover(
        session,
        identity,
        body.team_id,
        body.date,
        body.shift_id,
        body.free_text,
        build_gateway(),
    )


@router.post("/notice/draft")
async def generate_notice(body: NoticeIn, session: SessionDep, identity: IdentityDep) -> dict:
    _check_rate_limit(identity.user_id)
    await require_team_manager(session, identity, body.team_id)
    await session.commit()
    return await scenes.notice(
        session, identity, body.team_id, body.tone, build_gateway()
    )
