from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.auth import Identity, get_identity
from workforce.db import get_session
from workforce.models import Confirmation, Publication, Team, TeamManager

router = APIRouter(prefix="/workforce/api", tags=["workforce-operations"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _publication_payload(row: Publication | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "version": row.version,
        "period_start": row.period_start.isoformat(),
        "days": row.days,
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


@router.get("/operations/summary")
async def operations_summary(session: SessionDep, identity: IdentityDep) -> dict:
    if identity.is_admin:
        teams = (
            await session.scalars(
                select(Team).where(Team.active.is_(True)).order_by(Team.name)
            )
        ).all()
    else:
        managed_ids = (
            await session.scalars(
                select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
            )
        ).all()
        if not managed_ids:
            raise HTTPException(status_code=403, detail="forbidden")
        teams = (
            await session.scalars(
                select(Team)
                .where(Team.id.in_(managed_ids), Team.active.is_(True))
                .order_by(Team.name)
            )
        ).all()

    items: list[dict] = []
    for team in teams:
        publication = await session.scalar(
            select(Publication)
            .where(Publication.team_id == team.id, Publication.status == "published")
            .order_by(Publication.published_at.desc(), Publication.version.desc())
            .limit(1)
        )
        counts = {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}
        if publication is not None:
            rows = (
                await session.execute(
                    select(Confirmation.status, func.count())
                    .where(Confirmation.publication_id == publication.id)
                    .group_by(Confirmation.status)
                )
            ).all()
            total = 0
            for status, count in rows:
                if status in counts:
                    counts[status] = int(count)
                    total += int(count)
            counts["total"] = total
        items.append(
            {
                "team_id": team.id,
                "team_name": team.name,
                "publication": _publication_payload(publication),
                "counts": counts,
            }
        )

    items.sort(
        key=lambda item: (
            -(item["counts"]["pending"] + item["counts"]["declined"]),
            item["team_name"],
        )
    )
    return {"items": items}
