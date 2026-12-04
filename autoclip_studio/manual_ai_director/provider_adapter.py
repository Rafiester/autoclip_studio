"""Provider capability discovery and adapter reusing AutoClip Studio's SettingsStore & AIProvider."""
from __future__ import annotations

from dataclasses import dataclass
from threading import Event
from typing import Any, Callable, Protocol

from ..config import SettingsStore
from ..providers import AIProvider, ProviderError


@dataclass(frozen=True)
class ProviderCapabilities:
    provider: str
    model: str
    supports_text: bool = True
    supports_json_mode: bool = True
    supports_vision: bool = False
    max_context_tokens: int = 32_000
    max_output_tokens: int = 4096
    supports_cancellation: bool = True
    pricing_available: bool = False
    notes: str = ""


_KNOWN_VISION_PREFIXES = (
    "gemini-1.5",
    "gemini-2.0",
    "gemini-2.5",
    "gemini-3",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4-turbo",
    "claude-3",
    "claude-4",
    "qwen2-vl",
    "qwen2.5-vl",
)


def discover_provider_capabilities(provider_kind: str, model: str, base_url: str = "") -> ProviderCapabilities:
    """Conservatively classify provider/model capabilities without assuming undocumented multimodal support."""
    kind = (provider_kind or "").strip().lower()
    mdl = (model or "").strip().lower().removeprefix("models/")

    if kind == "gemini":
        vision = any(mdl.startswith(p) for p in _KNOWN_VISION_PREFIXES)
        return ProviderCapabilities(
            provider=kind,
            model=model,
            supports_text=True,
            supports_json_mode=True,
            supports_vision=vision,
            max_context_tokens=128_000,
            max_output_tokens=8192,
            supports_cancellation=True,
            pricing_available=False,
            notes="Gemini generateContent JSON mode; local request cancellation stops retries & discards late responses.",
        )

    if kind == "openai":
        vision = any(mdl.startswith(p) for p in _KNOWN_VISION_PREFIXES)
        return ProviderCapabilities(
            provider=kind,
            model=model,
            supports_text=True,
            supports_json_mode=True,
            supports_vision=vision,
            max_context_tokens=128_000,
            max_output_tokens=4096,
            supports_cancellation=True,
            pricing_available=False,
            notes="OpenAI chat/completions with automatic plain-text JSON fallback on HTTP 400.",
        )

    # Custom OpenAI-compatible endpoints: stay conservative — do NOT assume vision unless explicitly known
    vision = any(mdl.startswith(p) for p in _KNOWN_VISION_PREFIXES)
    return ProviderCapabilities(
        provider=kind or "custom",
        model=model,
        supports_text=True,
        supports_json_mode=True,  # AIProvider automatically falls back to plain-text JSON on HTTP 400
        supports_vision=vision,
        max_context_tokens=32_000,
        max_output_tokens=4096,
        supports_cancellation=True,
        pricing_available=False,
        notes=f"OpenAI-compatible endpoint ({base_url or 'unconfigured'}); conservative text-first fallback.",
    )


class DirectorProviderAdapter(Protocol):
    """Provider-independent interface for both live AutoClip Studio providers and deterministic mock fixtures."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def capabilities(self) -> ProviderCapabilities: ...

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: tuple[tuple[str, bytes], ...] = (),
        max_output_tokens: int | None = None,
        cancel_event: Event | None = None,
    ) -> tuple[str, dict[str, Any]]: ...


class LiveDirectorProvider:
    """Reuses AutoClip Studio's SettingsStore + AIProvider (no duplicate credential/HTTP layer)."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        provider_override: str = "",
        model_override: str = "",
        timeout: int = 90,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        cfg = settings.resolve_provider_config(
            provider_override.strip() or None,
            model_override=model_override.strip() or None,
        )
        self._cfg = cfg
        self._provider = AIProvider(
            kind=str(cfg["provider"]),
            api_key=str(cfg["api_key"] or ""),
            base_url=str(cfg["base_url"] or ""),
            model=str(cfg["model"] or ""),
            timeout=timeout,
            fallback_models=tuple(cfg.get("fallback_models") or ()),
            auto_fallback=bool(cfg.get("auto_fallback", False)),
            notify=notify,
        )
        self._caps = discover_provider_capabilities(
            self._provider.kind, self._provider.model, self._provider.base_url,
        )

    @property
    def provider_name(self) -> str:
        return self._provider.kind

    @property
    def model_name(self) -> str:
        return self._provider.model

    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: tuple[tuple[str, bytes], ...] = (),
        max_output_tokens: int | None = None,
        cancel_event: Event | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if images and not self._caps.supports_vision:
            raise ProviderError(
                f"Model '{self._provider.model}' on provider '{self._provider.kind}' does not advertise image input support. "
                "Switch to Text Context mode or choose a vision-capable model.",
                category="model",
            )
        return self._provider.complete_with_meta(
            system_prompt,
            user_prompt,
            images=images,
            max_output_tokens=max_output_tokens,
            cancel_event=cancel_event,
        )


class MockDirectorProvider:
    """Deterministic fixture-based provider adapter for unit, security, privacy, and E2E testing."""

    def __init__(
        self,
        responses: list[str | Exception | Callable[..., str]],
        *,
        provider: str = "mock",
        model: str = "mock-director-v1",
        supports_vision: bool = True,
        supports_json_mode: bool = True,
    ) -> None:
        self._responses = list(responses)
        self._provider_name = provider
        self._model_name = model
        self._caps = ProviderCapabilities(
            provider=provider,
            model=model,
            supports_text=True,
            supports_json_mode=supports_json_mode,
            supports_vision=supports_vision,
        )
        self.recorded_requests: list[dict[str, Any]] = []

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def model_name(self) -> str:
        return self._model_name

    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: tuple[tuple[str, bytes], ...] = (),
        max_output_tokens: int | None = None,
        cancel_event: Event | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if cancel_event and cancel_event.is_set():
            from ..process import CancelledError
            raise CancelledError("Processing cancelled")
        if images and not self._caps.supports_vision:
            raise ProviderError("Mock model does not support vision.", category="model")
        self.recorded_requests.append({
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "images_count": len(images),
            "image_sizes": [len(b) for _, b in images],
            "max_output_tokens": max_output_tokens,
        })
        if not self._responses:
            raise ProviderError("MockDirectorProvider exhausted responses.", category="response")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        text = item(system_prompt, user_prompt, images) if callable(item) else str(item)
        meta = {
            "provider": self._provider_name,
            "model": self._model_name,
            "prompt_tokens": max(1, len(user_prompt) // 4),
            "output_tokens": max(1, len(text) // 4),
            "total_tokens": max(2, (len(user_prompt) + len(text)) // 4),
            "structured_json": self._caps.supports_json_mode,
            "images_sent": len(images),
        }
        return text, meta
