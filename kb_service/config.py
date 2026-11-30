from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class KbSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SSA_", extra="ignore")

    kb_corpus_dir: str = "docs/sop"
    kb_index_dir: str = "kb_index"
    # 员工制度问答使用独立语料与索引，避免与管理端 SOP 混检。
    kb_employee_corpus_dir: str = "docs/employee"
    kb_employee_index_dir: str = "kb_index_employee"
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