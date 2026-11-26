from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import ConflictError, NotFoundError
from common.ids import new_id
from data_service.models import Scenario
from data_service.seed import seed_specs


async def save_scenario(session: AsyncSession, *, name: str, template: str, payload: dict) -> Scenario:
    scenario = Scenario(
        id=new_id("scn"),
        name=name,
        template=template,
        size=len(payload.get("employees", [])),
        payload=payload,
    )
    session.add(scenario)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if await session.scalar(select(Scenario.id).where(Scenario.name == name)):
            raise ConflictError("场景名称已存在", details={"name": name}) from exc
        raise
    return scenario


async def get_scenario(session: AsyncSession, scenario_id: str) -> Scenario:
    scenario = await session.get(Scenario, scenario_id)
    if scenario is None:
        raise NotFoundError("场景不存在", details={"scenario_id": scenario_id})
    return scenario


async def list_scenarios(session: AsyncSession, template: str | None = None) -> list[Scenario]:
    stmt = select(Scenario).order_by(Scenario.created_at, Scenario.id)
    if template:
        stmt = stmt.where(Scenario.template == template)
    return list(await session.scalars(stmt))


async def seed_scenarios(session: AsyncSession) -> list[Scenario]:
    """单事务写入缺失的种子场景；并发竞争时回滚并返回库内全量。

    幂等：重复调用不会新建，因此返回库中全部场景而不是本次新建的。
    """
    existing = set(await session.scalars(select(Scenario.name)))
    for name, template, payload in seed_specs():
        if name in existing:
            continue
        session.add(
            Scenario(
                id=new_id("scn"),
                name=name,
                template=template,
                size=len(payload.get("employees", [])),
                payload=payload,
            )
        )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        present = set(await session.scalars(select(Scenario.name)))
        missing = [name for name, _template, _payload in seed_specs() if name not in present]
        if missing:
            raise ConflictError("种子场景写入失败", details={"missing": missing}) from exc
    return await list_scenarios(session)
