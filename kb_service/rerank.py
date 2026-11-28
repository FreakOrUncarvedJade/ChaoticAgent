from typing import Protocol


class Reranker(Protocol):
    available: bool

    def rerank(self, query: str, candidates: list[dict], top_k: int) -> list[dict]: ...


class NoopReranker:
    available = False

    def rerank(self, query: str, candidates: list[dict], top_k: int) -> list[dict]:
        return candidates[:top_k]