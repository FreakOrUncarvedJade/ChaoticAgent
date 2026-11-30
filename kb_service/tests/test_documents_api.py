import httpx
import pytest
from httpx import ASGITransport

from kb_service.index import build_index, load_corpus
from kb_service.main import create_app
from kb_service.retrieval import Retriever
from kb_service.tests.test_index import FakeEmbedder

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def corpus(tmp_path):
    path = tmp_path / "sop"
    path.mkdir()
    (path / "complaint.md").write_text("# 客诉\n\n## 受理\n\n先登记工单", encoding="utf-8")
    return path


@pytest.fixture
async def client(monkeypatch, tmp_path, corpus):
    from kb_service import config

    settings = config.get_kb_settings()
    monkeypatch.setattr(settings, "service_token", "test-token")
    monkeypatch.setattr(settings, "kb_corpus_dir", str(corpus))
    monkeypatch.setattr(settings, "kb_index_dir", str(tmp_path / "index"))
    app = create_app()
    app.state.embedder = FakeEmbedder()
    app.state.reranker = None
    index = build_index(load_corpus(corpus), FakeEmbedder())
    app.state.retriever = Retriever(index, embedder=FakeEmbedder())
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_documents_require_token(client):
    resp = await client.get("/internal/kb/documents")
    assert resp.status_code == 401
    assert resp.json()["code"] == "service_token_invalid"


async def test_list_documents_reports_index_state(client):
    resp = await client.get("/internal/kb/documents", headers=TOKEN)
    assert resp.status_code == 200
    body = resp.json()
    assert body["corpus_version"]
    assert body["semantic_available"] is True
    docs = body["documents"]
    assert [doc["name"] for doc in docs] == ["complaint.md"]
    assert docs[0]["chunks"] >= 1
    assert docs[0]["indexed"] is True
    assert docs[0]["size_bytes"] > 0


async def test_upload_writes_and_rebuilds(client, corpus):
    before = (await client.get("/internal/kb/documents", headers=TOKEN)).json()["corpus_version"]
    resp = await client.post(
        "/internal/kb/documents",
        json={"name": "escalation.md", "content": "# 升级\n\n## 一\n\n上报主管"},
        headers=TOKEN,
    )
    assert resp.status_code == 200
    assert resp.json()["chunks"] >= 2
    assert resp.json()["corpus_version"] != before
    assert (corpus / "escalation.md").read_text(encoding="utf-8").startswith("# 升级")


@pytest.mark.parametrize("name", ["../evil.md", "sub/evil.md", "evil.txt", ".hidden.md", ""])
async def test_upload_rejects_unsafe_names(client, name):
    resp = await client.post(
        "/internal/kb/documents",
        json={"name": name, "content": "# x"},
        headers=TOKEN,
    )
    assert resp.status_code == 422


async def test_delete_removes_file_and_rebuilds(client, corpus):
    resp = await client.delete("/internal/kb/documents/complaint.md", headers=TOKEN)
    assert resp.status_code == 200
    assert resp.json()["chunks"] == 0
    assert not (corpus / "complaint.md").exists()


async def test_delete_missing_document_returns_404(client):
    resp = await client.delete("/internal/kb/documents/missing.md", headers=TOKEN)
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


@pytest.fixture
def employee_dirs(monkeypatch, tmp_path):
    from kb_service import config

    settings = config.get_kb_settings()
    corpus = tmp_path / "employee"
    corpus.mkdir()
    (corpus / "leave.md").write_text("# 请假\n\n## 一\n\n年假 5 天", encoding="utf-8")
    monkeypatch.setattr(settings, "kb_employee_corpus_dir", str(corpus))
    monkeypatch.setattr(settings, "kb_employee_index_dir", str(tmp_path / "index_employee"))
    return corpus


async def test_employee_scope_uses_separate_corpus(client, employee_dirs):
    admin_names = [d["name"] for d in (await client.get("/internal/kb/documents", headers=TOKEN)).json()["documents"]]
    assert "leave.md" not in admin_names

    resp = await client.get(
        "/internal/kb/documents", params={"scope": "employee"}, headers=TOKEN
    )
    assert resp.status_code == 200
    assert [d["name"] for d in resp.json()["documents"]] == ["leave.md"]

    upload = await client.post(
        "/internal/kb/documents",
        json={"name": "overtime.md", "content": "# 加班\n\n## 一\n\n可调休"},
        params={"scope": "employee"},
        headers=TOKEN,
    )
    assert upload.status_code == 200
    assert (employee_dirs / "overtime.md").is_file()

    admin_names = [d["name"] for d in (await client.get("/internal/kb/documents", headers=TOKEN)).json()["documents"]]
    assert "overtime.md" not in admin_names

    search = await client.post(
        "/internal/kb/search",
        json={"queries": ["年假"]},
        params={"scope": "employee"},
        headers=TOKEN,
    )
    assert search.status_code == 200
    assert search.json()["hits"]

    delete = await client.delete(
        "/internal/kb/documents/leave.md", params={"scope": "employee"}, headers=TOKEN
    )
    assert delete.status_code == 200
    assert not (employee_dirs / "leave.md").exists()


async def test_unknown_scope_rejected(client):
    resp = await client.get(
        "/internal/kb/documents", params={"scope": "other"}, headers=TOKEN
    )
    assert resp.status_code == 422