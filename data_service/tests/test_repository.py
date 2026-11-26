import pytest

from common.errors import ConflictError, NotFoundError
from data_service.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios


async def test_save_and_get_scenario(session):
    sc = await save_scenario(
        session,
        name="demo",
        template="call_center",
        payload={"horizon": {"start": "2026-12-07", "days": 7}},
    )
    loaded = await get_scenario(session, sc.id)
    assert loaded.name == "demo"
    assert loaded.payload["horizon"]["days"] == 7


async def test_get_missing_scenario_raises_not_found(session):
    with pytest.raises(NotFoundError):
        await get_scenario(session, "scn_missing")


async def test_duplicate_scenario_name_is_conflict(session):
    await save_scenario(session, name="dup", template="call_center", payload={})
    with pytest.raises(ConflictError):
        await save_scenario(session, name="dup", template="call_center", payload={})


async def test_seed_is_idempotent_and_covers_three_templates(session):
    first = await seed_scenarios(session)
    second = await seed_scenarios(session)
    assert len(first) == 9
    assert len(second) == 9
    assert {s.template for s in await list_scenarios(session)} == {"call_center", "chain_store", "hospital"}


async def test_seed_scales_weekday_demand(session):
    await seed_scenarios(session)
    scenarios = await list_scenarios(session)
    scenario = next(s for s in scenarios if s.name == "call_center-20")
    weekend_peak = next(s for s in scenario.payload["shifts"] if s["id"] == "weekend_peak")
    assert weekend_peak["demand_by_weekday"] == {"5": 4, "6": 4}
