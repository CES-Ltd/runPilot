"""Tests for AI module — LLM, RAG, anomaly detection."""

from __future__ import annotations

import math

import pytest

from runpilot.ai.anomaly.detector import AnomalyDetector
from runpilot.ai.llm.provider import LLMService
from runpilot.ai.rag.retriever import RAGRetriever, _cosine_sim
from runpilot.config.schema import AIConfig, AnomalyConfig, EmbeddingConfig, LLMProvider

# ── Anomaly Detection ──────────────────────────────────────────


def test_zscore_normal():
    det = AnomalyDetector(AnomalyConfig(zscore_threshold=3.0))
    for i in range(20):
        det.detect("t1", 100 + (i % 3), float(i))
    results = det.detect("t1", 101, 20.0)
    zscores = [r for r in results if r.detector == "zscore"]
    assert len(zscores) == 1
    assert not zscores[0].is_anomaly


def test_zscore_anomaly():
    det = AnomalyDetector(AnomalyConfig(zscore_threshold=2.0))
    for i in range(30):
        det.detect("t1", 100.0 + (i % 3), float(i))
    results = det.detect("t1", 200.0, 30.0)
    zscores = [r for r in results if r.detector == "zscore"]
    assert len(zscores) == 1
    assert zscores[0].is_anomaly


def test_iqr_anomaly():
    det = AnomalyDetector(AnomalyConfig(iqr_multiplier=1.5))
    for i in range(50):
        det.detect("t1", 50 + (i % 5), float(i))
    results = det.detect("t1", 500.0, 50.0)
    iqrs = [r for r in results if r.detector == "iqr"]
    assert len(iqrs) == 1
    assert iqrs[0].is_anomaly


def test_rate_of_change():
    det = AnomalyDetector(AnomalyConfig(rate_of_change_threshold=10.0))
    det.detect("t1", 100.0, 0.0)
    results = det.detect("t1", 200.0, 1.0)
    rocs = [r for r in results if r.detector == "rate_of_change"]
    assert len(rocs) == 1
    assert rocs[0].is_anomaly
    assert rocs[0].score == pytest.approx(100.0)


def test_rate_of_change_normal():
    det = AnomalyDetector(AnomalyConfig(rate_of_change_threshold=10.0))
    det.detect("t1", 100.0, 0.0)
    results = det.detect("t1", 105.0, 1.0)
    rocs = [r for r in results if r.detector == "rate_of_change"]
    assert len(rocs) == 1
    assert not rocs[0].is_anomaly


def test_per_tag_isolation():
    det = AnomalyDetector(AnomalyConfig(zscore_threshold=3.0))
    for i in range(20):
        det.detect("t1", 100.0, float(i))
        det.detect("t2", 200.0, float(i))
    assert len(det._stats) == 2
    assert det._stats["t1"].values[-1] == 100.0
    assert det._stats["t2"].values[-1] == 200.0


# ── LLM Service ─────────────────────────────────────────────────


class MockLLM(LLMService):
    def __init__(self, responses=None, fail_local=False, fail_cloud=False):
        super().__init__(AIConfig())
        self._responses = responses or {}
        self._fail_local = fail_local
        self._fail_cloud = fail_cloud
        self.calls = []

    async def _call_provider(
        self, provider, model, prompt, temperature,
        max_tokens, timeout,
    ):
        self.calls.append({"provider": provider, "model": model})
        if provider == LLMProvider.litellm and self._fail_local:
            raise ConnectionError("local unavailable")
        if provider != LLMProvider.litellm and self._fail_cloud:
            raise ConnectionError("cloud unavailable")
        return self._responses.get(prompt, f"response to: {prompt}")


@pytest.mark.asyncio
async def test_llm_basic():
    llm = MockLLM(responses={"hello": "world"})
    assert await llm.generate("hello") == "world"


@pytest.mark.asyncio
async def test_llm_caching():
    llm = MockLLM()
    await llm.generate("test")
    await llm.generate("test")
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_llm_fallback_to_rule_based():
    llm = MockLLM(fail_local=True, fail_cloud=True)
    result = await llm.generate("anomaly detected")
    assert "Advisory" in result


@pytest.mark.asyncio
async def test_llm_template():
    llm = MockLLM()
    rendered = llm.render_template(
        "anomaly_explanation", tag_id="T1", equipment="Pump",
        value="150", unit="C", lo="50", hi="100",
    )
    assert "T1" in rendered
    assert "Pump" in rendered


def test_llm_unknown_template():
    llm = MockLLM()
    with pytest.raises(KeyError):
        llm.render_template("nonexistent")


# ── RAG Retriever ───────────────────────────────────────────────


class MockRAG(RAGRetriever):
    async def _embed(self, texts):
        embeddings = []
        for t in texts:
            h = hash(t) % 1000
            vec = [math.sin(h + i) for i in range(self.config.dimensions)]
            norm = math.sqrt(sum(x * x for x in vec))
            embeddings.append([x / norm for x in vec] if norm > 0 else vec)
        return embeddings


@pytest.mark.asyncio
async def test_rag_ingest_and_count():
    rag = MockRAG(EmbeddingConfig(dimensions=16))
    count = await rag.ingest("Short text", {"asset_id": "pump-1"})
    assert count == 1
    assert rag.doc_count == 1


@pytest.mark.asyncio
async def test_rag_query():
    rag = MockRAG(EmbeddingConfig(dimensions=16))
    await rag.ingest(
        "The motor vibration is high on pump station alpha",
        {"asset_id": "pump-1"},
    )
    await rag.ingest(
        "Temperature reading normal for compressor beta",
        {"asset_id": "comp-1"},
    )
    results = await rag.query("vibration", top_k=1)
    assert len(results) == 1
    assert "score" in results[0]


@pytest.mark.asyncio
async def test_rag_asset_filter():
    rag = MockRAG(EmbeddingConfig(dimensions=16))
    await rag.ingest("pump docs", {"asset_id": "pump-1"})
    await rag.ingest("comp docs", {"asset_id": "comp-1"})
    results = await rag.query("docs", asset_filter="pump-1")
    assert all(r["metadata"]["asset_id"] == "pump-1" for r in results)


def test_cosine_similarity():
    assert _cosine_sim([1, 0], [1, 0]) == pytest.approx(1.0)
    assert _cosine_sim([1, 0], [0, 1]) == pytest.approx(0.0)
    assert _cosine_sim([0, 0], [1, 1]) == pytest.approx(0.0)
