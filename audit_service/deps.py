"""审计服务依赖组装；LLM 复用编排服务的数据库配置客户端。"""

from dataclasses import dataclass

from audit_service.kb_client import KbClient
from common.config import Settings, get_settings
from common.llm import LlmClient
from orchestrator.llm_runtime import DbLlm


@dataclass
class AuditDeps:
    llm: LlmClient
    kb: KbClient
    settings: Settings


def build_deps() -> AuditDeps:
    settings = get_settings()
    return AuditDeps(llm=DbLlm(settings), kb=KbClient(), settings=settings)