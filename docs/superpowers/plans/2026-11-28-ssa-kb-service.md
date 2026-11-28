# SSA KB Service Implementation Plan（计划 2/4）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增独立 `kb_service:8006`，对 `docs/sop/*.md` 做 BM25 + `bge-small-zh-v1.5` 向量混合检索，并用 `bge-reranker-v2-m3` 重排。

**Architecture:** 分词/分块/索引/检索/重排分层；模型适配器惰性导入 `sentence-transformers`；索引落盘 `kb_index/`；HTTP 内部接口用服务令牌鉴权；测试注入假 embedder/reranker，不加载真实模型。

**Tech Stack:** Python 3.11+、FastAPI、Pydantic v2、numpy、rank_bm25、jieba、sentence-transformers（可选）、pytest。

**Spec:** `docs/superpowers/specs/2026-11-28-ssa-workforce-supervisor-assistant-design.md`（§9、§11.2）

**Series:** 第 2 份，依赖计划 1 的依赖与 Git 忽略改动；后续为 `2026-11-28-ssa-supervisor-assistant.md`、`2026-11-28-ssa-supervisor-assistant-ui-deploy.md`。

## Global Constraints

- 模型目录在仓库根：`./BAAI--bge-small-zh-v1.5`、`./bge-reranker-v2-m3`；不提交模型。
- 基础安装不包含 `[rag]`；测试不得 import `sentence_transformers`。
- 语料为空返回空命中，不返回 500。
- 模型缺失时显式返回 `semantic_available=false` / `rerank_available=false`；`SSA_KB_REQUIRE_MODELS=1` 时启动失败。
- 不得引入向量数据库；用 numpy + 本地文件。
- 服务令牌缺失 503、错误 401。

## Review Focus

- **空语料**：应返回空命中与 `corpus_version=empty`，不能崩。
- **多 query**：重复内容应去重，保留最高分，不能重复返回同一 chunk。
- **重排失败**：应退回融合排序并标 `rerank_available=false`，不能返回 500。
- **模型缺失**：不能静默假装有语义检索。
- **索引陈旧**：语料哈希变化必须触发重建，不能继续用旧索引。

---

### Task 1: 配置与分块

**Files:**
- Create: `kb_service/__init__.py`
- Create: `kb_service/config.py`
- Create: `kb_service/chunking.py`
- Create: `kb_service/tests/__init__.py`
- Create: `kb_service/tests/fixtures/sop/complaint.md`
- Create: `kb_service/tests/fixtures/sop/shift.md`
- Test: `kb_service/tests/test_chunking.py`

**Interfaces:**
- Produces: `KbSettings`、`get_kb_settings()`、`Chunk(chunk_id, content, source, heading)`、`chunk_markdown(source, text, max_chars=400, overlap=50) -> list[Chunk]`。

- [ ] **Step 1: 写 fixture 与失败测试**

`kb_service/tests/fixtures/sop/complaint.md`：

```markdown
# 客诉处理规范

## 受理

门店收到客诉时，先记录顾客姓名、联系方式、订单号与诉求。

## 升级路径

普通客诉由值班主管处理；涉及食品安全或人身伤害，必须在 30 分钟内上报区域经理。

### 上报材料

上报时附带时间、地点、涉事员工、监控截取与初步处理结果。
```

`kb_service/tests/fixtures/sop/shift.md`：

```markdown
# 交接班规范

## 交接内容

交接班必须覆盖现金、钥匙、设备状态、未完成事项与异常事件。

## 记录要求

交接班记录当天完成，下一班主管确认后生效。
```

`kb_service/tests/test_chunking.py`：

```python
from pathlib import Path

from kb_service.chunking import chunk_markdown

FIXTURES = Path(__file__).parent / "fixtures" / "sop"


def test_splits_by_headings_and_keeps_breadcrumb():
    text = (FIXTURES / "complaint.md").read_text(encoding="utf-8")
    chunks = chunk_markdown("complaint.md", text)
    headings = {chunk.heading for chunk in chunks}
    assert "受理" in headings
    assert "升级路径" in headings
    assert all(chunk.content.startswith("【") for chunk in chunks)


def test_chunk_ids_are_deterministic():
    text = (FIXTURES / "complaint.md").read_text(encoding="utf-8")
    first = [chunk.chunk_id for chunk in chunk_markdown("complaint.md", text)]
    second = [chunk.chunk_id for chunk in chunk_markdown("complaint.md", text)]
    assert first == second
    assert len(set(first)) == len(first)


def test_long_section_is_split_with_overlap():
    long_text = "# T\n\n## 长节\n\n" + ("甲乙丙丁" * 200)
    chunks = chunk_markdown("long.md", long_text, max_chars=100, overlap=20)
    assert len(chunks) > 1
    assert all(len(chunk.content) <= 120 for chunk in chunks)


def test_empty_document_returns_no_chunks():
    assert chunk_markdown("empty.md", "") == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest kb_service/tests/test_chunking.py -v`
