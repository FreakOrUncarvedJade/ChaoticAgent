from kb_service.index import build_index
from kb_service.rerank import NoopReranker
from kb_service.retrieval import Retriever
from kb_service.tests.test_index import FakeEmbedder, _chunks


class ReverseReranker:
    available = True

    def rerank(self, query, candidates, top_k):
        ordered = list(reversed(candidates))[:top_k]
        return [{**item, "rerank_score": 1.0} for item in ordered]


class ExplodingReranker:
    available = True

    def rerank(self, query, candidates, top_k):
        raise RuntimeError("rerank model crashed")


class WideEmbedder:
    dimension = 8

    def encode(self, texts):
        return [[1.0] * 8 for _ in texts]


class CountingEmbedder:
    dimension = 4

    def __init__(self):
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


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


def test_query_dimension_mismatch_degrades_to_keyword():
    index = build_index(_chunks(), FakeEmbedder())
    retriever = Retriever(index, embedder=WideEmbedder(), reranker=NoopReranker())
    hits = retriever.search(["客诉"], original_query="客诉", top_k=3)
    assert hits
    assert "客诉" in hits[0]["content"]


def test_reranker_failure_falls_back_to_fused_order():
    index = build_index(_chunks(), FakeEmbedder())
    retriever = Retriever(
        index, embedder=FakeEmbedder(), reranker=ExplodingReranker()
    )
    expected = Retriever(
        index, embedder=FakeEmbedder(), reranker=NoopReranker()
    ).search(["客诉"], original_query="客诉", top_k=3)
    hits = retriever.search(["客诉"], original_query="客诉", top_k=3)
    assert hits == expected
    assert retriever.rerank_available is False


def test_keyword_only_index_never_calls_embedder():
    index = build_index(_chunks(), None)
    embedder = CountingEmbedder()
    retriever = Retriever(index, embedder=embedder)
    assert retriever.search(["客诉"], original_query="客诉", top_k=3)
    assert embedder.calls == 0