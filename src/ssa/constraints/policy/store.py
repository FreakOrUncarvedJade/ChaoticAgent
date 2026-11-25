import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field


class Clause(BaseModel):
    clause_id: str
    doc: str
    article: str
    text: str
    tags: list[str] = Field(default_factory=list)


@lru_cache
def load_clauses() -> list[Clause]:
    path = Path(__file__).with_name("clauses.jsonl")
    out: list[Clause] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(Clause.model_validate(json.loads(line)))
    return out
