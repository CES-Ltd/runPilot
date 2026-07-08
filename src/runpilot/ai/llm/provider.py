"""LLM provider with fallback chain."""

from __future__ import annotations

import time
from collections import OrderedDict
from string import Template
from typing import Any

import structlog

from runpilot.config.schema import AIConfig
from runpilot.config.schema import LLMProvider as LLMProviderEnum

log = structlog.get_logger()

PROMPT_TEMPLATES: dict[str, str] = {
    "anomaly_explanation": (
        "Sensor $tag_id on $equipment reads $value ($unit). "
        "Normal range: $lo-$hi. Explain the likely cause and recommended action."
    ),
    "maintenance_advice": (
        "Equipment $equipment shows $symptom. "
        "History: $history. Suggest maintenance steps."
    ),
    "trend_analysis": (
        "Sensor $tag_id trend over $period: $trend_summary. "
        "Analyze and flag concerns."
    ),
}


class _LRUCache:
    def __init__(self, maxsize: int = 100) -> None:
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._maxsize = maxsize

    def get(self, key: str) -> str | None:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        return None

    def put(self, key: str, value: str) -> None:
        if key in self._cache:
            self._cache.move_to_end(key)
        else:
            if len(self._cache) >= self._maxsize:
                self._cache.popitem(last=False)
        self._cache[key] = value


class LLMService:
    def __init__(self, config: AIConfig) -> None:
        self.config = config
        self._cache = _LRUCache(maxsize=100)
        self._last_use: float = 0
        self._loaded = False

    async def generate(
        self, prompt: str, context: dict[str, Any] | None = None
    ) -> str:
        cache_key = prompt
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        self._last_use = time.monotonic()

        cfg = self.config.llm
        try:
            result = await self._call_provider(
                cfg.provider, cfg.model, prompt, cfg.temperature,
                cfg.max_tokens, cfg.timeout_s,
            )
            self._cache.put(cache_key, result)
            return result
        except Exception:
            log.warning("local_llm_failed", provider=cfg.provider.value)

        if cfg.fallback_to_cloud and cfg.cloud_provider and cfg.cloud_model:
            try:
                result = await self._call_provider(
                    cfg.cloud_provider, cfg.cloud_model, prompt,
                    cfg.temperature, cfg.max_tokens, cfg.timeout_s,
                )
                self._cache.put(cache_key, result)
                return result
            except Exception:
                log.warning("cloud_llm_failed")

        result = self._rule_based(prompt, context)
        self._cache.put(cache_key, result)
        return result

    async def _call_provider(
        self,
        provider: LLMProviderEnum,
        model: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        timeout: float,
    ) -> str:
        raise NotImplementedError("Override in tests or subclass")

    def _rule_based(
        self, prompt: str, context: dict[str, Any] | None = None
    ) -> str:
        if "anomaly" in prompt.lower() or "alarm" in prompt.lower():
            return (
                "Advisory: Sensor reading outside normal range. "
                "Check equipment status and recent maintenance logs."
            )
        if "maintenance" in prompt.lower():
            return (
                "Advisory: Schedule inspection per manufacturer guidelines. "
                "Check vibration, temperature, and lubrication."
            )
        return "Advisory: Consult equipment documentation for guidance."

    def render_template(
        self, template_name: str, **kwargs: Any
    ) -> str:
        tmpl = PROMPT_TEMPLATES.get(template_name)
        if not tmpl:
            raise KeyError(f"Unknown template: {template_name}")
        return Template(tmpl).safe_substitute(**kwargs)

    @property
    def idle_seconds(self) -> float:
        if self._last_use == 0:
            return 0
        return time.monotonic() - self._last_use
