"""LLM provider with fallback chain."""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from string import Template
from typing import Any

import structlog

from runpilot.config.schema import AIConfig
from runpilot.config.schema import LLMProvider as LLMProviderEnum

log = structlog.get_logger()

# litellm speaks one dialect for every provider; prefix maps enum → model id
_PROVIDER_PREFIX: dict[LLMProviderEnum, str] = {
    LLMProviderEnum.ollama: "ollama/",
    LLMProviderEnum.anthropic: "anthropic/",
    LLMProviderEnum.openai: "openai/",
    LLMProviderEnum.litellm: "",  # model already fully qualified
}


def _litellm_model(provider: LLMProviderEnum, model: str) -> str:
    return _PROVIDER_PREFIX.get(provider, "") + model


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    degraded: bool = False  # rule-based floor answered (no LLM reachable)
    raw_message: dict[str, Any] | None = None

    def as_assistant_message(self) -> dict[str, Any]:
        if self.raw_message:
            return self.raw_message
        return {"role": "assistant", "content": self.content}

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
        import litellm  # lazy: fat import, only present with the [ai] extra

        resp = await litellm.acompletion(
            model=_litellm_model(provider, model),
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            num_retries=1,
        )
        return resp.choices[0].message.content or ""

    # ── Tool-calling chat (agent runtime) ─────────────────────────

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1024,
    ) -> ChatResult:
        """Cloud-first chain: Claude → local model → rule-based floor.

        Inverted order vs generate(): small local models are unreliable
        tool-callers, so the cloud goes first for agent turns.
        """
        self._last_use = time.monotonic()
        cfg = self.config.llm
        chain: list[tuple[LLMProviderEnum, str]] = []
        cloud = (
            (cfg.cloud_provider, cfg.cloud_model)
            if cfg.cloud_provider and cfg.cloud_model
            else None
        )
        local = (cfg.provider, cfg.model)
        cloud_first = getattr(self.config, "agent", None)
        cloud_first = cloud_first.cloud_first if cloud_first else True
        if cloud and cloud_first:
            chain = [cloud, local]
        elif cloud:
            chain = [local, cloud]
        else:
            chain = [local]

        for provider, model in chain:
            try:
                return await self._chat_provider(
                    provider, model, messages, tools or [],
                    cfg.temperature, max_tokens, cfg.timeout_s,
                )
            except Exception:
                log.warning("chat_provider_failed", provider=provider.value,
                            model=model)

        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        return ChatResult(content=self._rule_based(last_user), degraded=True)

    async def _chat_provider(
        self,
        provider: LLMProviderEnum,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        timeout: float,
    ) -> ChatResult:
        import litellm

        kwargs: dict[str, Any] = {
            "model": _litellm_model(provider, model),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "num_retries": 1,
        }
        if tools:
            kwargs["tools"] = tools
        resp = await litellm.acompletion(**kwargs)
        msg = resp.choices[0].message
        tool_calls = [
            ToolCall(
                id=tc.id,
                name=tc.function.name,
                args=json.loads(tc.function.arguments or "{}"),
            )
            for tc in (msg.tool_calls or [])
        ]
        return ChatResult(
            content=msg.content or "",
            tool_calls=tool_calls,
            raw_message=msg.model_dump(),
        )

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
