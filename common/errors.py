from typing import Any


class SsaError(Exception):
    code = "ssa_error"
    http_status = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ValidationError(SsaError):
    code, http_status = "validation_error", 422


class AssistantDraftError(ValidationError):
    code = "assistant_draft_invalid"


class NotFoundError(SsaError):
    code, http_status = "not_found", 404


class ConflictError(SsaError):
    code, http_status = "conflict", 409


class GoneError(SsaError):
    code, http_status = "gone", 410


class InfeasibleError(SsaError):
    code, http_status = "infeasible", 409


class CancelledError(SsaError):
    code, http_status = "cancelled", 409


class JobTimeoutError(SsaError):
    code, http_status = "timeout", 504


class LlmError(SsaError):
    code, http_status = "llm_error", 502


class UpstreamError(SsaError):
    code, http_status = "upstream_error", 502


class LlmParseError(LlmError):
    code = "llm_parse_error"


class AssistantUpstreamError(LlmError):
    code = "assistant_upstream_error"


class KbUpstreamError(UpstreamError):
    code = "kb_upstream_error"


class KbNotConfigured(SsaError):
    code, http_status = "kb_not_configured", 503


class ReviewRoundsExceeded(SsaError):
    code, http_status = "review_rounds_exceeded", 409


class ConfigurationError(SsaError):
    code, http_status = "configuration_error", 500
