"""RAG retriever — in-memory vector store with cosine similarity."""

from __future__ import annotations

import math
from typing import Any

import structlog

from runpilot.config.schema import EmbeddingConfig

log = structlog.get_logger()


def _cosine_sim(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        start = end - overlap
    return chunks


class RAGRetriever:
    def __init__(self, config: EmbeddingConfig) -> None:
        self.config = config
        self._store: list[dict[str, Any]] = []
        self._model: Any = None

    async def ingest(self, text: str, metadata: dict[str, Any] | None = None) -> int:
        chunks = _chunk_text(text, chunk_size=500, overlap=50)
        embeddings = await self._embed(chunks)
        count = 0
        for chunk, emb in zip(chunks, embeddings):
            self._store.append({
                "text": chunk,
                "embedding": emb,
                "metadata": metadata or {},
            })
            count += 1
        log.info("rag_ingested", chunks=count)
        return count

    async def query(
        self,
        question: str,
        asset_filter: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        q_emb = (await self._embed([question]))[0]
        scored = []
        for doc in self._store:
            if asset_filter and doc["metadata"].get("asset_id") != asset_filter:
                continue
            sim = _cosine_sim(q_emb, doc["embedding"])
            scored.append((sim, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {"text": doc["text"], "score": score, "metadata": doc["metadata"]}
            for score, doc in scored[:top_k]
        ]

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        import asyncio

        if self._model is None:
            # lazy: sentence-transformers drags in torch; only load on use
            from sentence_transformers import SentenceTransformer

            self._model = await asyncio.to_thread(
                SentenceTransformer, self.config.model_name
            )
        embeddings = await asyncio.to_thread(
            self._model.encode, texts, batch_size=self.config.batch_size
        )
        return [list(map(float, e)) for e in embeddings]

    async def ingest_dir(self, knowledge_dir: str | Any) -> int:
        """Ingest every .md/.txt under knowledge_dir (skills/ excluded —
        skills are indexed via the system prompt, not RAG)."""
        from pathlib import Path

        total = 0
        root = Path(knowledge_dir)
        if not root.is_dir():
            return 0
        for path in sorted(root.rglob("*")):
            if path.suffix not in (".md", ".txt") or "skills" in path.parts:
                continue
            try:
                total += await self.ingest(
                    path.read_text(errors="replace"),
                    metadata={"source": path.name},
                )
            except Exception:
                log.exception("rag_ingest_failed", file=str(path))
        return total

    @property
    def doc_count(self) -> int:
        return len(self._store)
