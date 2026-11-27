from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.models import AuditLog


def record_audit(
    session: AsyncSession,
    *,
    actor_user_id: str,
    action: str,
    entity: str,
    entity_id: str,
    detail: dict | None = None,
) -> None:
    """Queue an audit row on the caller's transaction; the caller commits."""
    session.add(
        AuditLog(
            id=new_id("aud_"),
            actor_user_id=actor_user_id or "system",
            action=action,
            entity=entity,
            entity_id=entity_id,
            detail=detail or {},
        )
    )
