"""Lightweight shared provider contract, response model, and strict pricing helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderError(RuntimeError):
    """Structured error raised or reported by an LLM provider adapter."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status_code: int | None = None,
        error_type: str = "provider_error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.error_type = error_type


@dataclass(frozen=True)
class ProviderCapabilities:
    provider_name: str
    supports_structured_json: bool = False
    supports_system_instruction: bool = True
    retry_policy: str = "zero_automatic_retries"


@dataclass(frozen=True)
class ProviderRequest:
    model: str
    messages: list[dict[str, str]]
    max_tokens: int
    structured: bool = False
    temperature: float | None = None


@dataclass
class ProviderResponse:
    """Normalized provider response preserving missing token usage & unknown pricing explicitly."""

    ok: bool
    provider: str
    requested_model: str
    actual_model: str = ""
    raw_text: str = ""
    finish_reason: str = ""
    http_status: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    token_usage_available: bool = False
    pricing_known: bool = False
    estimated_cost_usd: float | None = None
    error: str = ""
    error_type: str = ""
    raw_metadata: dict[str, Any] = field(default_factory=dict)


class BaseLLMProvider(Protocol):
    """Minimal Protocol shared by independent LLM provider adapters."""

    name: str
    capabilities: ProviderCapabilities

    def estimate_worst_case_cost(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> tuple[int, float | None]: ...

    def estimate_actual_cost(
        self,
        model: str,
        prompt_tokens: int | None,
        completion_tokens: int | None,
    ) -> float | None: ...

    def complete(self, request: ProviderRequest) -> ProviderResponse: ...


def estimate_prompt_tokens_heuristic(messages: list[dict[str, str]]) -> int:
    """Conservative worst-case input token estimate (2.5 chars/token) for pre-call ceiling checks."""
    total_chars = sum(len(str(m.get("content") or "")) for m in messages)
    return max(1, int(total_chars / 2.5))


def calculate_cost_usd(
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    pricing_map: Mapping[str, tuple[float, float]],
) -> float | None:
    """Compute exact USD cost ONLY when BOTH verified pricing and token usage are known."""
    if prompt_tokens is None or completion_tokens is None:
        return None
    if isinstance(prompt_tokens, bool) or isinstance(completion_tokens, bool):
        return None
    rates = pricing_map.get(model)
    if not rates:
        return None
    in_rate, out_rate = rates
    return round((int(prompt_tokens) * in_rate + int(completion_tokens) * out_rate) / 1_000_000.0, 8)


def calculate_worst_case_cost_usd(
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    pricing_map: Mapping[str, tuple[float, float]],
) -> tuple[int, float | None]:
    """Compute worst-case cost before sending a request; returns None cost if pricing is unknown."""
    est_prompt = estimate_prompt_tokens_heuristic(messages)
    rates = pricing_map.get(model)
    if not rates:
        return est_prompt, None
    in_rate, out_rate = rates
    worst = round((est_prompt * in_rate + int(max_tokens) * out_rate) / 1_000_000.0, 8)
    return est_prompt, worst
