from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    arguments: dict = Field(default_factory=dict)


class AssistantTurn(BaseModel):
    say: str = ""
    tool_call: ToolCall | None = None


class DailyBrief(BaseModel):
    title: str
    summary: str
    highlights: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    citation_ids: list[str] = Field(default_factory=list)


class HandoverNote(BaseModel):
    summary: str
    key_events: list[str] = Field(default_factory=list)
    pending_items: list[str] = Field(default_factory=list)
    next_shift_notes: list[str] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)


class NoticeDraft(BaseModel):
    title: str
    body: str