from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import AssistantUpstreamError
from workforce.assistant.tools import _latest_publication, _ops_summary
from workforce.auth import Identity
from workforce.models import Confirmation, Employee


def _validate_citations(output: dict, *, keeps_citations: bool = False) -> tuple[dict, bool]:
    # Scene cards never call the KB, so no chunk id is legitimately citable in this turn.
    cited = list(output.get("citation_ids") or [])
    hits: frozenset[str] = frozenset()
    kept = [chunk_id for chunk_id in cited if chunk_id in hits]
    validated = {key: value for key, value in output.items() if key != "citation_ids"}
    if keeps_citations:
        # Only DailyBrief declares ``citation_ids``; HandoverNote/NoticeDraft must not gain it.
        validated["citation_ids"] = kept
    return validated, not cited


async def collect_facts(
    session: AsyncSession, identity: Identity, team_id: str
) -> dict:
    summary = await _ops_summary(session, identity)
    # ``_ops_summary`` covers every managed team; a per-team scene must not leak
    # another store's numbers into this brief/handover.
    ops = dict(summary.data)
    items = ops.get("items")
    if isinstance(items, list):
        ops["items"] = [item for item in items if item.get("team_id") == team_id]
    publication = await _latest_publication(session, team_id)
    pending: list[dict] = []
    if publication is not None:
        rows = (
            await session.scalars(
                select(Confirmation).where(
                    Confirmation.publication_id == publication.id,
                    Confirmation.status == "pending",
                )
            )
        ).all()
        pending = [
            {"employee_id": row.employee_id, "status": row.status} for row in rows
        ]
    return {
        "ops": ops,
        "publication_id": publication.id if publication else None,
        "pending": pending,
    }


async def brief(
    session: AsyncSession, identity: Identity, team_id: str, day: date, gateway
) -> dict:
    facts = await collect_facts(session, identity, team_id)
    # Facts are read-only; release the read transaction so PostgreSQL does not hold
    # the connection "idle in transaction" across the gateway call.
    await session.commit()
    try:
        output = (
            await gateway.complete(
                "supervisor_brief", {"facts": facts, "date": day.isoformat()}
            )
        )["output"]
        narrative, citations_valid = _validate_citations(output, keeps_citations=True)
        degraded = False
    except AssistantUpstreamError:
        narrative = {
            "title": f"{day.isoformat()} 今日简报",
            "summary": f"未确认 {len(facts['pending'])} 人。",
            "highlights": [],
            "risks": [f"未确认 {len(facts['pending'])} 人"] if facts["pending"] else [],
            "actions": ["查看未确认名单并提醒"] if facts["pending"] else [],
            "citation_ids": [],
        }
        citations_valid = True
        degraded = True
    return {
        "facts": facts,
        "narrative": narrative,
        "degraded": degraded,
        "citations_valid": citations_valid,
    }


async def handover(
    session: AsyncSession,
    identity: Identity,
    team_id: str,
    day: date,
    shift_id: str | None,
    free_text: str,
    gateway,
) -> dict:
    facts = await collect_facts(session, identity, team_id)
    # See ``brief``: close the read transaction before the LLM call.
    await session.commit()
    try:
        output = (
            await gateway.complete(
                "supervisor_handover",
                {
                    "facts": facts,
                    "free_text": free_text,
                    "date": day.isoformat(),
                    "shift_id": shift_id,
                },
            )
        )["output"]
        content, citations_valid = _validate_citations(output)
        degraded = False
    except AssistantUpstreamError:
        content = {
            "summary": free_text[:200] or "无",
            "key_events": [],
            "pending_items": [],
            "next_shift_notes": [],
            "checklist": [],
        }
        citations_valid = True
        degraded = True
    return {
        "content": content,
        "facts": facts,
        "degraded": degraded,
        "citations_valid": citations_valid,
    }


async def notice(
    session: AsyncSession, identity: Identity, team_id: str, tone: str, gateway
) -> dict:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return {
            "title": "请确认班表",
            "body": "当前没有已发布班表。",
            "recipients": [],
            "degraded": False,
            "citations_valid": True,
        }
    rows = (
        await session.scalars(
            select(Confirmation).where(
                Confirmation.publication_id == publication.id,
                Confirmation.status == "pending",
            )
        )
    ).all()
    employee_ids = {row.employee_id for row in rows}
    employees = (
        await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
    ).all()
    recipients = [
        {"employee_id": row.id, "display_name": row.display_name} for row in employees
    ]
    publication_id = publication.id
    # See ``brief``: close the read transaction before the LLM call.
    await session.commit()
    try:
        output = (
            await gateway.complete(
                "supervisor_notice",
                {
                    "recipients": recipients,
                    "facts": {"publication_id": publication_id},
                    "tone": tone,
                },
            )
        )["output"]
        draft, citations_valid = _validate_citations(output)
        degraded = False
    except AssistantUpstreamError:
        draft = {"title": "请确认班表", "body": "请尽快确认本期班表。"}
        citations_valid = True
        degraded = True
    return {
        "title": draft["title"],
        "body": draft["body"],
        "recipients": recipients,
        "degraded": degraded,
        "citations_valid": citations_valid,
    }
