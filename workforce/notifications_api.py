from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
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
    unread = await session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == identity.user_id, Notification.read_at.is_(None))
    )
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
        "unread": int(unread or 0),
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
