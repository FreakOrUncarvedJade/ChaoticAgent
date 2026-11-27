from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkforceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    workforce_database_url: str = "sqlite+aiosqlite:///./workforce.db"
    orchestrator_url: str = "http://localhost:8000"
    service_token: str = ""


@lru_cache
def get_workforce_settings() -> WorkforceSettings:
    return WorkforceSettings()
