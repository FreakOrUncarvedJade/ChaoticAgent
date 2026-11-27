import httpx
import pytest
import respx
from starlette.requests import Request

from workforce.auth import Identity, get_identity, require_team_manager
from workforce.models import Team, TeamManager


def _request(cookie: str) -> Request:
    return Request({"type": "http", "headers": [(b"cookie", f"ssa_session={cookie}".encode())]})


async def test_get_identity_forwards_cookie(monkeypatch):
    from workforce import auth

    monkeypatch.setattr(auth.get_workforce_settings(), "orchestrator_url", "http://orch")
    with respx.mock:
        route = respx.get("http://orch/v1/auth/me").mock(
            return_value=httpx.Response(
                200, json={"id": "usr_1", "username": "u1", "is_admin": False}
            )
        )
        identity = await get_identity(_request("tok"))
    assert identity == Identity(user_id="usr_1", username="u1", is_admin=False)
    assert route.calls[0].request.headers["cookie"] == "ssa_session=tok"


async def test_get_identity_maps_401_to_401(monkeypatch):
    from fastapi import HTTPException

    from workforce import auth

    monkeypatch.setattr(auth.get_workforce_settings(), "orchestrator_url", "http://orch")
    with respx.mock:
        respx.get("http://orch/v1/auth/me").mock(return_value=httpx.Response(401))
        with pytest.raises(HTTPException) as err:
            await get_identity(_request("bad"))
    assert err.value.status_code == 401


async def test_identity_blocks_must_change_password(monkeypatch):
    from fastapi import HTTPException

    from workforce import auth

    monkeypatch.setattr(auth.get_workforce_settings(), "orchestrator_url", "http://orch")
    with respx.mock:
        respx.get("http://orch/v1/auth/me").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "usr_1",
                    "username": "u1",
                    "is_admin": False,
                    "must_change_password": True,
                },
            )
        )
        with pytest.raises(HTTPException) as err:
            await get_identity(_request("tok"))
    assert err.value.status_code == 403
    assert err.value.detail == "password_change_required"


async def test_require_team_manager_rejects_outsider(session):
    session.add(Team(id="team_1", name="A店"))
    session.add(TeamManager(team_id="team_1", user_id="usr_1"))
    await session.commit()
    identity = Identity(user_id="usr_2", username="u2", is_admin=False)
    with pytest.raises(Exception) as err:
        await require_team_manager(session, identity, "team_1")
    assert getattr(err.value, "status_code", None) == 404
