"""六 Agent 与 pipeline 之间的结构化 IO。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Dimension = Literal["relevance", "malicious", "sensitive", "consistency"]
Severity = Literal["high", "medium", "low"]
Verification = Literal["confirmed", "rejected", "uncertain"]


class Section(BaseModel):
    order: int
    heading: str = ""
    text: str
    kind: Literal["chapter", "article", "paragraph"] = "paragraph"


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    value: str
    section_order: int = 1


class ReaderFactsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: list[Fact] = []


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = ""
    snippet: str
    score: float = 0.0
    query: str = ""


class RetrieverOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: list[str] = []
    evidence: list[Evidence] = []


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: Dimension
    severity: Severity
    quote: str
    reason: str
    confidence: int = Field(default=0, ge=0, le=100)


class AnalystOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[Finding] = []


class FindingRecord(BaseModel):
    """跨 Agent 传递的风险明细；verified_status 为最终可落库状态。"""

    dimension: Dimension
    severity: Severity
    quote: str
    reason: str
    confidence: int = Field(default=0, ge=0, le=100)
    agent: Literal["analyst", "baseline"] = "analyst"
    verified_status: Literal["pending", "confirmed", "rejected", "uncertain"] = "pending"
    rationale: str = ""
    section_order: int | None = None


class VerifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_index: int = Field(ge=0)
    verified_status: Verification
    rationale: str = ""
    evidence_refs: list[str] = []


class VerifierOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: list[VerifyResult] = []


class BaselineCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    passed: bool
    detail: str = ""
    quote: str = ""


class BaselineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_class: str = "其他"
    baseline_checks: list[BaselineCheck] = []
    findings: list[Finding] = []


class SummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    dimension_scores: dict[str, int] = {}
    review_hint: str = ""