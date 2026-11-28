import math
from pathlib import Path

from kb_service.config import KbSettings
from kb_service.rerank import NoopReranker


class BgeEmbedder:
    dimension = 512

    def __init__(self, model_path: str, device: str = "cpu") -> None:
        from sentence_transformers import SentenceTransformer

        self.model_name = model_path
        self.model = SentenceTransformer(model_path, device=device)

    def encode(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, normalize_embeddings=True).tolist()


class BgeReranker:
    available = True

    def __init__(self, model_path: str, device: str = "cpu") -> None:
        from sentence_transformers import CrossEncoder

        self.model = CrossEncoder(model_path, device=device)

    def rerank(self, query: str, candidates: list[dict], top_k: int) -> list[dict]:
        if not candidates:
            return []
        pairs = [(query, str(item.get("content", ""))) for item in candidates]
        raw = self.model.predict(pairs)
        scored = []
        for item, value in zip(candidates, raw):
            score = 1.0 / (1.0 + math.exp(-float(value)))
            scored.append({**item, "rerank_score": round(score, 4)})
        scored.sort(key=lambda item: item["rerank_score"], reverse=True)
        return scored[:top_k]


def build_models(settings: KbSettings):
    root = Path(settings.kb_model_dir)
    embed_path = root / settings.kb_embed_model
    rerank_path = root / settings.kb_rerank_model
    if not embed_path.is_dir() or not rerank_path.is_dir():
        if settings.kb_require_models:
            raise RuntimeError(
                f"知识库模型缺失：{embed_path} 或 {rerank_path}；"
                "安装 .[rag] 并设置 SSA_KB_MODEL_DIR"
            )
        return None, NoopReranker()
    return (
        BgeEmbedder(str(embed_path), settings.kb_device),
        BgeReranker(str(rerank_path), settings.kb_device),
    )