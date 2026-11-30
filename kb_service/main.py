import hmac
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from common.errors import NotFoundError, SsaError, ValidationError
from kb_service.config import get_kb_settings
from kb_service.index import build_index, load_corpus, load_index, save_index
from kb_service.retrieval import Retriever
from kb_service.runtime import build_models


class ServiceTokenNotConfigured(SsaError):
    code, http_status = "service_token_not_configured", 503


class ServiceTokenInvalid(SsaError):
    code, http_status = "service_token_invalid", 401


class SearchIn(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=3)
    original_query: str = ""
    top_k: int | None = Field(default=None, ge=1, le=10)


class DocumentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=200_000)


def _corpus_dir() -> Path:
    return Path(get_kb_settings().kb_corpus_dir)


def _document_path(name: str) -> Path:
    # 只允许语料根目录下的 .md 文件，阻断路径穿越与子目录写入。
    if (
        not name.endswith(".md")
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or Path(name).name != name
    ):
        raise ValidationError("文档名必须是不含路径的 .md 文件名")
    return _corpus_dir() / name


def _documents(retriever: Retriever) -> list[dict]:
    dir_path = _corpus_dir()
    if not dir_path.is_dir():
        return []
    counts: dict[str, int] = {}
    for chunk in retriever.index.chunks:
        counts[chunk.source] = counts.get(chunk.source, 0) + 1
    documents = []
    for path in sorted(dir_path.rglob("*.md")):
        name = path.relative_to(dir_path).as_posix()
        stat = path.stat()
        documents.append(
            {
                "name": name,
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                "chunks": counts.get(name, 0),
                "indexed": name in counts,
            }
        )
    return documents


async def require_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_kb_settings().service_token
    if not expected:
        raise ServiceTokenNotConfigured("服务令牌未配置")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise ServiceTokenInvalid("服务令牌无效")


def _rerank_available(retriever: Retriever) -> bool:
    """重排可用性以 Retriever 的运行时状态为准：重排失败后它会翻转为 False。"""
    flag = getattr(retriever, "rerank_available", None)
    if flag is not None:
        return bool(flag)
    reranker = getattr(retriever, "reranker", None)
    return bool(reranker and getattr(reranker, "available", False))


def _rebuild(app: FastAPI) -> dict:
    settings = get_kb_settings()
    chunks = load_corpus(Path(settings.kb_corpus_dir))
    index = build_index(chunks, app.state.embedder)
    save_index(index, Path(settings.kb_index_dir))
    reranker = getattr(app.state, "reranker", None)
    retriever = Retriever(index, embedder=app.state.embedder, reranker=reranker)
    app.state.retriever = retriever
    return {
        "chunks": len(index.chunks),
        "corpus_version": index.corpus_version,
        "semantic_available": index.semantic_available,
        "rerank_available": _rerank_available(retriever),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_kb_settings()
    embedder, reranker = build_models(settings)
    app.state.embedder = embedder
    app.state.reranker = reranker
    cached = load_index(Path(settings.kb_index_dir))
    chunks = load_corpus(Path(settings.kb_corpus_dir))
    expected_version = build_index(chunks, None).corpus_version
    expected_model = getattr(embedder, "model_name", "")
    reusable = (
        cached is not None
        and cached.corpus_version == expected_version
        and cached.embed_model == expected_model
        # 没有 embedder 时，缓存索引必须保持纯关键词，不能冒充语义可用
        and (embedder is not None or not cached.semantic_available)
    )
    if reusable:
        app.state.retriever = Retriever(cached, embedder=embedder, reranker=reranker)
    else:
        _rebuild(app)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="SSA KB", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(SsaError)
    async def _handler(_request: Request, exc: SsaError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))

    @app.get("/healthz", dependencies=[Depends(require_token)])
    async def healthz(request: Request) -> dict:
        retriever: Retriever = request.app.state.retriever
        return {
            "status": "ok",
            "corpus_version": retriever.index.corpus_version,
            "semantic_available": retriever.index.semantic_available,
            "rerank_available": _rerank_available(retriever),
            "chunks": len(retriever.index.chunks),
        }

    @app.post("/internal/kb/search", dependencies=[Depends(require_token)])
    async def search(body: SearchIn, request: Request) -> dict:
        retriever: Retriever = request.app.state.retriever
        settings = get_kb_settings()
        hits = retriever.search(
            body.queries,
            original_query=body.original_query or body.queries[0],
            top_k=body.top_k or settings.kb_top_k,
        )
        return {
            "hits": hits,
            "corpus_version": retriever.index.corpus_version,
            "semantic_available": retriever.index.semantic_available,
            "rerank_available": _rerank_available(retriever),
        }

    @app.post("/internal/kb/reindex", dependencies=[Depends(require_token)])
    async def reindex(request: Request) -> dict:
        return _rebuild(request.app)

    @app.get("/internal/kb/documents", dependencies=[Depends(require_token)])
    async def list_documents(request: Request) -> dict:
        retriever: Retriever = request.app.state.retriever
        return {
            "documents": _documents(retriever),
            "corpus_version": retriever.index.corpus_version,
            "semantic_available": retriever.index.semantic_available,
            "rerank_available": _rerank_available(retriever),
            "chunks": len(retriever.index.chunks),
        }

    @app.post("/internal/kb/documents", dependencies=[Depends(require_token)])
    async def upload_document(body: DocumentIn, request: Request) -> dict:
        path = _document_path(body.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再原子替换，避免重建索引时读到半截内容。
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(body.content, encoding="utf-8")
        tmp.replace(path)
        return {"name": body.name, **_rebuild(request.app)}

    @app.delete("/internal/kb/documents/{name}", dependencies=[Depends(require_token)])
    async def delete_document(name: str, request: Request) -> dict:
        path = _document_path(name)
        if not path.is_file():
            raise NotFoundError("文档不存在", details={"name": name})
        path.unlink()
        return {"name": name, **_rebuild(request.app)}

    return app


app = create_app()