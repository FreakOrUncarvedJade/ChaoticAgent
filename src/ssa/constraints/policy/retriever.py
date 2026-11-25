from functools import lru_cache

from rank_bm25 import BM25Okapi

from ssa.constraints.policy.store import Clause, load_clauses


def tokenize(text: str) -> list[str]:
    cleaned = "".join(ch for ch in text if not ch.isspace())
    bigrams = [cleaned[i : i + 2] for i in range(len(cleaned) - 1)]
    chars = [ch for ch in cleaned if "\u4e00" <= ch <= "\u9fff"]
    return bigrams + chars


@lru_cache
def _index() -> tuple[list[Clause], BM25Okapi]:
    clauses = load_clauses()
    return clauses, BM25Okapi([tokenize(c.text + c.article + c.doc) for c in clauses])


def search(query: str, *, top_k: int = 3, tags: list[str] | None = None) -> list[dict]:
    clauses, bm25 = _index()
    scores = bm25.get_scores(tokenize(query))
    ranked = sorted(zip(clauses, scores), key=lambda pair: pair[1], reverse=True)
    hits: list[dict] = []
    for clause, score in ranked:
        if len(hits) >= top_k:
            break
        if tags and not set(tags) & set(clause.tags):
            continue
        if score <= 0:
            continue
        hits.append(
            {
                "clause_id": clause.clause_id,
                "text": clause.text,
                "score": round(float(score), 4),
                "tags": list(clause.tags),
            }
        )
    return hits
