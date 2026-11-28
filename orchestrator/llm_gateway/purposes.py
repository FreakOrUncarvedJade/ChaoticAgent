from dataclasses import dataclass

from pydantic import BaseModel

from common.prompts import Prompt, load_prompt
from orchestrator.llm_gateway.schemas import (
    AssistantTurn,
    DailyBrief,
    HandoverNote,
    NoticeDraft,
)


@dataclass(frozen=True)
class Purpose:
    prompt: Prompt
    output: type[BaseModel]


_PURPOSES: dict[str, Purpose] = {
    "supervisor_turn": Purpose(load_prompt("supervisor_assistant.system"), AssistantTurn),
    "supervisor_brief": Purpose(load_prompt("supervisor_brief.system"), DailyBrief),
    "supervisor_handover": Purpose(load_prompt("supervisor_handover.system"), HandoverNote),
    "supervisor_notice": Purpose(load_prompt("supervisor_notice.system"), NoticeDraft),
}

PURPOSE_NAMES = frozenset(_PURPOSES)


def get_purpose(name: str) -> Purpose | None:
    return _PURPOSES.get(name)