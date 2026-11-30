"""读取 Agent：章节切片由代码完成，模型只抽取事实，避免整篇超长上下文。"""

from audit_service.agents.base import run_json
from audit_service.prompts import READER_PROMPT, SYSTEM_PREFIX
from audit_service.schemas import Fact, ReaderFactsOut, Section
from audit_service.split import split_sections
from common.llm import LlmClient


async def extract_facts(llm: LlmClient, section: Section) -> list[Fact]:
    user = f"章节标题：{section.heading or '（无）'}\n章节原文：\n{section.text}"
    out = await run_json(llm, system=SYSTEM_PREFIX + READER_PROMPT, user=user, schema=ReaderFactsOut)
    return [
        Fact(name=item.name.strip(), value=item.value.strip(), section_order=section.order)
        for item in out.facts
        if item.name.strip() and item.value.strip()
    ]


async def read_document(llm: LlmClient, text: str) -> tuple[list[Section], list[Fact]]:
    sections = split_sections(text)
    facts: list[Fact] = []
    for section in sections:
        facts.extend(await extract_facts(llm, section))
    return sections, facts
