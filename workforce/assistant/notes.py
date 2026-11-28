from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import ShiftNote

router = APIRouter(prefix="/workforce/api/assistant", tags=["workforce-assistant"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class NoteIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    kind: Literal["handover", "brief"]
    note_date: date
    shift_id: str | None = Field(default=None, max_length=40)
    content: dict
    status: Literal["draft", "final"] = "final"


def _payload(row: ShiftNote) -> dict:
    return {
        "id": row.id,
        "team_id": row.team_id,
        "kind": row.kind,
        "note_date": row.note_date.isoformat(),
        "shift_id": row.shift_id,
        "content": row.content,
        "status": row.status,
        "author_user_id": row.author_user_id,
        "created_at": row.created_at.isoformat(),
    }


@router.post("/notes", status_code=201)
async def create_note(body: NoteIn, session: SessionDep, identity: IdentityDep) -> dict:
    await require_team_manager(session, identity, body.team_id)
    row = ShiftNote(
        id=new_id("snt_"),
        team_id=body.team_id,
        kind=body.kind,
        note_date=body.note_date,
        shift_id=body.shift_id,
        author_user_id=identity.user_id,
        content=body.content,
        status=body.status,
    )
    session.add(row)
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="assistant.note_saved",
        entity="shift_note",
        entity_id=row.id,
        detail={"team_id": body.team_id, "kind": body.kind, "date": body.note_date.isoformat()},
    )
    await session.commit()
    return _payload(row)


@router.get("/notes")
async def list_notes(
    team_id: str, session: SessionDep, identity: IdentityDep, kind: str | None = None
) -> dict:
    await require_team_manager(session, identity, team_id)
    query = select(ShiftNote).where(ShiftNote.team_id == team_id)
    if kind is not None:
        if kind not in ("handover", "brief"):
            raise HTTPException(status_code=422, detail="invalid_kind")
        query = query.where(ShiftNote.kind == kind)
    rows = (await session.scalars(query.order_by(ShiftNote.created_at.desc()))).all()
    return {"items": [_payload(row) for row in rows]}