Expected: FAIL（`ModuleNotFoundError: kb_service`）。

- [ ] **Step 3: 实现**

`kb_service/config.py`：

```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class KbSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    kb_corpus_dir: str = "docs/sop"
    kb_index_dir: str = "kb_index"
    kb_model_dir: str = "."
    kb_embed_model: str = "BAAI--bge-small-zh-v1.5"
    kb_rerank_model: str = "bge-reranker-v2-m3"
    kb_device: str = "cpu"
    kb_top_k: int = 5
    kb_require_models: bool = False
    service_token: str = ""


@lru_cache
def get_kb_settings() -> KbSettings:
    return KbSettings()
```

`kb_service/chunking.py`：

```python
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    content: str
    source: str
    heading: str


def _split_long(text: str, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        parts.append(text[start:end])
        if end == len(text):
            break
        start = max(end - overlap, start + 1)
    return parts


def chunk_markdown(
    source: str, text: str, *, max_chars: int = 400, overlap: int = 50
) -> list[Chunk]:
    title = Path(source).stem
    h2 = ""
    h3 = ""
    body: list[str] = []
    chunks: list[Chunk] = []
    index = 0

    def flush() -> None:
        nonlocal index
        content = "\n".join(body).strip()
        body.clear()
        if not content:
            return
        heading = " / ".join(part for part in (h2, h3) if part) or title
        prefix = f"【{title}·{heading}】" if heading != title else f"【{title}】"
        for piece in _split_long(content, max_chars, overlap):
            raw = f"{source}#{heading}#{index}#{piece}"
            chunk_id = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
            chunks.append(Chunk(chunk_id, prefix + piece, source, heading))
            index += 1

    for line in text.splitlines():
        match = _HEADING.match(line)
        if not match:
            body.append(line)
            continue
        flush()
        level = len(match.group(1))
        name = match.group(2).strip()
        if level == 1:
            title, h2, h3 = name, "", ""
        elif level == 2:
            h2, h3 = name, ""
        else:
            h3 = name
    flush()
    return chunks
```

`kb_service/__init__.py` 留空；`kb_service/tests/__init__.py` 留空。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest kb_service/tests/test_chunking.py -v`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add kb_service pyproject.toml
git commit -m "feat: add the sop chunking layer"
```

---

### Task 2: 索引构建与落盘

**Files:**
- Create: `kb_service/index.py`
- Test: `kb_service/tests/test_index.py`

**Interfaces:**
- Produces: `Embedder` Protocol、`KbIndex(chunks, vectors, corpus_version, semantic_available)`、`load_corpus(dir)`、`build_index(chunks, embedder)`、`save_index(index, dir)`、`load_index(dir)`。

- [ ] **Step 1: 写失败测试**

```python
# kb_service/tests/test_index.py
from pathlib import Path

import numpy as np

from kb_service.chunking import chunk_markdown
from kb_service.index import build_index, load_index, save_index


class FakeEmbedder:
    dimension = 4

    def encode(self, texts):
        out = []
        for text in texts:
            vec = [0.0] * 4
            for i, ch in enumerate(text):
                vec[i % 4] += (ord(ch) % 7) + 1
            out.append(vec)
        return out


def _chunks():
    return chunk_markdown("a.md", "# A\n\n## 一\n\n客诉受理\n\n## 二\n\n升级路径")


def test_build_index_without_embedder_is_keyword_only():
    index = build_index(_chunks(), None)
    assert index.semantic_available is False
    assert index.vectors.shape[0] == 0


def test_build_index_normalizes_vectors():
    index = build_index(_chunks(), FakeEmbedder())
    assert index.semantic_available is True
    norms = np.linalg.norm(index.vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


def test_save_and_load_roundtrip(tmp_path: Path):
    index = build_index(_chunks(), FakeEmbedder())
    save_index(index, tmp_path)
    loaded = load_index(tmp_path)
    assert loaded is not None
    assert loaded.corpus_version == index.corpus_version
    assert len(loaded.chunks) == len(index.chunks)
    assert np.allclose(loaded.vectors, index.vectors)


def test_corpus_version_changes_with_content():
    first = build_index(_chunks(), None).corpus_version
    second = build_index(chunk_markdown("a.md", "# A\n\n## 一\n\n不同内容"), None).corpus_version
    assert first != second
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest kb_service/tests/test_index.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

```python
# kb_service/index.py
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from kb_service.chunking import Chunk, chunk_markdown


