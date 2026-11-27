from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Notification


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    now = datetime.now(UTC)
    session.add(
        Notification(id="ntf_1", user_id="u1", type="publication", title="班表已发布",
                     body="2026-12-07 起班表已发布", link="/me", created_at=now)
    )
    session.add(
        Notification(id="ntf_2", user_id="u1", type="decline", title="员工拒绝了班表",
                     body="张三拒绝了班表", link="/workforce", read_at=now,
                     created_at=now - timedelta(minutes=5))
    )
    session.add(
        Notification(id="ntf_3", user_id="u2", type="publication", title="班表已发布",
                     body="他人通知", link="/me", created_at=now)
    )
    await session.commit()


async def test_list_returns_only_own_notifications(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/notifications")
    assert resp.status_code == 200
    payload = resp.json()
    assert [item["id"] for item in payload["items"]] == ["ntf_1", "ntf_2"]
    assert payload["unread"] == 1
    assert payload["items"][0]["read"] is False
    assert payload["items"][1]["read"] is True


async def test_mark_read_updates_state(client, session):
    await _seed(session)
    resp = await client.post("/workforce/api/notifications/ntf_1/read")
    assert resp.status_code == 200
    assert resp.json() == {"id": "ntf_1", "read": True}
    row = await session.get(Notification, "ntf_1")
    assert row.read_at is not None
    listing = await client.get("/workforce/api/notifications")
    assert listing.json()["unread"] == 0


async def test_mark_read_rejects_other_users_notification(client, session):
    await _seed(session)
    resp = await client.post("/workforce/api/notifications/ntf_3/read")
    assert resp.status_code == 404


async def test_mark_read_unknown_notification_returns_404(client):
    resp = await client.post("/workforce/api/notifications/ntf_missing/read")
    assert resp.status_code == 404


async def test_unread_counts_across_all_rows(client, session):
    now = datetime.now(UTC)
    for index in range(55):
        session.add(
            Notification(id=f"ntf_{index:03d}", user_id="u1", type="publication",
                         title="班表已发布", body="待确认", created_at=now - timedelta(seconds=index))
        )
    session.add(
        Notification(id="ntf_read", user_id="u1", type="publication", title="班表已发布",
                     body="已读", read_at=now, created_at=now)
    )
    await session.commit()
    resp = await client.get("/workforce/api/notifications")
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 50
    assert resp.json()["unread"] == 55
