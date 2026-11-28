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
        self.rerank_available = bool(getattr(reranker, "available", False))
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
        vectors = self.index.vectors
        if vectors.ndim != 2 or vectors.shape[0] != len(self.index.chunks):
            return {}
        vector = np.asarray(self.embedder.encode([query])[0], dtype=np.float32)
        if vector.ndim != 1 or vector.shape[0] != vectors.shape[1]:
            return {}
        norm = float(np.linalg.norm(vector))
        if norm == 0:
            return {}
        scores = vectors @ (vector / norm)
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
        peak = float(np.max(scores)) if len(scores) else 0.0
        best = peak if peak > 0 else 1.0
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
        raw: dict[str, float] = {}
        for query in queries:
            vector = self._vector_scores(query, pool)
            keyword = self._keyword_scores(query, pool)
            for chunk_id in set(vector) | set(keyword):
                score = (
                    self.vector_weight * vector.get(chunk_id, 0.0)
                    + self.keyword_weight * keyword.get(chunk_id, 0.0)
                )
                current = raw.get(chunk_id)
                if current is None or score > current:
                    raw[chunk_id] = score
                    chunk = by_id[chunk_id]
                    merged[chunk_id] = {
                        "chunk_id": chunk_id,
                        "content": chunk.content,
                        "source": chunk.source,
                        "heading": chunk.heading,
                        "score": round(float(score), 4),
                    }
        candidates = sorted(merged.values(), key=lambda item: item["score"], reverse=True)[:pool]
        if self.rerank_available and queries and candidates:
            try:
                return self.reranker.rerank(original_query, candidates, top_k)
            except Exception:  # noqa: BLE001 - 重排失败必须退回融合排序，不能返回 500
                self.rerank_available = False
        return candidates[:top_k]