class Embedder(Protocol):
    dimension: int

    def encode(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class KbIndex:
    chunks: list[Chunk]
    vectors: np.ndarray
    corpus_version: str
    semantic_available: bool
    embed_model: str = ""


def corpus_version(chunks: list[Chunk]) -> str:
    if not chunks:
        return "empty"
    digest = hashlib.sha256()
    for chunk in sorted(chunks, key=lambda item: item.chunk_id):
        digest.update(chunk.chunk_id.encode("utf-8"))
        digest.update(chunk.content.encode("utf-8"))
    return digest.hexdigest()[:8]


def load_corpus(dir_path: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    if not dir_path.is_dir():
        return chunks
    for path in sorted(dir_path.rglob("*.md")):
        source = path.relative_to(dir_path).as_posix()
        chunks.extend(chunk_markdown(source, path.read_text(encoding="utf-8")))
    return chunks


def build_index(chunks: list[Chunk], embedder: Embedder | None) -> KbIndex:
    version = corpus_version(chunks)
    model_name = getattr(embedder, "model_name", "")
    if embedder is None or not chunks:
        return KbIndex(chunks, np.zeros((0, 0), dtype=np.float32), version, False, model_name)
    matrix = np.asarray(embedder.encode([chunk.content for chunk in chunks]), dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return KbIndex(chunks, matrix / norms, version, True, model_name)


def save_index(index: KbIndex, dir_path: Path) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "chunks.json").write_text(
        json.dumps(
            [
                {
                    "chunk_id": chunk.chunk_id,
                    "content": chunk.content,
                    "source": chunk.source,
                    "heading": chunk.heading,
                }
                for chunk in index.chunks
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    np.save(dir_path / "embeddings.npy", index.vectors)
    (dir_path / "manifest.json").write_text(
        json.dumps(
            {
                "corpus_version": index.corpus_version,
                "semantic_available": index.semantic_available,
                "embed_model": index.embed_model,
                "chunks": len(index.chunks),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def load_index(dir_path: Path) -> KbIndex | None:
    chunks_file = dir_path / "chunks.json"
    manifest_file = dir_path / "manifest.json"
    if not chunks_file.is_file() or not manifest_file.is_file():
        return None
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    raw = json.loads(chunks_file.read_text(encoding="utf-8"))
    chunks = [Chunk(**item) for item in raw]
    vectors_file = dir_path / "embeddings.npy"
    vectors = np.load(vectors_file) if vectors_file.is_file() else np.zeros((0, 0), dtype=np.float32)
    return KbIndex(
        chunks=chunks,
        vectors=vectors,
        corpus_version=str(manifest.get("corpus_version") or "empty"),
        semantic_available=bool(manifest.get("semantic_available")),
        embed_model=str(manifest.get("embed_model") or ""),
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest kb_service/tests/test_index.py -v`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add kb_service/index.py kb_service/tests/test_index.py
git commit -m "feat: add the sop index builder"
```

---

### Task 3: 混合检索与重排接口

**Files:**
- Create: `kb_service/rerank.py`
- Create: `kb_service/retrieval.py`
- Test: `kb_service/tests/test_retrieval.py`

**Interfaces:**
- Produces: `NoopReranker`、`Retriever(index, embedder=None, reranker=None, vector_weight=0.6, keyword_weight=0.4)`、`Retriever.search(queries, original_query, top_k)`。

- [ ] **Step 1: 写失败测试**

```python
# kb_service/tests/test_retrieval.py
from kb_service.index import build_index
from kb_service.rerank import NoopReranker
from kb_service.retrieval import Retriever
from kb_service.tests.test_index import FakeEmbedder, _chunks


class ReverseReranker:
    available = True

    def rerank(self, query, candidates, top_k):
        ordered = list(reversed(candidates))[:top_k]
        return [{**item, "rerank_score": 1.0} for item in ordered]


def test_keyword_only_retrieval_finds_exact_term():
    index = build_index(_chunks(), None)
    retriever = Retriever(index, embedder=None, reranker=NoopReranker())
    hits = retriever.search(["客诉"], original_query="客诉", top_k=3)
    assert hits
    assert "客诉" in hits[0]["content"]


def test_multiple_queries_are_deduplicated():
    index = build_index(_chunks(), FakeEmbedder())
    retriever = Retriever(index, embedder=FakeEmbedder(), reranker=NoopReranker())
    hits = retriever.search(["客诉", "客诉受理"], original_query="客诉", top_k=5)
    ids = [hit["chunk_id"] for hit in hits]
    assert len(ids) == len(set(ids))


def test_reranker_reorders_candidates():
    index = build_index(_chunks(), FakeEmbedder())
    retriever = Retriever(index, embedder=FakeEmbedder(), reranker=ReverseReranker())
    hits = retriever.search(["客诉"], original_query="客诉", top_k=2)
    assert all("rerank_score" in hit for hit in hits)


def test_empty_index_returns_empty_hits():
    index = build_index([], FakeEmbedder())
    retriever = Retriever(index, embedder=FakeEmbedder())
    assert retriever.search(["客诉"], original_query="客诉", top_k=3) == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest kb_service/tests/test_retrieval.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

`kb_service/rerank.py`：

```python
class NoopReranker:
    available = False

    def rerank(self, query: str, candidates: list[dict], top_k: int) -> list[dict]:
        return candidates[:top_k]
```

`kb_service/retrieval.py`：

```python
import jieba
import numpy as np
from rank_bm25 import BM25Okapi

from kb_service.index import Embedder, KbIndex


def _tokens(text: str) -> list[str]:
    return [token for token in jieba.cut(text) if token.strip()]


class Retriever:
    def __init__(
        self,
        index: KbIndex,
        embedder: Embedder | None = None,
        reranker=None,
        *,
        vector_weight: float = 0.6,
        keyword_weight: float = 0.4,
    ) -> None:
        self.index = index
        self.embedder = embedder
        self.reranker = reranker
        self.vector_weight = vector_weight
        self.keyword_weight = keyword_weight
        self.bm25 = (
            BM25Okapi([_tokens(chunk.content) for chunk in index.chunks])
            if index.chunks
            else None
        )

    def _vector_scores(self, query: str, pool: int) -> dict[str, float]:
        if not self.index.semantic_available or self.embedder is None:
            return {}
        vector = np.asarray(self.embedder.encode([query])[0], dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        if norm == 0:
            return {}
        scores = self.index.vectors @ (vector / norm)
        order = np.argsort(scores)[::-1][:pool]
        return {
            self.index.chunks[int(i)].chunk_id: float(scores[int(i)])
            for i in order
            if scores[int(i)] > 0
        }

    def _keyword_scores(self, query: str, pool: int) -> dict[str, float]:
        if self.bm25 is None:
            return {}
        scores = self.bm25.get_scores(_tokens(query))
        best = float(max(scores)) if len(scores) and max(scores) > 0 else 1.0
        order = np.argsort(scores)[::-1][:pool]
        return {
            self.index.chunks[int(i)].chunk_id: float(scores[int(i)]) / best
            for i in order
            if scores[int(i)] > 0
        }

    def search(
        self, queries: list[str], *, original_query: str, top_k: int
    ) -> list[dict]:
        if not self.index.chunks:
            return []
        pool = max(top_k * 2, 8)
        by_id = {chunk.chunk_id: chunk for chunk in self.index.chunks}
        merged: dict[str, dict] = {}
        for query in queries:
            vector = self._vector_scores(query, pool)
            keyword = self._keyword_scores(query, pool)
            for chunk_id in set(vector) | set(keyword):
                score = (
                    self.vector_weight * vector.get(chunk_id, 0.0)
                    + self.keyword_weight * keyword.get(chunk_id, 0.0)
                )
                current = merged.get(chunk_id)
                if current is None or score > current["score"]:
                    chunk = by_id[chunk_id]
                    merged[chunk_id] = {
                        "chunk_id": chunk_id,
                        "content": chunk.content,
                        "source": chunk.source,
                        "heading": chunk.heading,
                        "score": round(float(score), 4),
                    }
        candidates = sorted(merged.values(), key=lambda item: item["score"], reverse=True)[:pool]
        if self.reranker is not None and getattr(self.reranker, "available", False):
            return self.reranker.rerank(original_query, candidates, top_k)
        return candidates[:top_k]
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest kb_service/tests/test_retrieval.py -v`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add kb_service/rerank.py kb_service/retrieval.py kb_service/tests/test_retrieval.py
git commit -m "feat: add the hybrid retriever and rerank interface"
```

---

### Task 4: 真实模型适配器与 `kb_service` HTTP 服务

**Files:**
- Create: `kb_service/runtime.py`
- Create: `kb_service/main.py`
- Test: `kb_service/tests/test_api.py`
- Test: `kb_service/tests/test_model_smoke.py`

**Interfaces:**
- Consumes: `Retriever`、`KbIndex`、`get_kb_settings`。
- Produces: `POST /internal/kb/search`、`POST /internal/kb/reindex`、`GET /healthz`；`BgeEmbedder`、`BgeReranker`、`build_models(settings)`。

- [ ] **Step 1: 写失败测试**

```python
# kb_service/tests/test_api.py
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
```

`kb_service/tests/test_model_smoke.py`：

```python
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("SSA_KB_MODEL_SMOKE") != "1", reason="需要本地模型与 SSA_KB_MODEL_SMOKE=1"
)


def test_local_models_can_embed_and_rerank():
    from kb_service.runtime import BgeEmbedder, BgeReranker

    root = Path(".")
    embedder = BgeEmbedder(str(root / "BAAI--bge-small-zh-v1.5"), "cpu")
    vectors = embedder.encode(["客诉怎么升级", "交接班要记录什么"])
    assert len(vectors) == 2
    assert len(vectors[0]) == 512

    reranker = BgeReranker(str(root / "bge-reranker-v2-m3"), "cpu")
    hits = reranker.rerank(
        "客诉怎么升级",
        [
            {"chunk_id": "a", "content": "普通客诉由值班主管处理"},
            {"chunk_id": "b", "content": "交接班记录现金与钥匙"},
        ],
        top_k=1,
    )
    assert hits[0]["chunk_id"] == "a"
    assert 0.0 <= hits[0]["rerank_score"] <= 1.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest kb_service/tests/test_api.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

`kb_service/runtime.py`：

```python
import math
from pathlib import Path

from kb_service.config import KbSettings
from kb_service.rerank import NoopReranker


class BgeEmbedder:
    dimension = 512

    def __init__(self, model_path: str, device: str = "cpu") -> None:
        from sentence_transformers import SentenceTransformer

        self.model_name = model_path
        self.model = SentenceTransformer(model_path, device=device)

    def encode(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, normalize_embeddings=True).tolist()


class BgeReranker:
    available = True

    def __init__(self, model_path: str, device: str = "cpu") -> None:
        from sentence_transformers import CrossEncoder

        self.model = CrossEncoder(model_path, device=device)

    def rerank(self, query: str, candidates: list[dict], top_k: int) -> list[dict]:
        if not candidates:
            return []
        pairs = [(query, str(item.get("content", ""))) for item in candidates]
        raw = self.model.predict(pairs)
        scored = []
        for item, value in zip(candidates, raw):
            score = 1.0 / (1.0 + math.exp(-float(value)))
            scored.append({**item, "rerank_score": round(score, 4)})
        scored.sort(key=lambda item: item["rerank_score"], reverse=True)
        return scored[:top_k]


def build_models(settings: KbSettings):
    root = Path(settings.kb_model_dir)
    embed_path = root / settings.kb_embed_model
    rerank_path = root / settings.kb_rerank_model
    if not embed_path.is_dir() or not rerank_path.is_dir():
        if settings.kb_require_models:
            raise RuntimeError(
                f"知识库模型缺失：{embed_path} 或 {rerank_path}；"
                "安装 .[rag] 并设置 SSA_KB_MODEL_DIR"
            )
        return None, NoopReranker()
    return (
        BgeEmbedder(str(embed_path), settings.kb_device),
        BgeReranker(str(rerank_path), settings.kb_device),
    )
```

`kb_service/main.py`：

```python
import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from common.errors import SsaError
from kb_service.config import get_kb_settings
from kb_service.index import build_index, load_corpus, load_index, save_index
from kb_service.retrieval import Retriever
from kb_service.runtime import build_models


class ServiceTokenNotConfigured(SsaError):
    code, http_status = "service_token_not_configured", 503


class ServiceTokenInvalid(SsaError):
    code, http_status = "service_token_invalid", 401


class SearchIn(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=3)
    original_query: str = ""
    top_k: int | None = Field(default=None, ge=1, le=10)


async def require_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_kb_settings().service_token
    if not expected:
        raise ServiceTokenNotConfigured("服务令牌未配置")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise ServiceTokenInvalid("服务令牌无效")


router = APIRouter(dependencies=[Depends(require_token)])


def _rebuild(app: FastAPI) -> dict:
    settings = get_kb_settings()
    chunks = load_corpus(Path(settings.kb_corpus_dir))
    index = build_index(chunks, app.state.embedder)
    save_index(index, Path(settings.kb_index_dir))
    app.state.retriever = Retriever(index, embedder=app.state.embedder, reranker=app.state.reranker)
    return {
        "chunks": len(index.chunks),
        "corpus_version": index.corpus_version,
        "semantic_available": index.semantic_available,
        "rerank_available": bool(app.state.reranker and app.state.reranker.available),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_kb_settings()
    embedder, reranker = build_models(settings)
    app.state.embedder = embedder
    app.state.reranker = reranker
    cached = load_index(Path(settings.kb_index_dir))
    chunks = load_corpus(Path(settings.kb_corpus_dir))
    expected_version = build_index(chunks, None).corpus_version
    expected_model = getattr(embedder, "model_name", "")
    if (
        cached is not None
        and cached.corpus_version == expected_version
        and cached.embed_model == expected_model
    ):
        app.state.retriever = Retriever(cached, embedder=embedder, reranker=reranker)
    else:
        _rebuild(app)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="SSA KB", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(SsaError)
    async def _handler(_request: Request, exc: SsaError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))

    @app.get("/healthz", dependencies=[Depends(require_token)])
    async def healthz(request: Request) -> dict:
        retriever: Retriever = request.app.state.retriever
        return {
            "status": "ok",
            "corpus_version": retriever.index.corpus_version,
            "semantic_available": retriever.index.semantic_available,
            "rerank_available": bool(retriever.reranker and retriever.reranker.available),
            "chunks": len(retriever.index.chunks),
        }

    @app.post("/internal/kb/search", dependencies=[Depends(require_token)])
    async def search(body: SearchIn, request: Request) -> dict:
        retriever: Retriever = request.app.state.retriever
        settings = get_kb_settings()
        hits = retriever.search(
            body.queries,
            original_query=body.original_query or body.queries[0],
            top_k=body.top_k or settings.kb_top_k,
        )
        return {
            "hits": hits,
            "corpus_version": retriever.index.corpus_version,
            "semantic_available": retriever.index.semantic_available,
            "rerank_available": bool(retriever.reranker and retriever.reranker.available),
        }

    @app.post("/internal/kb/reindex", dependencies=[Depends(require_token)])
    async def reindex(request: Request) -> dict:
        return _rebuild(request.app)

    return app


app = create_app()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest kb_service/tests/test_api.py kb_service/tests/test_chunking.py kb_service/tests/test_index.py kb_service/tests/test_retrieval.py -v`
Expected: 所有测试通过。

Run（可选，需本地模型）：`$env:SSA_KB_MODEL_SMOKE="1"; python -m pytest kb_service/tests/test_model_smoke.py -v`
Expected: 1 passed。

- [ ] **Step 5: 提交**

```bash
git add kb_service/runtime.py kb_service/main.py kb_service/tests/test_api.py kb_service/tests/test_model_smoke.py
git commit -m "feat: serve the sop knowledge base over http"
```

---

## Execution Handoff

计划 2 完成后，kb_service 可独立启动并提供检索/重排。继续执行计划 3（workforce 助手）。

**执行方式建议：** Subagent-driven。原因：知识库涉及分块、索引、融合、重排四层，任何一层命名或返回结构不一致都会让后续助手接错；逐任务复核最稳。
