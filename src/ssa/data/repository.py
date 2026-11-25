from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import NotFoundError
from ssa.common.ids import new_id
from ssa.data.models import Scenario
from ssa.data.seed import seed_specs


async def save_scenario(session: AsyncSession, *, name: str, template: str, payload: dict) -> Scenario:
    scenario = Scenario(
        id=new_id("scn"),
        name=name,
        template=template,
        size=len(payload.get("employees", [])),
        payload=payload,
    )
    session.add(scenario)
    await session.commit()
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
    for name, template, payload in seed_specs():
        if await session.scalar(select(Scenario).where(Scenario.name == name)):
            continue
        await save_scenario(session, name=name, template=template, payload=payload)
    # 幂等：重复调用不会新建，因此返回库中全部场景而不是本次新建的
    return await list_scenarios(session)
