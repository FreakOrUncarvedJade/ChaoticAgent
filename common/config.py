from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.errors import ConfigurationError

DEFAULT_ADMIN_PASSWORD = "ssa-admin-dev"
PRODUCTION_ENVS = {"prod", "production"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://ssa:ssa@localhost:55432/ssa"

    orchestrator_url: str = "http://localhost:8000"
    constraint_url: str = "http://localhost:8001"
    solver_url: str = "http://localhost:8002"
    data_url: str = "http://localhost:8003"
    eval_url: str = "http://localhost:8004"
    # 必须由环境变量显式提供；缺失时团队排班/发布返回 503 workforce_not_configured。
    workforce_url: str = ""
    # 知识库管理代理目标；缺失时 /v1/kb/* 返回 503 kb_not_configured。
    kb_url: str = ""
    service_token: str = ""

    llm_provider: Literal["mock", "dashscope", "openai"] = "mock"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SSA_LLM_API_KEY", "DASHSCOPE_API_KEY"),
    )
    llm_model: str = "qwen3.7-flash"
    llm_timeout_s: float = 30.0

    admin_username: str = "admin"
    admin_password: str = DEFAULT_ADMIN_PASSWORD
    settings_key: str = ""
    cookie_secure: bool = False

    solver_max_time_s: float = 30.0
    solver_workers: int = 2
    # 自动排班扫描：后台按间隔检查到期团队，为下一周期创建会话（团队默认关闭）
    autoschedule_enabled: bool = True
    autoschedule_interval_s: float = 300.0
    hitl_enabled: bool = True
    rag_enabled: bool = False
    max_review_rounds: int = 3
    artifacts_dir: str = "artifacts"

    # 调用链追踪（trace）：默认关闭，测试与本地开发保持干净；compose 通过 SSA_TRACE_ENABLED=1 开启。
    trace_enabled: bool = False
    trace_sample: float = 1.0
    # 是否把 prompt/回答等正文写入 attrs；默认只存长度，避免敏感内容落库。
    trace_store_payload: bool = False
    trace_max_attrs_chars: int = 4000
    trace_queue_max: int = 2000
    trace_batch_size: int = 100

    # 文档审计服务
    audit_port: int = 8007
    audit_isolated_dir: str = "artifacts/audit_isolated"
    audit_doc_token_budget: int = 80_000
    audit_daily_token_budget: int = 1_000_000
    audit_concurrency: int = 2
    audit_deadline_s: float = 900.0


@lru_cache
def get_settings() -> Settings:
    return Settings()


def validate_runtime_settings(settings: Settings | None = None) -> None:
    """生产环境拒绝默认凭据启动，避免把演示配置直接带上线。"""
    cfg = settings or get_settings()
    if cfg.env.strip().lower() not in PRODUCTION_ENVS:
        return
    problems: list[str] = []
    if cfg.admin_password == DEFAULT_ADMIN_PASSWORD:
        problems.append("SSA_ADMIN_PASSWORD")
    if not cfg.service_token:
        problems.append("SSA_SERVICE_TOKEN")
    if cfg.llm_provider != "mock" and not cfg.llm_api_key:
        problems.append("SSA_LLM_API_KEY")
    if problems:
        raise ConfigurationError(
            "生产环境禁止使用默认或缺失的敏感配置",
            details={"env": cfg.env, "missing_or_default": problems},
        )
