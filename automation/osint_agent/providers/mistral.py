"""Independent Mistral HTTP provider adapter (zero retries, zero Gemini dependencies)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from dotenv import load_dotenv

from ..config import ProjectSettings, load_env_secret, load_settings
from ..config_loader import load_pricing_config
from ..http_client import HttpClient, build_llm_http_policy
from ..logging_utils import redact_text
from .base import (
    ProviderCapabilities,
    ProviderRequest,
    ProviderResponse,
    calculate_cost_usd,
    calculate_worst_case_cost_usd,
)


def _extract_optional_int(mapping: Mapping[str, Any], key: str) -> int | None:
    val = mapping.get(key)
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    return None


class MistralProvider:
    """Self-contained Mistral Chat Completions adapter with zero automatic retries."""

    name = "mistral"
    capabilities = ProviderCapabilities(
        provider_name="mistral",
        supports_structured_json=True,
        supports_system_instruction=True,
        retry_policy="zero_automatic_retries",
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        settings: ProjectSettings | None = None,
        endpoint: str | None = None,
        timeout_sec: float | None = None,
        pricing_map: Mapping[str, tuple[float, float]] | None = None,
        http_client: HttpClient | None = None,
        load_dotenv_fn: Callable[..., Any] = load_dotenv,
        allow_env_lookup: bool = True,
    ) -> None:
        self._settings = settings or load_settings()
        resolved_key = (api_key or "").strip()
        if not resolved_key and allow_env_lookup:
            resolved_key = load_env_secret(
                "MISTRAL_API_KEY",
                env_file=self._settings.env_file,
                load_dotenv_fn=load_dotenv_fn,
            )
        self._api_key = resolved_key
        self.endpoint = endpoint or self._settings.mistral_endpoint
        self.timeout_sec = timeout_sec if timeout_sec is not None else self._settings.mistral_timeout_sec
        if pricing_map is not None:
            self.pricing_map: dict[str, tuple[float, float]] = dict(pricing_map)
        else:
            try:
                self.pricing_map = dict(load_pricing_config(self._settings.config_dir).model_pricing_per_m)
            except Exception:
                self.pricing_map = {}
        self._http_client = http_client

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

    def _build_client(self) -> HttpClient:
        if self._http_client is not None:
            return self._http_client
        secrets = [self._api_key] if self._api_key else ()
        return HttpClient(
            policy=build_llm_http_policy(self._settings, timeout_sec=self.timeout_sec),
            secrets=secrets,
        )

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        if not self._api_key:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=None,
                pricing_known=(request.model in self.pricing_map),
                error="MISTRAL_API_KEY is missing or empty.",
                error_type="missing_credentials",
            )

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        temp = request.temperature if request.temperature is not None else (0.0 if request.structured else 0.1)
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": request.messages,
            "temperature": temp,
            "max_tokens": request.max_tokens,
        }
        if request.structured:
            payload["response_format"] = {"type": "json_object"}

        res = self._build_client().request("POST", self.endpoint, headers=headers, json_body=payload)
        secrets = [self._api_key]

        if res.status_code is None:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=0,
                pricing_known=(request.model in self.pricing_map),
                error=redact_text(res.error, secrets),
                error_type=res.error_type or "connection_error",
            )

        if res.status_code >= 400:
            clean_err = redact_text(res.text[:800].replace("\n", " "), secrets)
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=res.status_code,
                pricing_known=(request.model in self.pricing_map),
                error=clean_err,
                error_type="http_error",
            )

        try:
            data = json.loads(res.text)
        except ValueError as exc:
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=res.status_code,
                pricing_known=(request.model in self.pricing_map),
                error=redact_text(f"Invalid JSON response: {exc}", secrets),
                error_type="invalid_response_json",
            )

        if not isinstance(data, dict):
            return ProviderResponse(
                ok=False,
                provider=self.name,
                requested_model=request.model,
                actual_model=request.model,
                http_status=res.status_code,
                pricing_known=(request.model in self.pricing_map),
                error="Mistral response payload is not a JSON object",
                error_type="invalid_response_schema",
            )

        actual_model = str(data.get("model") or request.model)
        choices = data.get("choices") or []
        raw_text = ""
        finish_reason = ""
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            finish_reason = str(choices[0].get("finish_reason") or "").strip()
            msg = choices[0].get("message") or {}
            if isinstance(msg, dict):
                raw_text = str(msg.get("content") or "").strip()

        usage = data.get("usage")
        p_tok: int | None = None
        c_tok: int | None = None
        t_tok: int | None = None
        if isinstance(usage, dict):
            p_tok = _extract_optional_int(usage, "prompt_tokens")
            c_tok = _extract_optional_int(usage, "completion_tokens")
            t_tok = _extract_optional_int(usage, "total_tokens")
            if t_tok is None and p_tok is not None and c_tok is not None:
                t_tok = p_tok + c_tok

        usage_known = p_tok is not None and c_tok is not None
        pricing_known = actual_model in self.pricing_map
        est_cost = self.estimate_actual_cost(actual_model, p_tok, c_tok)

        return ProviderResponse(
            ok=True,
            provider=self.name,
            requested_model=request.model,
            actual_model=actual_model,
            raw_text=raw_text,
            finish_reason=finish_reason,
            http_status=res.status_code,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            token_usage_available=usage_known,
            pricing_known=pricing_known,
            estimated_cost_usd=est_cost,
            raw_metadata={"response_json": data},
        )

    def complete_legacy_tuple(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        structured: bool,
    ) -> tuple[int, dict[str, Any], str]:
        """Backward-compatible (http_status, data_dict, error) helper."""
        resp = self.complete(
            ProviderRequest(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                structured=structured,
            )
        )
        if not resp.ok:
            status = 0 if resp.http_status is None else int(resp.http_status)
            if resp.error_type == "invalid_response_json":
                return status, {}, resp.error
            return status, {}, resp.error
        raw_json = resp.raw_metadata.get("response_json")
        return int(resp.http_status or 200), (raw_json if isinstance(raw_json, dict) else {}), ""
