"""LLM provider with a generic multi-endpoint fallback chain."""

from __future__ import annotations

import json
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from string import Template
from typing import Any

import structlog

from runpilot.config.schema import AIConfig, LLMProviderEndpoint

log = structlog.get_logger()

# api_style → litellm model prefix; litellm style = passthrough
_STYLE_PREFIX: dict[str, str] = {
    "anthropic": "anthropic/",
    "openai": "openai/",
    "azure": "azure/",
    "ollama": "ollama/",
    "litellm": "",
}


def _is_local(ep: LLMProviderEndpoint) -> bool:
    return ep.api_style == "ollama" or (
        ep.api_style == "litellm" and ep.model.startswith("ollama/")
    )


def endpoint_kwargs(ep: LLMProviderEndpoint) -> dict[str, Any]:
    """Map an endpoint config to litellm.acompletion kwargs."""
    kwargs: dict[str, Any] = {
        "model": _STYLE_PREFIX.get(ep.api_style, "") + ep.model,
    }
    if ep.base_url:
        kwargs["api_base"] = ep.base_url
    if ep.api_key is not None:  # UI-added providers: stored key wins
        kwargs["api_key"] = ep.api_key.get_secret_value()
    elif ep.api_key_env:
        key = os.environ.get(ep.api_key_env)
        if not key:
            raise RuntimeError(
                f"LLM provider {ep.id!r}: env var {ep.api_key_env} not set"
            )
        kwargs["api_key"] = key
    if ep.api_version:
        kwargs["api_version"] = ep.api_version
    if ep.extra_headers:
        kwargs["extra_headers"] = dict(ep.extra_headers)
    return kwargs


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

    def resolved_chain(self, cloud_first: bool = False) -> list[LLMProviderEndpoint]:
        """Endpoints in fallback order; cloud_first floats remote APIs
        ahead of local ones (agent turns — small local models are
        unreliable tool-callers)."""
        cfg = self.config.llm
        by_id = {p.id: p for p in cfg.providers}
        chain = [by_id[c] for c in cfg.chain]
        if cloud_first:
            chain = sorted(chain, key=_is_local)  # stable: remote, then local
        return chain

    def _params(self, ep: LLMProviderEndpoint, max_tokens: int | None = None):
        cfg = self.config.llm
        return (
            ep.temperature if ep.temperature is not None else cfg.temperature,
            ep.max_tokens or max_tokens or cfg.max_tokens,
            ep.timeout_s or cfg.timeout_s,
        )

    async def generate(
        self, prompt: str, context: dict[str, Any] | None = None
    ) -> str:
        cache_key = prompt
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        self._last_use = time.monotonic()

        for ep in self.resolved_chain():
            try:
                result = await self._call_endpoint(ep, prompt)
                self._cache.put(cache_key, result)
                return result
            except Exception as exc:
                log.warning("llm_endpoint_failed", endpoint=ep.id,
                            model=ep.model, error=str(exc))

        result = self._rule_based(prompt, context)
        self._cache.put(cache_key, result)
        return result

    async def _call_endpoint(self, ep: LLMProviderEndpoint, prompt: str) -> str:
        import litellm  # lazy: fat import, only present with the [ai] extra

        temperature, max_tokens, timeout = self._params(ep)
        resp = await litellm.acompletion(
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            num_retries=1,
            **endpoint_kwargs(ep),
        )
        return resp.choices[0].message.content or ""

    async def test_endpoint(self, endpoint_id: str) -> dict[str, Any]:
        """One tiny completion against a single endpoint — self-serve check."""
        ep = next(
            (p for p in self.config.llm.providers if p.id == endpoint_id), None
        )
        if ep is None:
            return {"ok": False, "error": f"unknown provider {endpoint_id!r}"}
        start = time.monotonic()
        try:
            await self._call_endpoint(ep, "Reply with the single word: ok")
            return {"ok": True, "latency_ms": int((time.monotonic() - start) * 1000)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Tool-calling chat (agent runtime) ─────────────────────────

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1024,
    ) -> ChatResult:
        """Walk the endpoint chain (remote-first when agent.cloud_first),
        landing on the rule-based floor when nothing is reachable."""
        self._last_use = time.monotonic()
        agent_cfg = getattr(self.config, "agent", None)
        cloud_first = agent_cfg.cloud_first if agent_cfg else True

        for ep in self.resolved_chain(cloud_first=cloud_first):
            try:
                return await self._chat_endpoint(
                    ep, messages, tools or [], max_tokens
                )
            except Exception as exc:
                log.warning("chat_endpoint_failed", endpoint=ep.id,
                            model=ep.model, error=str(exc))

        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        return ChatResult(content=self._rule_based(last_user), degraded=True)

    async def _chat_endpoint(
        self,
        ep: LLMProviderEndpoint,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> ChatResult:
        import litellm

        temperature, max_tok, timeout = self._params(ep, max_tokens)
        kwargs: dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tok,
            "timeout": timeout,
            "num_retries": 1,
            **endpoint_kwargs(ep),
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
