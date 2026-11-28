from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkforceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    workforce_database_url: str = "sqlite+aiosqlite:///./workforce.db"
    # 必须由环境变量显式提供；缺失时服务拒绝启动（fail-loud）。
    orchestrator_url: str = ""
    service_token: str = ""
    kb_url: str = ""


@lru_cache
def get_workforce_settings() -> WorkforceSettings:
    return WorkforceSettings()
