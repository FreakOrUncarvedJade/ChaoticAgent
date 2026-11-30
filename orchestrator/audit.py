from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import NotFoundError
from common.ids import new_id
from common.models import ArtifactVersion, AutoScheduleRun, ReviewEvent, SchedulePeriod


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


class AuditDashboardRepo:
    """跨会话审计概览：供管理员审计看板展示最近发布、审核与自动排班记录。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _count(self, stmt) -> int:
        return int(await self.session.scalar(stmt) or 0)

    async def overview(self, limit: int = 20) -> dict:
        limit = max(1, min(limit, 100))
        versions = (
            await self.session.scalars(
                select(ArtifactVersion)
                .order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id.desc())
                .limit(limit)
            )
        ).all()
        reviews = (
            await self.session.scalars(
                select(ReviewEvent)
                .order_by(ReviewEvent.created_at.desc(), ReviewEvent.id.desc())
                .limit(limit)
            )
        ).all()
        runs = (
            await self.session.scalars(
                select(AutoScheduleRun)
                .order_by(AutoScheduleRun.created_at.desc(), AutoScheduleRun.id.desc())
                .limit(limit)
            )
        ).all()
        summary = {
            "versions": await self._count(select(func.count()).select_from(ArtifactVersion)),
            "reviews": await self._count(select(func.count()).select_from(ReviewEvent)),
            "approved": await self._count(
                select(func.count()).select_from(ReviewEvent).where(ReviewEvent.decision == "approve")
            ),
            "rejected": await self._count(
                select(func.count()).select_from(ReviewEvent).where(ReviewEvent.decision == "reject")
            ),
            "auto_runs": await self._count(select(func.count()).select_from(AutoScheduleRun)),
            "auto_failed": await self._count(
                select(func.count())
                .select_from(AutoScheduleRun)
                .where(AutoScheduleRun.status == "failed")
            ),
            "published_periods": await self._count(
                select(func.count())
                .select_from(SchedulePeriod)
                .where(SchedulePeriod.published_version.is_not(None))
            ),
        }
        return {
            "summary": summary,
            "versions": [
                {
                    "session_id": row.session_id,
                    "version": row.version,
                    "kind": row.kind,
                    "actor": row.actor,
                    "created_at": row.created_at.isoformat(),
                }
                for row in versions
            ],
            "reviews": [
                {
                    "session_id": row.session_id,
                    "gate": row.gate,
                    "decision": row.decision,
                    "comment": row.comment,
                    "actor": row.actor,
                    "created_at": row.created_at.isoformat(),
                }
                for row in reviews
            ],
            "auto_runs": [
                {
                    "session_id": row.session_id,
                    "team_id": row.team_id,
                    "period_start": row.period_start.isoformat(),
                    "days": row.days,
                    "status": row.status,
                    "message": row.message,
                    "created_at": row.created_at.isoformat(),
                }
                for row in runs
            ],
        }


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
