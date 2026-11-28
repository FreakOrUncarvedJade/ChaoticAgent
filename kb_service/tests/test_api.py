from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from kb_service.index import build_index
from kb_service.main import create_app
from kb_service.retrieval import Retriever
from kb_service.tests.test_index import FakeEmbedder, _chunks

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(monkeypatch, tmp_path):
    from kb_service import config

    settings = config.get_kb_settings()
    monkeypatch.setattr(settings, "service_token", "test-token")
    monkeypatch.setattr(settings, "kb_corpus_dir", str(Path(__file__).parent / "fixtures" / "sop"))
    monkeypatch.setattr(settings, "kb_index_dir", str(tmp_path))
    app = create_app()
    index = build_index(_chunks(), FakeEmbedder())
    app.state.retriever = Retriever(index, embedder=FakeEmbedder())
    app.state.embedder = FakeEmbedder()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_search_requires_token(client):
    resp = await client.post("/internal/kb/search", json={"queries": ["客诉"]})
    assert resp.status_code == 401
    assert resp.json()["code"] == "service_token_invalid"


async def test_search_returns_hits_and_flags(client):
    resp = await client.post(
        "/internal/kb/search",
        json={"queries": ["客诉"], "original_query": "客诉怎么升级", "top_k": 2},
        headers=TOKEN,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["hits"]
    assert body["semantic_available"] is True
    assert body["rerank_available"] is False


async def test_reindex_rebuilds_index(client):
    resp = await client.post("/internal/kb/reindex", headers=TOKEN)
    assert resp.status_code == 200
    assert resp.json()["chunks"] >= 1


async def test_empty_corpus_returns_empty(monkeypatch):
    from kb_service import config

    monkeypatch.setattr(config.get_kb_settings(), "service_token", "test-token")
    app = create_app()
    app.state.retriever = Retriever(build_index([], None))
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/internal/kb/search", json={"queries": ["客诉"]}, headers=TOKEN)
    assert resp.status_code == 200
    assert resp.json()["hits"] == []
    assert resp.json()["corpus_version"] == "empty"