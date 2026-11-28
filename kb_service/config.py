from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class KbSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    kb_corpus_dir: str = "docs/sop"
    kb_index_dir: str = "kb_index"
    kb_model_dir: str = "."
    kb_embed_model: str = "BAAI--bge-small-zh-v1.5"
    kb_rerank_model: str = "bge-reranker-v2-m3"
    kb_device: str = "cpu"
    kb_top_k: int = 5
    kb_require_models: bool = False
    service_token: str = ""


@lru_cache
def get_kb_settings() -> KbSettings:
    return KbSettings()