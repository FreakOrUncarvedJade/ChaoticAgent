import tomllib
from pathlib import Path


def test_rag_extra_declares_required_packages():
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    rag = data["project"]["optional-dependencies"]["rag"]
    joined = " ".join(rag)
    assert "sentence-transformers" in joined
    assert "torch" in joined
    assert "jieba" in joined
    assert "sentencepiece" in joined


def test_kb_service_is_packaged():
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    include = data["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "kb_service*" in include


def test_audit_service_is_packaged():
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    include = data["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "audit_service*" in include


def test_model_dirs_are_gitignored():
    text = Path(".gitignore").read_text(encoding="utf-8")
    assert "BAAI--bge-small-zh-v1.5/" in text
    assert "bge-reranker-v2-m3/" in text
    assert "kb_index/" in text