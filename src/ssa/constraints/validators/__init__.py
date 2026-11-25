from typing import Any, Literal

from pydantic import BaseModel, Field


class Issue(BaseModel):
    code: str
    severity: Literal["error", "warning"]
    message: str
    path: str | None = None
    constraint_index: int | None = None


class ValidationReport(BaseModel):
    ok: bool
    issues: list[Issue] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
