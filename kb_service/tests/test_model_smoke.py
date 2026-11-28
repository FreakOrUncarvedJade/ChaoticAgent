import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("SSA_KB_MODEL_SMOKE") != "1", reason="需要本地模型与 SSA_KB_MODEL_SMOKE=1"
)


def test_local_models_can_embed_and_rerank():
    from kb_service.runtime import BgeEmbedder, BgeReranker

    root = Path(".")
    embedder = BgeEmbedder(str(root / "BAAI--bge-small-zh-v1.5"), "cpu")
    vectors = embedder.encode(["客诉怎么升级", "交接班要记录什么"])
    assert len(vectors) == 2
    assert len(vectors[0]) == 512

    reranker = BgeReranker(str(root / "bge-reranker-v2-m3"), "cpu")
    hits = reranker.rerank(
        "客诉怎么升级",
        [
            {"chunk_id": "a", "content": "普通客诉由值班主管处理"},
            {"chunk_id": "b", "content": "交接班记录现金与钥匙"},
        ],
        top_k=1,
    )
    assert hits[0]["chunk_id"] == "a"
    assert 0.0 <= hits[0]["rerank_score"] <= 1.0