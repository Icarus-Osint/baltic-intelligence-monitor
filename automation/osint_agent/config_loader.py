"""Strict external JSON configuration loader and validator (never silently falls back)."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FORBIDDEN_CREDENTIAL_KEYS = frozenset({
    "api_key",
    "apikey",
    "secret",
    "password",
    "private_key",
    "bearer_token",
    "access_token",
    "gemini_api_key",
    "mistral_api_key",
})
_CREDENTIAL_VALUE_RE = re.compile(r"(\bAIza[0-9A-Za-z_-]{15,}|\bsk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{15,})")


class ConfigValidationError(ValueError):
    """Raised when an external research configuration file is missing, malformed, or unsafe."""


@dataclass(frozen=True)
class GuardrailsConfig:
    factual_claim_verification_default: str
    allowed_source_types: frozenset[str]
    allowed_page_access_statuses: frozenset[str]
    allowed_relevance_tiers: frozenset[str]
    relevance_tier_labels_tr: dict[str, str]
    required_substantive_fields: tuple[str, ...]
    required_substantive_fields_legacy: tuple[str, ...]
    required_top_fields: tuple[str, ...]
    known_non_official_domains: frozenset[str]
    official_institution_domain_re: re.Pattern[str]
    estonia_latvia_evidence_re: re.Pattern[str]
    derussification_policy_evidence_re: re.Pattern[str]
    comparative_context_evidence_re: re.Pattern[str]
    inaccessible_claim_re: re.Pattern[str]
    geographic_canonical_aliases: dict[str, str] = field(default_factory=dict)
    geographic_evidence_patterns: dict[str, re.Pattern[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class PricingConfig:
    default_max_total_cost_usd: float
    model_pricing_per_m: dict[str, tuple[float, float]]


def _assert_no_embedded_credentials(obj: Any, path_label: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if key_low in _FORBIDDEN_CREDENTIAL_KEYS or key_low.endswith("_api_key"):
                raise ConfigValidationError(f"{path_label}: forbidden credential key '{k}' in research config")
            _assert_no_embedded_credentials(v, f"{path_label}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_embedded_credentials(item, f"{path_label}[{idx}]")
    elif isinstance(obj, str):
        if _CREDENTIAL_VALUE_RE.search(obj):
            raise ConfigValidationError(f"{path_label}: embedded API token/credential pattern detected in config")


def _read_json_object(file_path: Path) -> dict[str, Any]:
    if not file_path.exists():
        raise ConfigValidationError(f"Missing required configuration file: {file_path}")
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigValidationError(f"Malformed JSON in {file_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigValidationError(f"{file_path}: top-level JSON must be an object")
    _assert_no_embedded_credentials(raw, file_path.name)
    return raw


def _require_non_empty_str_list(data: dict[str, Any], key: str, source_name: str) -> list[str]:
    val = data.get(key)
    if not isinstance(val, list) or not val:
        raise ConfigValidationError(f"{source_name}: '{key}' must be a non-empty list of strings")
    cleaned: list[str] = []
    for item in val:
        if not isinstance(item, str) or not item.strip():
            raise ConfigValidationError(f"{source_name}: '{key}' entries must be non-empty strings")
        cleaned.append(item.strip())
    return cleaned


def load_queries_config(config_dir: Path) -> tuple[tuple[str, str], ...]:
    """Load and validate GDELT discovery categories and queries from config/queries.json."""
    path = config_dir / "queries.json"
    raw = _read_json_object(path)
    items = raw.get("gdelt_searches")
    if not isinstance(items, list) or not items:
        raise ConfigValidationError(f"{path}: 'gdelt_searches' must be a non-empty list")

    searches: list[tuple[str, str]] = []
    seen_cats: set[str] = set()
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ConfigValidationError(f"{path}: gdelt_searches[{idx}] must be an object")
        cat = entry.get("category")
        qry = entry.get("query")
        if not isinstance(cat, str) or not cat.strip():
            raise ConfigValidationError(f"{path}: gdelt_searches[{idx}].category must be a non-empty string")
        if not isinstance(qry, str) or not qry.strip():
            raise ConfigValidationError(f"{path}: gdelt_searches[{idx}].query must be a non-empty string")
        cat_clean = cat.strip()
        if cat_clean in seen_cats:
            raise ConfigValidationError(f"{path}: duplicate category '{cat_clean}'")
        seen_cats.add(cat_clean)
        searches.append((cat_clean, qry.strip()))
    return tuple(searches)


def load_guardrails_config(config_dir: Path) -> GuardrailsConfig:
    """Load and compile strict research guardrails and regexes from config/guardrails.json."""
    path = config_dir / "guardrails.json"
    raw = _read_json_object(path)

    default_ver = raw.get("factual_claim_verification_default")
    if not isinstance(default_ver, str) or not default_ver.strip():
        raise ConfigValidationError(f"{path}: 'factual_claim_verification_default' must be a non-empty string")

    allowed_source_types = frozenset(_require_non_empty_str_list(raw, "allowed_source_types", path.name))
    allowed_page_statuses = frozenset(_require_non_empty_str_list(raw, "allowed_page_access_statuses", path.name))
    if "Verified" in allowed_page_statuses:
        raise ConfigValidationError(f"{path}: 'Verified' cannot be allowed in Stage 1 automated statuses")
    allowed_tiers = frozenset(_require_non_empty_str_list(raw, "allowed_relevance_tiers", path.name))

    labels_raw = raw.get("relevance_tier_labels_tr")
    if not isinstance(labels_raw, dict):
        raise ConfigValidationError(f"{path}: 'relevance_tier_labels_tr' must be an object")
    labels_tr: dict[str, str] = {}
    for tier in allowed_tiers:
        val = labels_raw.get(tier)
        if not isinstance(val, str) or not val.strip():
            raise ConfigValidationError(f"{path}: 'relevance_tier_labels_tr' missing label for tier '{tier}'")
        labels_tr[tier] = val.strip()

    req_sub = tuple(_require_non_empty_str_list(raw, "required_substantive_fields", path.name))
    req_leg = tuple(_require_non_empty_str_list(raw, "required_substantive_fields_legacy", path.name))
    req_top = tuple(_require_non_empty_str_list(raw, "required_top_fields", path.name))
    non_official = frozenset(d.lower() for d in _require_non_empty_str_list(raw, "known_non_official_domains", path.name))

    patterns_raw = raw.get("patterns")
    if not isinstance(patterns_raw, dict):
        raise ConfigValidationError(f"{path}: 'patterns' must be an object")
    compiled: dict[str, re.Pattern[str]] = {}
    for pname in (
        "official_institution_domain_re",
        "estonia_latvia_evidence_re",
        "derussification_policy_evidence_re",
        "comparative_context_evidence_re",
        "inaccessible_claim_re",
    ):
        pat_str = patterns_raw.get(pname)
        if not isinstance(pat_str, str) or not pat_str.strip():
            raise ConfigValidationError(f"{path}: patterns.{pname} must be a non-empty regex string")
        try:
            compiled[pname] = re.compile(pat_str, re.IGNORECASE | re.UNICODE)
        except re.error as exc:
            raise ConfigValidationError(f"{path}: invalid regex in patterns.{pname}: {exc}") from exc

    default_geo_aliases = {
        "letonya": "latvia",
        "latvia": "latvia",
        "estonia": "estonia",
        "estonya": "estonia",
        "litvanya": "lithuania",
        "lithuania": "lithuania",
    }
    default_geo_patterns = {
        "latvia": re.compile(r"(?<!\w)(?:latv\w*|letony\w*|riika\w*|riga\b|lettland\w*|łotw\w*|lotyš\w*|латв\w*)", re.IGNORECASE | re.UNICODE),
        "estonia": re.compile(r"(?<!\w)(?:eston\w*|eest[il]\w*|tallinn?\w*|estland\w*|narv\w*|igaun(?:ij\w*|iet\w*)|эстон\w*)", re.IGNORECASE | re.UNICODE),
        "lithuania": re.compile(r"(?<!\w)(?:lithuan\w*|lietuv\w*|litvany\w*|litau\w*|litw\w*|wiln\w*|vilni\w*|литв\w*|kaliningrad\w*)", re.IGNORECASE | re.UNICODE),
    }

    geo_aliases_map = dict(default_geo_aliases)
    geo_patterns_map = dict(default_geo_patterns)
    geo_raw = raw.get("geographic_grounding")
    if geo_raw is not None:
        if not isinstance(geo_raw, dict):
            raise ConfigValidationError(f"{path}: 'geographic_grounding' must be an object")
        ca_raw = geo_raw.get("canonical_aliases")
        if ca_raw is not None:
            if not isinstance(ca_raw, dict):
                raise ConfigValidationError(f"{path}: geographic_grounding.canonical_aliases must be an object")
            geo_aliases_map = {}
            for canonical, aliases in ca_raw.items():
                can_key = unicodedata.normalize("NFC", str(canonical)).strip().casefold()
                if not can_key or not isinstance(aliases, list) or not aliases:
                    raise ConfigValidationError(f"{path}: invalid canonical_aliases for '{canonical}'")
                for alias in aliases:
                    alias_norm = unicodedata.normalize("NFC", str(alias)).strip().casefold()
                    if alias_norm:
                        geo_aliases_map[alias_norm] = can_key
        ep_raw = geo_raw.get("evidence_patterns")
        if ep_raw is not None:
            if not isinstance(ep_raw, dict):
                raise ConfigValidationError(f"{path}: geographic_grounding.evidence_patterns must be an object")
            geo_patterns_map = {}
            for canonical, pat_val in ep_raw.items():
                can_key = unicodedata.normalize("NFC", str(canonical)).strip().casefold()
                if not can_key or not isinstance(pat_val, str) or not pat_val.strip():
                    raise ConfigValidationError(f"{path}: invalid evidence_pattern for '{canonical}'")
                try:
                    geo_patterns_map[can_key] = re.compile(pat_val, re.IGNORECASE | re.UNICODE)
                except re.error as exc:
                    raise ConfigValidationError(
                        f"{path}: invalid regex in geographic_grounding.evidence_patterns.{canonical}: {exc}"
                    ) from exc

    return GuardrailsConfig(
        factual_claim_verification_default=default_ver.strip(),
        allowed_source_types=allowed_source_types,
        allowed_page_access_statuses=allowed_page_statuses,
        allowed_relevance_tiers=allowed_tiers,
        relevance_tier_labels_tr=labels_tr,
        required_substantive_fields=req_sub,
        required_substantive_fields_legacy=req_leg,
        required_top_fields=req_top,
        known_non_official_domains=non_official,
        official_institution_domain_re=compiled["official_institution_domain_re"],
        estonia_latvia_evidence_re=compiled["estonia_latvia_evidence_re"],
        derussification_policy_evidence_re=compiled["derussification_policy_evidence_re"],
        comparative_context_evidence_re=compiled["comparative_context_evidence_re"],
        inaccessible_claim_re=compiled["inaccessible_claim_re"],
        geographic_canonical_aliases=geo_aliases_map,
        geographic_evidence_patterns=geo_patterns_map,
    )


def load_pricing_config(config_dir: Path) -> PricingConfig:
    """Load and validate model pricing rates and default cost cap from config/pricing.json."""
    path = config_dir / "pricing.json"
    raw = _read_json_object(path)

    cap = raw.get("default_max_total_cost_usd")
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or float(cap) <= 0.0:
        raise ConfigValidationError(f"{path}: 'default_max_total_cost_usd' must be a positive number")

    pricing_raw = raw.get("model_pricing_per_m")
    if not isinstance(pricing_raw, dict) or not pricing_raw:
        raise ConfigValidationError(f"{path}: 'model_pricing_per_m' must be a non-empty object")

    pricing: dict[str, tuple[float, float]] = {}
    for model_name, pair in pricing_raw.items():
        if not isinstance(model_name, str) or not model_name.strip():
            raise ConfigValidationError(f"{path}: invalid model key {model_name!r}")
        if not isinstance(pair, list) or len(pair) != 2:
            raise ConfigValidationError(f"{path}: pricing for '{model_name}' must be [input_rate, output_rate]")
        in_rate, out_rate = pair
        if (
            isinstance(in_rate, bool)
            or isinstance(out_rate, bool)
            or not isinstance(in_rate, (int, float))
            or not isinstance(out_rate, (int, float))
            or float(in_rate) < 0.0
            or float(out_rate) < 0.0
        ):
            raise ConfigValidationError(f"{path}: negative/non-numeric rates for '{model_name}'")
        pricing[model_name.strip()] = (float(in_rate), float(out_rate))

    return PricingConfig(
        default_max_total_cost_usd=float(cap),
        model_pricing_per_m=pricing,
    )


def validate_all_configs(config_dir: Path) -> tuple[tuple[tuple[str, str], ...], GuardrailsConfig, PricingConfig]:
    """Validate queries, guardrails, and pricing JSON files upfront before any network call."""
    return (
        load_queries_config(config_dir),
        load_guardrails_config(config_dir),
        load_pricing_config(config_dir),
    )
