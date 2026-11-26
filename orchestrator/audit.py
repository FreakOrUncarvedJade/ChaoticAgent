from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import NotFoundError
from common.ids import new_id
from common.models import ArtifactVersion, ReviewEvent


class AuditRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def publish(
        self,
        session_id: str,
        problem: dict,
        solution: dict,
        explanation: dict,
        actor: str,
        prompt_version: str | None = None,
    ) -> int:
        current = await self.session.scalar(
            select(func.max(ArtifactVersion.version)).where(
                ArtifactVersion.session_id == session_id, ArtifactVersion.kind == "schedule"
            )
        )
        version = int(current or 0) + 1
        self.session.add(
            ArtifactVersion(
                id=new_id("ver"),
                session_id=session_id,
                version=version,
                kind="schedule",
                payload={
                    "problem": problem,
                    "solution": solution,
                    "explanation": explanation,
                    "prompt_version": prompt_version,
                },
                actor=actor,
            )
        )
        await self.session.commit()
        return version

    async def record_review(
        self,
        session_id: str,
        gate: str,
        decision: str,
        comment: str | None,
        actor: str,
        review_id: str,
    ) -> bool:
        existing = await self.session.get(ReviewEvent, review_id)
        if existing is not None:
            return False
        self.session.add(
            ReviewEvent(
                id=review_id,
                session_id=session_id,
                gate=gate,
                decision=decision,
                comment=comment,
                actor=actor,
            )
        )
        await self.session.commit()
        return True

    async def list_versions(self, session_id: str) -> list[dict]:
        rows = await self.session.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.session_id == session_id)
            .order_by(ArtifactVersion.version)
        )
        return [
            {"version": r.version, "kind": r.kind, "actor": r.actor, "created_at": r.created_at.isoformat()}
            for r in rows
        ]

    async def get_version(self, session_id: str, version: int) -> dict:
        row = await self.session.scalar(
            select(ArtifactVersion).where(
                ArtifactVersion.session_id == session_id, ArtifactVersion.version == version
            )
        )
        if row is None:
            raise NotFoundError("版本不存在", details={"session_id": session_id, "version": version})
        return row.payload

    async def diff_versions(self, session_id: str, a: int, b: int) -> dict:
        pa, pb = await self.get_version(session_id, a), await self.get_version(session_id, b)
        changed = {
            key: {"from": pa.get(key), "to": pb.get(key)}
            for key in set(pa) | set(pb)
            if pa.get(key) != pb.get(key)
        }
        return {"from": a, "to": b, "changed_keys": sorted(changed), "changes": changed}


class AuditAdapter:
    """每次调用新开一个 session，避免长生命周期 session 在 worker 中失效。"""

    async def publish(self, **kwargs):
        from common.db import get_session

        async for session in get_session():
            version = await AuditRepo(session).publish(**kwargs)
            # 只有真正发布（审核通过后）才推进计划周期，供下一周期自动取累积公平历史
            from orchestrator.periods import advance_after_publish

            await advance_after_publish(
                session,
                kwargs["session_id"],
                kwargs["problem"],
                kwargs["solution"],
                version,
            )
            return version

    async def record_review(self, **kwargs) -> bool:
        from common.db import get_session

        async for session in get_session():
            return await AuditRepo(session).record_review(**kwargs)
        return False
