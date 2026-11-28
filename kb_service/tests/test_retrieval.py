from kb_service.index import build_index
from kb_service.retrieval import Retriever
from kb_service.tests.test_index import FakeEmbedder, _chunks


class NoopReranker:
    available = False

    def rerank(self, query, candidates, top_k):
        return candidates[:top_k]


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