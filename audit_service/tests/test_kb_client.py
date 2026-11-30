import httpx
import respx

from audit_service.kb_client import KbClient
from common.config import get_settings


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