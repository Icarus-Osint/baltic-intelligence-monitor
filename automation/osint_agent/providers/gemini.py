"""Independent Gemini SDK provider adapter (lazy SDK import, zero retries, zero Mistral dependencies)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from dotenv import load_dotenv

from ..config import ProjectSettings, load_env_secret, load_settings
from ..config_loader import load_pricing_config
from ..http_client import build_gemini_http_options
from ..logging_utils import redact_text
from .base import (
    ProviderCapabilities,
    ProviderRequest,
    ProviderResponse,
    calculate_cost_usd,
    calculate_worst_case_cost_usd,
)


def _normalize_finish_reason(raw_finish: Any, *, has_text: bool) -> str:
    if raw_finish is None:
        return "stop" if has_text else ""
    text = str(getattr(raw_finish, "name", None) or getattr(raw_finish, "value", None) or raw_finish).strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    low = text.lower()
    if low in ("stop", "finish_reason_stop"):
        return "stop"
    if low in ("max_tokens", "length"):
        return "length"
    return low


def _extract_optional_int(obj: Any, attr_name: str) -> int | None:
    if obj is None:
        return None
    val = obj.get(attr_name) if isinstance(obj, Mapping) else getattr(obj, attr_name, None)
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    return None


def _split_gemini_messages(messages: list[dict[str, str]]) -> tuple[str | None, str]:
    sys_parts: list[str] = []
    user_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user").strip().lower()
        content = str(msg.get("content") or "")
        if not content:
            continue
        if role == "system":
            sys_parts.append(content)
        else:
            user_parts.append(content)
    system_instruction = "\n\n".join(sys_parts).strip() or None
    user_content = "\n\n".join(user_parts)
    return system_instruction, user_content


class GeminiProvider:
    """Self-contained Gemini SDK adapter with lazy SDK loading and explicit retry=1 disabling."""

    name = "gemini"
    capabilities = ProviderCapabilities(
        provider_name="gemini",
        supports_structured_json=True,
        supports_system_instruction=True,
        retry_policy="zero_automatic_retries",
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        settings: ProjectSettings | None = None,
        timeout_ms: int | None = None,
        pricing_map: Mapping[str, tuple[float, float]] | None = None,
        genai_module: Any = None,
        load_dotenv_fn: Callable[..., Any] = load_dotenv,
        allow_env_lookup: bool = True,
    ) -> None:
        self._settings = settings or load_settings()
        resolved_key = (api_key or "").strip()
        if not resolved_key and allow_env_lookup:
            resolved_key = load_env_secret(
                "GEMINI_API_KEY",
                env_file=self._settings.env_file,
                load_dotenv_fn=load_dotenv_fn,
            )
        self._api_key = resolved_key
        self.timeout_ms = timeout_ms if timeout_ms is not None else self._settings.gemini_timeout_ms
        if pricing_map is not None:
            self.pricing_map: dict[str, tuple[float, float]] = dict(pricing_map)
        else:
            try:
                self.pricing_map = dict(load_pricing_config(self._settings.config_dir).model_pricing_per_m)
            except Exception:
                self.pricing_map = {}
        self._genai_module = genai_module

    @property
    def has_credentials(self) -> bool:
        return bool(self._api_key)

    def estimate_worst_case_cost(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> tuple[int, float | None]:
        return calculate_worst_case_cost_usd(model, messages, max_tokens, self.pricing_map)

    def estimate_actual_cost(
        self,
        model: str,
        prompt_tokens: int | None,
        completion_tokens: int | None,
    ) -> float | None:
        return calculate_cost_usd(model, prompt_tokens, completion_tokens, self.pricing_map)

    def _resolve_genai_and_types(self) -> tuple[Any, Any | None]:
        genai_mod = self._genai_module
        if genai_mod is None:
            from google import genai as real_genai

            genai_mod = real_genai

        types_mod = getattr(genai_mod, "types", None)
        if types_mod is None:
            try:
                from google.genai import types as real_types

                types_mod = real_types
            except ImportError:
                types_mod = None
        return genai_mod, types_mod

    def _build_http_options(self, types_mod: Any | None) -> Any:
        if int(self._settings.gemini_max_retries) != 0:
            raise ValueError("Gemini SDK automatic retries must remain disabled (gemini_max_retries=0 -> attempts=1).")
        attempts = 1 + int(self._settings.gemini_max_retries)
        if types_mod is not None and hasattr(types_mod, "HttpOptions") and hasattr(types_mod, "HttpRetryOptions"):
            return types_mod.HttpOptions(
                timeout=self.timeout_ms,
                retry_options=types_mod.HttpRetryOptions(attempts=attempts),
            )
        return build_gemini_http_options(self.timeout_ms)

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        if not self._api_key:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=None,
                pricing_known=(request.model in self.pricing_map),
                error="GEMINI_API_KEY is missing or empty.",
                error_type="missing_credentials",
            )

        secrets = [self._api_key]
        try:
            genai_mod, types_mod = self._resolve_genai_and_types()
            if genai_mod is None or not hasattr(genai_mod, "Client"):
                raise ImportError("google.genai Client is unavailable")
        except ImportError as exc:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=None,
                pricing_known=(request.model in self.pricing_map),
                error=redact_text(
                    "Optional Gemini SDK ('google-genai') is missing. "
                    "Install with 'pip install -r automation/requirements-gemini.txt' "
                    "(note: collection-only, Mistral, and CSV QA work with requirements-core.txt). "
                    f"Details: {exc}",
                    secrets,
                ),
                error_type="missing_sdk",
            )

        try:
            http_options = self._build_http_options(types_mod)
        except ImportError as exc:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=None,
                pricing_known=(request.model in self.pricing_map),
                error=redact_text(f"Gemini SDK HTTP options unavailable: {exc}", secrets),
                error_type="missing_sdk",
            )

        system_instruction, user_content = _split_gemini_messages(request.messages)
        gen_config = None
        if request.structured:
            if types_mod is None or not hasattr(types_mod, "GenerateContentConfig"):
                return ProviderResponse(
                    ok=False,
                    provider=self.name,
                    requested_model=request.model,
                    actual_model=request.model,
                    http_status=None,
                    pricing_known=(request.model in self.pricing_map),
                    error="Gemini GenerateContentConfig is unavailable for structured JSON mode.",
                    error_type="structured_output_unsupported",
                )
            temp = request.temperature if request.temperature is not None else 0.0
            try:
                config_kwargs: dict[str, Any] = {
                    "temperature": temp,
                    "max_output_tokens": request.max_tokens,
                    "response_mime_type": "application/json",
                }
                if system_instruction:
                    config_kwargs["system_instruction"] = system_instruction
                gen_config = types_mod.GenerateContentConfig(**config_kwargs)
            except Exception as exc:
                return ProviderResponse(
                    ok=False,
                    provider=self.name,
                    requested_model=request.model,
                    actual_model=request.model,
                    http_status=None,
                    pricing_known=(request.model in self.pricing_map),
                    error=redact_text(f"Structured output configuration rejected: {exc}", secrets),
                    error_type="structured_output_unsupported",
                )

        try:
            client = genai_mod.Client(api_key=self._api_key, http_options=http_options)
            if request.structured:
                response = client.models.generate_content(
                    model=request.model,
                    contents=user_content,
                    config=gen_config,
                )
            else:
                response = client.models.generate_content(
                    model=request.model,
                    contents=user_content,
                )
        except Exception as exc:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=None,
                pricing_known=(request.model in self.pricing_map),
                error=redact_text(f"{type(exc).__name__}: {exc}", secrets),
                error_type="provider_exception",
                raw_metadata={"exception": exc},
            )

        raw_text_val = getattr(response, "text", None)
        raw_text = str(raw_text_val).strip() if isinstance(raw_text_val, str) else ""
        if not raw_text:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=200,
                pricing_known=(request.model in self.pricing_map),
                error="Gemini returned an empty response.",
                error_type="empty_response",
            )

        actual_model = str(getattr(response, "model_version", None) or request.model).strip() or request.model

        raw_finish = None
        candidates = getattr(response, "candidates", None)
        if isinstance(candidates, (list, tuple)) and candidates:
            first = candidates[0]
            raw_finish = first.get("finish_reason") if isinstance(first, Mapping) else getattr(first, "finish_reason", None)
        finish_reason = _normalize_finish_reason(raw_finish, has_text=bool(raw_text))

        usage_meta = getattr(response, "usage_metadata", None)
        p_tok = _extract_optional_int(usage_meta, "prompt_token_count")
        c_tok = _extract_optional_int(usage_meta, "candidates_token_count")
        thoughts_tok = _extract_optional_int(usage_meta, "thoughts_token_count")
        # Gemini bills thoughts_token_count at the output token rate within max_output_tokens.
        billable_output_tok = (c_tok + (thoughts_tok or 0)) if c_tok is not None else None
        t_tok = _extract_optional_int(usage_meta, "total_token_count")
        if t_tok is None and p_tok is not None and billable_output_tok is not None:
            t_tok = p_tok + billable_output_tok
        usage_known = p_tok is not None and billable_output_tok is not None

        pricing_known = (actual_model in self.pricing_map) or (request.model in self.pricing_map)
        pricing_model_key = actual_model if actual_model in self.pricing_map else request.model
        est_cost = self.estimate_actual_cost(pricing_model_key, p_tok, billable_output_tok)

        return ProviderResponse(
            ok=True,
            provider=self.name,
            requested_model=request.model,
            actual_model=actual_model,
            raw_text=raw_text,
            finish_reason=finish_reason,
            http_status=200,
            prompt_tokens=p_tok,
            completion_tokens=billable_output_tok,
            total_tokens=t_tok,
            token_usage_available=usage_known,
            pricing_known=pricing_known,
            estimated_cost_usd=est_cost,
            raw_metadata={
                "finish_reason_raw": str(raw_finish) if raw_finish is not None else "",
                "candidates_token_count": c_tok,
                "thoughts_token_count": thoughts_tok,
            },
        )
