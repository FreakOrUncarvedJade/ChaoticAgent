import jieba
import numpy as np
from rank_bm25 import BM25Plus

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
        # BM25Plus keeps idf non-negative on tiny corpora; delta=0 avoids giving
        # a baseline score to documents that miss every query term.
        self.bm25 = (
            BM25Plus([_tokens(chunk.content) for chunk in index.chunks], delta=0.0)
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