import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from kb_service.chunking import Chunk, chunk_markdown


class Embedder(Protocol):
    dimension: int

    def encode(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class KbIndex:
    chunks: list[Chunk]
    vectors: np.ndarray
    corpus_version: str
    semantic_available: bool
    embed_model: str = ""


def corpus_version(chunks: list[Chunk]) -> str:
    if not chunks:
        return "empty"
    digest = hashlib.sha256()
    for chunk in sorted(chunks, key=lambda item: item.chunk_id):
        digest.update(chunk.chunk_id.encode("utf-8"))
        digest.update(chunk.content.encode("utf-8"))
    return digest.hexdigest()[:8]


def load_corpus(dir_path: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    if not dir_path.is_dir():
        return chunks
    for path in sorted(dir_path.rglob("*.md")):
        source = path.relative_to(dir_path).as_posix()
        chunks.extend(chunk_markdown(source, path.read_text(encoding="utf-8")))
    return chunks


def build_index(chunks: list[Chunk], embedder: Embedder | None) -> KbIndex:
    version = corpus_version(chunks)
    model_name = getattr(embedder, "model_name", "")
    if embedder is None or not chunks:
        return KbIndex(chunks, np.zeros((0, 0), dtype=np.float32), version, False, model_name)
    matrix = np.asarray(embedder.encode([chunk.content for chunk in chunks]), dtype=np.float32)
    expected = (len(chunks), embedder.dimension)
    if matrix.shape != expected:
        raise ValueError(f"embedder returned shape {matrix.shape}, expected {expected}")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return KbIndex(chunks, matrix / norms, version, True, model_name)


def save_index(index: KbIndex, dir_path: Path) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "chunks.json").write_text(
        json.dumps(
            [
                {
                    "chunk_id": chunk.chunk_id,
                    "content": chunk.content,
                    "source": chunk.source,
                    "heading": chunk.heading,
                }
                for chunk in index.chunks
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    np.save(dir_path / "embeddings.npy", index.vectors)
    (dir_path / "manifest.json").write_text(
        json.dumps(
            {
                "corpus_version": index.corpus_version,
                "semantic_available": index.semantic_available,
                "embed_model": index.embed_model,
                "chunks": len(index.chunks),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def load_index(dir_path: Path) -> KbIndex | None:
    chunks_file = dir_path / "chunks.json"
    manifest_file = dir_path / "manifest.json"
    if not chunks_file.is_file() or not manifest_file.is_file():
        return None
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    raw = json.loads(chunks_file.read_text(encoding="utf-8"))
    chunks = [Chunk(**item) for item in raw]
    vectors_file = dir_path / "embeddings.npy"
    vectors = np.load(vectors_file) if vectors_file.is_file() else np.zeros((0, 0), dtype=np.float32)
    manifest_chunks = manifest.get("chunks")
    aligned = (
        vectors.ndim == 2
        and len(chunks) > 0
        and vectors.shape[0] == len(chunks)
        and vectors.shape[1] > 0
        and (manifest_chunks is None or int(manifest_chunks) == len(chunks))
    )
    if not aligned:
        vectors = np.zeros((0, 0), dtype=np.float32)
    return KbIndex(
        chunks=chunks,
        vectors=vectors,
        corpus_version=str(manifest.get("corpus_version") or "empty"),
        semantic_available=aligned,
        embed_model=str(manifest.get("embed_model") or ""),
    )