"""Tests for AI module — LLM, RAG, anomaly detection."""

from __future__ import annotations

import math

import pytest

from runpilot.ai.anomaly.detector import AnomalyDetector
from runpilot.ai.llm.provider import LLMService, _is_local, endpoint_kwargs
from runpilot.ai.rag.retriever import RAGRetriever, _cosine_sim
from runpilot.config.schema import (
    AIConfig,
    AnomalyConfig,
    EmbeddingConfig,
    LLMProviderEndpoint,
)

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

    async def _call_endpoint(self, ep, prompt):
        self.calls.append({"endpoint": ep.id, "model": ep.model})
        if _is_local(ep) and self._fail_local:
            raise ConnectionError("local unavailable")
        if not _is_local(ep) and self._fail_cloud:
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


# ── Multi-provider endpoint layer ───────────────────────────────


def test_endpoint_kwargs_styles(monkeypatch):
    monkeypatch.setenv("MMX_KEY", "sk-test")
    minimax = LLMProviderEndpoint(
        id="mmx", api_style="anthropic", model="MiniMax-M2",
        base_url="https://api.minimax.io/anthropic", api_key_env="MMX_KEY",
    )
    kw = endpoint_kwargs(minimax)
    assert kw["model"] == "anthropic/MiniMax-M2"
    assert kw["api_base"] == "https://api.minimax.io/anthropic"
    assert kw["api_key"] == "sk-test"

    azure = LLMProviderEndpoint(
        id="az", api_style="azure", model="gpt-4o-dep",
        base_url="https://x.openai.azure.com", api_version="2024-06-01",
    )
    kw = endpoint_kwargs(azure)
    assert kw["model"] == "azure/gpt-4o-dep"
    assert kw["api_version"] == "2024-06-01"

    vllm = LLMProviderEndpoint(
        id="vllm", api_style="openai", model="qwen3",
        base_url="http://10.0.0.5:8000/v1",
    )
    assert endpoint_kwargs(vllm)["model"] == "openai/qwen3"

    ollama = LLMProviderEndpoint(id="ol", api_style="ollama", model="phi3")
    assert endpoint_kwargs(ollama)["model"] == "ollama/phi3"
    assert _is_local(ollama)


def test_endpoint_kwargs_missing_key_env_raises():
    ep = LLMProviderEndpoint(
        id="x", api_style="openai", model="m", api_key_env="DOES_NOT_EXIST_123",
    )
    with pytest.raises(RuntimeError, match="DOES_NOT_EXIST_123"):
        endpoint_kwargs(ep)


def test_legacy_config_synthesized():
    cfg = AIConfig.model_validate({"llm": {
        "provider": "litellm", "model": "ollama/phi3:mini",
        "fallback_to_cloud": True,
        "cloud_provider": "anthropic", "cloud_model": "claude-haiku-4-5",
    }})
    ids = [p.id for p in cfg.llm.providers]
    assert ids == ["local", "cloud"]
    assert cfg.llm.chain == ["local", "cloud"]
    assert cfg.llm.providers[1].api_style == "anthropic"


def test_explicit_chain_order_and_validation():
    cfg = AIConfig.model_validate({"llm": {"providers": [
        {"id": "a", "api_style": "openai", "model": "m1"},
        {"id": "b", "api_style": "ollama", "model": "m2"},
    ], "chain": ["b", "a"]}})
    assert [p.id for p in cfg.llm.providers] == ["a", "b"]
    assert cfg.llm.chain == ["b", "a"]

    with pytest.raises(ValueError, match="unknown providers"):
        AIConfig.model_validate({"llm": {"providers": [
            {"id": "a", "api_style": "openai", "model": "m"},
        ], "chain": ["ghost"]}})


class ChainSpy(LLMService):
    def __init__(self, config, fail_ids=()):
        super().__init__(config)
        self.fail_ids = set(fail_ids)
        self.tried = []

    async def _call_endpoint(self, ep, prompt):
        self.tried.append(ep.id)
        if ep.id in self.fail_ids:
            raise ConnectionError(ep.id)
        return f"ok:{ep.id}"


@pytest.mark.asyncio
async def test_chain_fallback_order():
    cfg = AIConfig.model_validate({"llm": {"providers": [
        {"id": "minimax", "api_style": "anthropic", "model": "MiniMax-M2"},
        {"id": "foundry", "api_style": "azure", "model": "gpt-4o"},
        {"id": "local", "api_style": "ollama", "model": "phi3"},
    ]}})
    llm = ChainSpy(cfg, fail_ids={"minimax"})
    assert await llm.generate("hi") == "ok:foundry"
    assert llm.tried == ["minimax", "foundry"]


@pytest.mark.asyncio
async def test_chat_cloud_first_reorders_local():
    cfg = AIConfig.model_validate({"llm": {"providers": [
        {"id": "local", "api_style": "ollama", "model": "phi3"},
        {"id": "cloud", "api_style": "anthropic", "model": "claude-haiku-4-5"},
    ]}})
    llm = LLMService(cfg)
    chain = llm.resolved_chain(cloud_first=True)
    assert [p.id for p in chain] == ["cloud", "local"]
    # generate() keeps configured order
    assert [p.id for p in llm.resolved_chain()] == ["local", "cloud"]


@pytest.mark.asyncio
async def test_test_endpoint_reports():
    cfg = AIConfig.model_validate({"llm": {"providers": [
        {"id": "up", "api_style": "openai", "model": "m"},
        {"id": "down", "api_style": "openai", "model": "m"},
    ]}})
    llm = ChainSpy(cfg, fail_ids={"down"})
    ok = await llm.test_endpoint("up")
    assert ok["ok"] and "latency_ms" in ok
    bad = await llm.test_endpoint("down")
    assert not bad["ok"]
    assert not (await llm.test_endpoint("ghost"))["ok"]
