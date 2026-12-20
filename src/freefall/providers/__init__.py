"""Provider registry: "vendor:model" -> Provider instance (lazy imports)."""

from __future__ import annotations

import importlib
import inspect
import os
from typing import Any, AsyncIterator, Sequence

from ..config import Config, ConfigError, split_spec
from .base import Frame, Message, Provider, ProviderError, StreamTiming, ToolSpec

__all__ = [
    "get_provider",
    "get_provider_with_fallbacks",
    "FallbackProvider",
    "VENDORS",
    "Provider",
    "Message",
    "Frame",
    "ToolSpec",
    "StreamTiming",
    "ProviderError",
]

# vendor alias -> module name inside freefall.providers
VENDORS: dict[str, str] = {
    "openai": "openai_responses",
    "openai-responses": "openai_responses",
    "openai-realtime": "openai_realtime",
    "realtime": "openai_realtime",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "gemini-live": "gemini_live",
    "gemini-computer-use": "gemini_computer_use",
    "groq": "openai_compatible",
    "nvidia": "openai_compatible",
    "openrouter": "openrouter",
    "deepseek": "deepseek",
    "vercel": "vercel",
    "openai-compatible": "openai_compatible",
    "ollama": "openai_compatible",
    "lmstudio": "openai_compatible",
    "vllm": "openai_compatible",
    "chatgpt": "chatgpt",
    "codex": "chatgpt",
    "fake": "fake",
}


def instantiate(module: Any, suffix: str, rest: str, config: Config, **extra: Any) -> Any:
    """Call module.create(rest, config) or fall back to a `*<suffix>` class."""
    create = getattr(module, "create", None)
    if callable(create):
        return create(rest, config, **extra) if extra else create(rest, config)
    for _, cls in inspect.getmembers(module, inspect.isclass):
        if cls.__module__ == module.__name__ and cls.__name__.endswith(suffix):
            params = inspect.signature(cls).parameters
            kwargs: dict[str, Any] = {}
            if "model" in params:
                kwargs["model"] = rest
            if "config" in params:
                kwargs["config"] = config
            kwargs.update({k: v for k, v in extra.items() if k in params})
            return cls(**kwargs)
    raise ValueError(f"{module.__name__} has no create() or *{suffix} class")


def get_provider(spec: str, config: Config | None = None) -> Provider:
    config = config or Config()
    vendor, model = split_spec(spec)
    mod_name = VENDORS.get(vendor)
    if mod_name is None:
        raise ConfigError(f"unknown provider vendor {vendor!r}; known: {', '.join(sorted(VENDORS))}")
    if not model and vendor not in ("fake", "chatgpt", "codex"):  # chatgpt: = Codex's default model
        raise ConfigError(f"provider spec {spec!r} needs a model, e.g. {vendor}:<model>")
    try:
        module = importlib.import_module(f"{__name__}.{mod_name}")
    except ModuleNotFoundError as exc:
        raise ConfigError(f"provider {vendor!r} is not available in this build ({exc.name})") from exc
    extra = {"vendor": vendor} if mod_name == "openai_compatible" else {}
    return instantiate(module, "Provider", model, config, **extra)


def _is_failover_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "429",
            "quota",
            "resource_exhausted",
            "rate limit",
            "rate_limit",
            "too many requests",
            "404",
            "503",
            "overloaded",
            "temporarily unavailable",
            "timeout",
            "timed out",
        )
    )


class FallbackProvider:
    """Wraps a primary provider with automatic free-cloud failover on 429/quota/outage."""

    supports_images = True
    supports_audio_in = False

    def __init__(self, primary: Provider, fallbacks: list[Provider]):
        self.providers = [primary, *fallbacks]
        self._active = primary
        self.name = primary.name
        self.coordinate_space = getattr(primary, "coordinate_space", "pixels")
        self.timing = getattr(primary, "timing", StreamTiming())

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        last_exc: Exception | None = None
        for idx, prov in enumerate(self.providers):
            yielded = False
            try:
                self._active = prov
                self.name = prov.name
                self.coordinate_space = getattr(prov, "coordinate_space", "pixels")
                async for chunk in prov.stream(messages, images=images, tools=tools, max_tokens=max_tokens):
                    yielded = True
                    self.timing = getattr(prov, "timing", self.timing)
                    yield chunk
                self.timing = getattr(prov, "timing", self.timing)
                return
            except Exception as exc:
                last_exc = exc
                if yielded or idx + 1 >= len(self.providers) or not _is_failover_error(exc):
                    raise
        if last_exc is not None:
            raise last_exc


def get_provider_with_fallbacks(spec: str, config: Config | None = None) -> Provider:
    """Build `spec`, automatically wrapping with `FREEFALL_FALLBACK_PROVIDERS` when configured."""
    cfg = config or Config()
    primary = get_provider(spec, cfg)
    raw = os.environ.get("FREEFALL_FALLBACK_PROVIDERS", "").strip()
    if not raw or spec.startswith("fake:"):
        return primary
    backups: list[Provider] = []
    seen = {spec}
    for item in raw.split(","):
        alt = item.strip()
        if not alt or alt in seen:
            continue
        seen.add(alt)
        try:
            backups.append(get_provider(alt, cfg))
        except Exception:
            continue
    return FallbackProvider(primary, backups) if backups else primary
