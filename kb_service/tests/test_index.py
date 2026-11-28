from pathlib import Path

import numpy as np
import pytest

from kb_service.chunking import chunk_markdown
from kb_service.index import build_index, load_index, save_index


class FakeEmbedder:
    dimension = 4

    def encode(self, texts):
        out = []
        for text in texts:
            vec = [0.0] * 4
            for i, ch in enumerate(text):
                vec[i % 4] += (ord(ch) % 7) + 1
            out.append(vec)
        return out


def _chunks():
    return chunk_markdown("a.md", "# A\n\n## 一\n\n客诉受理\n\n## 二\n\n升级路径")


def test_build_index_without_embedder_is_keyword_only():
    index = build_index(_chunks(), None)
    assert index.semantic_available is False
    assert index.vectors.shape[0] == 0


def test_build_index_normalizes_vectors():
    index = build_index(_chunks(), FakeEmbedder())
    assert index.semantic_available is True
    norms = np.linalg.norm(index.vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


def test_save_and_load_roundtrip(tmp_path: Path):
    index = build_index(_chunks(), FakeEmbedder())
    save_index(index, tmp_path)
    loaded = load_index(tmp_path)
    assert loaded is not None
    assert loaded.corpus_version == index.corpus_version
    assert len(loaded.chunks) == len(index.chunks)
    assert np.allclose(loaded.vectors, index.vectors)


def test_corpus_version_changes_with_content():
    first = build_index(_chunks(), None).corpus_version
    second = build_index(chunk_markdown("a.md", "# A\n\n## 一\n\n不同内容"), None).corpus_version
    assert first != second


def test_build_index_rejects_mismatched_embedder():
    class ShortEmbedder:
        dimension = 4

        def encode(self, texts):
            return [[1.0, 0.0, 0.0, 0.0]]

    chunks = _chunks()
    assert len(chunks) == 2
    with pytest.raises(ValueError):
        build_index(chunks, ShortEmbedder())


def test_load_index_without_vectors_is_keyword_only(tmp_path: Path):
    index = build_index(_chunks(), FakeEmbedder())
    save_index(index, tmp_path)
    (tmp_path / "embeddings.npy").unlink()
    loaded = load_index(tmp_path)
    assert loaded is not None
    assert loaded.semantic_available is False
    assert loaded.vectors.shape == (0, 0)