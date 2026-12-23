"""Local text embeddings (fastembed, CPU). No API key and the same input gives the same vector."""

from collections.abc import Iterable
from functools import lru_cache

from app.config import settings

DIMENSIONS = 384


@lru_cache(maxsize=1)
def _model():
    from fastembed import TextEmbedding  # imported late: loading onnxruntime is slow

    return TextEmbedding(settings.embedding_model, cache_dir=settings.embedding_cache_dir)


def to_pgvector(vector: Iterable[float]) -> str:
    return "[" + ",".join(f"{value:.7g}" for value in vector) + "]"


def embed_documents(texts: list[str]) -> list[str]:
    return [to_pgvector(vector) for vector in _model().embed(texts)]


@lru_cache(maxsize=512)
def embed_query(text: str) -> str:
    return to_pgvector(next(iter(_model().query_embed(text))))


if __name__ == "__main__":  # used by the Dockerfile to bake the model into the image
    embed_query("warm up")
