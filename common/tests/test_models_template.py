import pytest
from sqlalchemy.exc import IntegrityError

from common.models import ScheduleTemplate


async def test_schedule_template_roundtrip(session):
    session.add(
        ScheduleTemplate(id="tpl_1", name="A", payload={"template": "A"}, created_by="admin")
    )
    await session.commit()

    loaded = await session.get(ScheduleTemplate, "tpl_1")
    assert loaded is not None
    assert loaded.name == "A"
    assert loaded.payload["template"] == "A"
    assert loaded.created_by == "admin"
    assert loaded.created_at is not None
    assert loaded.updated_at is not None


async def test_schedule_template_name_is_case_insensitively_unique(session):
    session.add(ScheduleTemplate(id="tpl_1", name="Alpha"))
    await session.commit()

    session.add(ScheduleTemplate(id="tpl_2", name="alpha"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()
