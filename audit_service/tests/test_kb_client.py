import httpx
import pytest
import respx

from audit_service.kb_client import KbClient
from common.config import get_settings
from common.errors import KbUpstreamError


@respx.mock
async def test_employee_search_merges_admin_and_employee_hits(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")
    admin = respx.post("http://kb/internal/kb/search").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "hits": [
                        {"chunk_id": "a1", "content": "考勤制度", "source": "admin/sop.md", "score": 0.9}
                    ]
                },
            ),
            httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "chunk_id": "e1",
                            "content": "员工手册",
                            "source": "employee/handbook.md",
                            "score": 0.8,
                        }
                    ]
                },
            ),
        ]
    )
    hits = await KbClient().search(["考勤"], scope="employee", top_k=5)
    assert [h["source"] for h in hits] == ["admin/sop.md", "employee/handbook.md"]
    assert admin.calls[0].request.headers["X-SSA-Service-Token"] == "tok"
    assert "scope" not in admin.calls[0].request.url.params
    assert admin.calls[1].request.url.params["scope"] == "employee"


@respx.mock
async def test_ingest_targets_scope(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")
    route = respx.post("http://kb/internal/kb/documents").mock(
        return_value=httpx.Response(200, json={"name": "a.md", "chunks": 1})
    )
    await KbClient().ingest("a.md", "# a", scope="employee")
    assert route.calls.last.request.url.params["scope"] == "employee"


@respx.mock
async def test_search_truncates_queries_to_three(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")
    route = respx.post("http://kb/internal/kb/search").mock(
        return_value=httpx.Response(200, json={"hits": []})
    )
    await KbClient().search(["q1", "q2", "q3", "q4"], scope="admin", top_k=5)
    body = route.calls.last.request.content.decode()
    assert '"q1"' in body and '"q3"' in body
    assert '"q4"' not in body


@respx.mock
async def test_upstream_errors_raise_kb_upstream_error(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")
    respx.post("http://kb/internal/kb/search").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(200, text="not json"),
        ]
    )
    with pytest.raises(KbUpstreamError):
        await KbClient().search(["考勤"], scope="admin")

    with pytest.raises(KbUpstreamError):
        await KbClient().search(["考勤"], scope="admin")