"""Final 15-column CSV Quality Assurance, safe export, and cross-format integrity verification.

Enforces 00_Rules/rules.md without allowing automated Stage 1 shortcuts:
- Exact 15-column header & ordering
- UTF-8 validity and Windows Excel (UTF-8 BOM) support
- Date format/calendar & Event_Date vs Publication_Date consistency
- Unknown/missing field discipline
- Original source URLs & duplicate (verbatim + normalized) detection
- Inventory provenance membership & coverage gap transparency
- Prohibited intermediary / shortener / proxy URL blocking
- CSV formula injection detection & sanitization
- Prohibition on auto-assigning 'Verified' from Stage 1 / HTTP 200 / LLM agreement
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from ..config import allocate_output_path
from ..url_utils import normalize_url_for_comparison
from .markdown_exporter import write_text_atomic

EXPECTED_CSV_COLUMNS: tuple[str, ...] = (
    "Title",
    "Publisher",
    "Country_or_Institution",
    "Publication_Date",
    "Event_Date",
    "URL",
    "Source_Type",
    "Content_Summary",
    "Research_Relevance",
    "Thesis_Relevance",
    "Reliability_Notes",
    "Geographic_Category",
    "Research_Theme",
    "Verification_Status",
    "Access_Status",
)

ALLOWED_CSV_VERIFICATION_STATUSES: frozenset[str] = frozenset({
    "Verified",
    "Partially verified",
    "Not verified",
})

PROHIBITED_INTERMEDIARY_HOSTS: frozenset[str] = frozenset({
    "vertexaisearch.cloud.google.com",
    "t.co",
    "bit.ly",
    "tinyurl.com",
    "ow.ly",
    "goo.gl",
    "webcache.googleusercontent.com",
    "translate.google.com",
})

FORMULA_INJECTION_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

UNKNOWN_DATE_MARKERS: frozenset[str] = frozenset({
    "unknown",
    "belirlenemedi",
    "undated",
    "n/a",
    "canlı doğrulanamadı",
    "not verified",
    "belirtilmedi",
})

_ISO_DATE_EXACT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_MONTH_EXACT_RE = re.compile(r"^\d{4}-\d{2}$")
_EMBEDDED_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_EMBEDDED_MONTH_RE = re.compile(r"\b(\d{4}-\d{2})\b")
_INACCESSIBLE_STATUS_RE = re.compile(
    r"\b(403|404|429|500|502|503|blocked|timeout|timed out|inaccessible|not inspected|failed|denied|cloudflare|ddos-guard)\b",
    re.IGNORECASE,
)
_FUTURE_EVENT_HINT_RE = re.compile(
    r"\b(scheduled|planned|upcoming|expected|announced|will\s+(?:take\s+place|begin|start|open|enter\s+into\s+force|hold|host|convene|meet)|set\s+for|slated\s+for|effective\s+(?:from|on)?|takes?\s+effect|enters?\s+into\s+force|to\s+be\s+held|due\s+in|planlanan|gelecek|tarihinde\s+başlayacak|yürürlüğe\s+girecek)\b",
    re.IGNORECASE,
)
_MAX_SCHEDULED_FUTURE_DAYS = 1826
QA_SCOPE_DISCLAIMER = (
    "Schema, provenance, and consistency QA only; PASS does NOT prove independent factual verification of source claims."
)


@dataclass
class CsvValidationReport:
    ok: bool
    csv_path: str
    row_count: int
    has_utf8_bom: bool
    windows_excel_compatible: bool
    header: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duplicate_urls: list[str] = field(default_factory=list)
    unknown_inventory_urls: list[str] = field(default_factory=list)
    prohibited_urls: list[str] = field(default_factory=list)
    formula_injection_cells: list[str] = field(default_factory=list)
    verification_counts: dict[str, int] = field(default_factory=dict)
    inventory_summary: dict[str, Any] = field(default_factory=dict)
    coverage_gaps: list[dict[str, Any]] = field(default_factory=list)
    coverage_status: str = "not_checked"
    coverage_gap_count: int | None = None
    qa_scope_disclaimer: str = QA_SCOPE_DISCLAIMER

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CrossFormatIntegrityReport:
    ok: bool
    checks_passed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    qa_scope_disclaimer: str = QA_SCOPE_DISCLAIMER

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_formula_injection_risk(value: Any) -> bool:
    """Detect untrusted spreadsheet formula-triggering prefixes if not apostrophe-escaped."""
    text = str(value or "")
    if not text:
        return False
    if text[0] in FORMULA_INJECTION_PREFIXES:
        return True
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in ("=", "+", "-", "@"):
        return True
    return False


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection using leading single quote without mutating URLs."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    if is_formula_injection_risk(text):
        return f"'{text}"
    return text


def is_prohibited_intermediary_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    host = parsed.netloc.lower().split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    if host in PROHIBITED_INTERMEDIARY_HOSTS:
        return True
    if host in ("google.com", "news.google.com") and parsed.path.startswith("/url"):
        return True
    return False


def _parse_iso_date(date_str: str) -> date | None:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return None


def _validate_date_field(
    value: str,
    *,
    field_name: str,
    row_num: int,
    errors: list[str],
    warnings: list[str],
) -> date | None:
    text = (value or "").strip()
    if not text:
        errors.append(f"Row {row_num}: empty {field_name}")
        return None

    low = text.lower()
    if low in UNKNOWN_DATE_MARKERS:
        return None

    # Validate every YYYY-MM-DD substring for calendar legality (e.g. catch 2026-02-30).
    for iso_tok in _EMBEDDED_ISO_DATE_RE.findall(text):
        parsed = _parse_iso_date(iso_tok)
        if parsed is None:
            errors.append(f"Row {row_num}: invalid calendar date '{iso_tok}' in {field_name}")
            return None

    # Validate bare YYYY-MM month tokens.
    if _ISO_MONTH_EXACT_RE.match(text):
        year_s, month_s = text.split("-")
        if not (1 <= int(month_s) <= 12):
            errors.append(f"Row {row_num}: invalid month '{text}' in {field_name}")
        return None

    if _ISO_DATE_EXACT_RE.match(text):
        return _parse_iso_date(text)

    has_embedded_date = bool(_EMBEDDED_ISO_DATE_RE.search(text) or _EMBEDDED_MONTH_RE.search(text))
    if not has_embedded_date and not any(tok in low for tok in ("doğrulanamad", "belirlenemedi", "unknown", "undated")):
        warnings.append(f"Row {row_num}: non-standard {field_name} format '{text}'")
    return None


def _is_scheduled_future_event_announcement(
    row_map: dict[str, str],
    pub_date_obj: date,
    event_date_obj: date,
) -> bool:
    """Allow bounded future Event_Date > Publication_Date only when context clearly states a scheduled future event."""
    if (event_date_obj - pub_date_obj).days > _MAX_SCHEDULED_FUTURE_DAYS:
        return False
    combined = " ".join(
        str(row_map.get(col) or "")
        for col in ("Event_Date", "Title", "Content_Summary")
    )
    return bool(_FUTURE_EVENT_HINT_RE.search(combined))


def _has_traceable_reconciliation_evidence(rec: dict[str, Any]) -> bool:
    """Require non-empty traceable evidence (not a bare boolean flag) before promoting a row to Verified."""
    ev = rec.get("reconciliation_evidence")
    if isinstance(ev, str):
        return len(ev.strip()) >= 8
    if isinstance(ev, dict):
        ref_keys = ("evidence_ref", "reconciliation_ref", "source_url_checked", "method", "notes", "artifact_path")
        who_when_keys = ("verified_by", "verified_at")
        has_ref_count = sum(1 for k in ref_keys if str(ev.get(k) or "").strip())
        has_who_or_when = any(str(ev.get(k) or "").strip() for k in who_when_keys)
        return (has_ref_count >= 1 and has_who_or_when) or (has_ref_count >= 2)
    return False


def _extract_inventory_context(
    inventory_data: dict[str, Any] | None,
) -> tuple[set[str], set[str], set[str], set[str], dict[str, Any], list[dict[str, Any]], str, int | None, tuple[str, str] | None]:
    if not inventory_data:
        return set(), set(), set(), set(), {}, [], "not_checked", None, None

    raw_urls: set[str] = set()
    norm_urls: set[str] = set()

    def add_url(val: Any) -> None:
        u = str(val or "").strip()
        if u:
            raw_urls.add(u)
            raw_urls.add(u.rstrip("/"))
            nu = normalize_url_for_comparison(u)
            if nu:
                norm_urls.add(nu)

    for bucket_key in (
        "candidates",
        "overflow_candidates",
        "validated_records",
        "rejected_or_incomplete_records",
        "unprocessed_records",
    ):
        items = inventory_data.get(bucket_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    for key in ("url", "final_url", "original_url"):
                        add_url(item.get(key))

    rejected_raw_urls: set[str] = set()
    rejected_norm_urls: set[str] = set()
    for rej in inventory_data.get("rejected_or_incomplete_records") or []:
        if not isinstance(rej, dict) or rej.get("hard_errors_resolved") is True:
            continue
        has_hard = bool(
            rej.get("hard_errors")
            or rej.get("quarantined_geographic_claims")
            or rej.get("reasons")
        )
        if not has_hard:
            continue
        for key in ("original_url", "url", "final_url"):
            u = str(rej.get(key) or "").strip()
            if u:
                rejected_raw_urls.add(u)
                rejected_raw_urls.add(u.rstrip("/"))
                nu = normalize_url_for_comparison(u)
                if nu:
                    rejected_norm_urls.add(nu)

    has_coverage_metadata = (
        "collector_diagnostics" in inventory_data
        or "coverage_gaps" in inventory_data
        or (isinstance(inventory_data.get("meta"), dict) and "coverage_gaps" in inventory_data["meta"])
    )
    if has_coverage_metadata:
        coverage_gaps = list(
            inventory_data.get("coverage_gaps")
            or (inventory_data.get("meta") or {}).get("coverage_gaps")
            or []
        )
        coverage_gap_count: int | None = len(coverage_gaps)
        coverage_status = "partial_with_gaps" if coverage_gaps else "complete_no_gaps"
    else:
        coverage_gaps = []
        coverage_gap_count = None
        coverage_status = "unknown_legacy_inventory"

    rw = inventory_data.get("research_window") or (inventory_data.get("meta") or {})
    window_bounds: tuple[str, str] | None = None
    w_start = str(rw.get("start") or rw.get("start_date") or "").strip()
    w_end = str(rw.get("end") or rw.get("end_date") or "").strip()
    if w_start and w_end:
        window_bounds = (w_start, w_end)

    inv_summary = {
        "candidate_count": len(inventory_data.get("candidates") or []),
        "overflow_count": len(inventory_data.get("overflow_candidates") or []),
        "duplicate_count": len(inventory_data.get("duplicate_candidates") or []),
        "rejected_hard_error_count": len(rejected_norm_urls or rejected_raw_urls),
        "coverage_status": coverage_status,
        "coverage_gap_count": coverage_gap_count,
    }
    return (
        raw_urls,
        norm_urls,
        rejected_raw_urls,
        rejected_norm_urls,
        inv_summary,
        coverage_gaps,
        coverage_status,
        coverage_gap_count,
        window_bounds,
    )


def validate_csv_rows(
    rows: Sequence[Sequence[str]],
    *,
    csv_path_label: str = "<in-memory>",
    has_utf8_bom: bool = False,
    inventory_data: dict[str, Any] | None = None,
) -> CsvValidationReport:
    """Validate parsed CSV rows against all 00_Rules/rules.md & integrity checks."""
    errors: list[str] = []
    warnings: list[str] = []
    duplicate_urls: list[str] = []
    unknown_inventory_urls: list[str] = []
    prohibited_urls: list[str] = []
    formula_cells: list[str] = []
    ver_counts: dict[str, int] = {status: 0 for status in sorted(ALLOWED_CSV_VERIFICATION_STATUSES)}

    raw_inv_urls, norm_inv_urls, rej_raw_urls, rej_norm_urls, inv_summary, coverage_gaps, coverage_status, coverage_gap_count, window_bounds = (
        _extract_inventory_context(inventory_data)
    )
    if coverage_status == "unknown_legacy_inventory":
        warnings.append(
            "Legacy inventory lacks collector_diagnostics/coverage_gaps; collection coverage status is unknown (not zero gaps)."
        )

    if not rows:
        errors.append("CSV file is empty (missing header and rows).")
        return CsvValidationReport(
            ok=False,
            csv_path=csv_path_label,
            row_count=0,
            has_utf8_bom=has_utf8_bom,
            windows_excel_compatible=True,
            errors=errors,
            warnings=warnings,
            verification_counts=ver_counts,
            inventory_summary=inv_summary,
            coverage_gaps=coverage_gaps,
            coverage_status=coverage_status,
            coverage_gap_count=coverage_gap_count,
        )

    header = list(rows[0])
    body = list(rows[1:])
    if header != list(EXPECTED_CSV_COLUMNS):
        errors.append(
            f"Header schema/order mismatch: expected {list(EXPECTED_CSV_COLUMNS)}, got {header}"
        )

    if not body:
        warnings.append("CSV contains zero data rows; verify whether empty result reflects low weekly activity or gaps.")

    seen_raw_urls: set[str] = set()
    seen_norm_urls: set[str] = set()

    for row_num, raw_row in enumerate(body, start=2):
        row = list(raw_row)
        if len(row) != len(EXPECTED_CSV_COLUMNS):
            errors.append(f"Row {row_num}: expected {len(EXPECTED_CSV_COLUMNS)} columns, got {len(row)}")
            continue

        row_map = dict(zip(EXPECTED_CSV_COLUMNS, row))

        # Required non-empty check + formula injection check across all 15 cells
        for col_name, cell_val in row_map.items():
            if not str(cell_val or "").strip():
                errors.append(f"Row {row_num}: missing/empty required field '{col_name}'")
            if is_formula_injection_risk(cell_val):
                cell_ref = f"Row {row_num}:{col_name}"
                formula_cells.append(cell_ref)
                errors.append(f"{cell_ref}: unsanitized spreadsheet formula-injection risk ({str(cell_val)[:30]!r})")

        # URL format, intermediary prohibition, duplicate detection, and inventory membership
        url = str(row_map["URL"]).strip()
        parsed_url = urlparse(url)
        if parsed_url.scheme.lower() not in ("http", "https") or not parsed_url.netloc:
            errors.append(f"Row {row_num}: invalid URL '{url}'")
        if is_prohibited_intermediary_url(url):
            prohibited_urls.append(url)
            errors.append(f"Row {row_num}: prohibited intermediary/shortener URL '{url}'")

        norm_u = normalize_url_for_comparison(url)
        if url in seen_raw_urls or (norm_u and norm_u in seen_norm_urls):
            duplicate_urls.append(url)
            errors.append(f"Row {row_num}: duplicate URL '{url}'")
        seen_raw_urls.add(url)
        if norm_u:
            seen_norm_urls.add(norm_u)

        if rej_raw_urls and (
            url in rej_raw_urls
            or url.rstrip("/") in rej_raw_urls
            or (bool(norm_u) and norm_u in rej_norm_urls)
        ):
            errors.append(
                f"Row {row_num}: record with unresolved hard/quarantine errors cannot enter final CSV '{url}'"
            )

        if raw_inv_urls:
            in_inv = (url in raw_inv_urls) or (url.rstrip("/") in raw_inv_urls) or (bool(norm_u) and norm_u in norm_inv_urls)
            if not in_inv:
                unknown_inventory_urls.append(url)
                errors.append(f"Row {row_num}: URL not found in source inventory '{url}'")

        # Date format, calendar legality, and Publication_Date vs Event_Date consistency
        pub_date_obj = _validate_date_field(
            row_map["Publication_Date"],
            field_name="Publication_Date",
            row_num=row_num,
            errors=errors,
            warnings=warnings,
        )
        event_date_obj = _validate_date_field(
            row_map["Event_Date"],
            field_name="Event_Date",
            row_num=row_num,
            errors=errors,
            warnings=warnings,
        )
        if pub_date_obj is not None and event_date_obj is not None and event_date_obj > pub_date_obj:
            if _is_scheduled_future_event_announcement(row_map, pub_date_obj, event_date_obj):
                warnings.append(
                    f"Row {row_num}: Event_Date ({event_date_obj.isoformat()}) is after Publication_Date ({pub_date_obj.isoformat()}) "
                    "— treated as scheduled future event announcement (future_scheduled_event_after_publication)"
                )
            else:
                errors.append(
                    f"Row {row_num}: Event_Date ({event_date_obj.isoformat()}) is later than Publication_Date ({pub_date_obj.isoformat()}) "
                    "without scheduled future-event context (unexplained_event_date_after_publication)"
                )

        # Verification status & Access_Status separation guard
        ver_status = str(row_map["Verification_Status"]).strip()
        access_status = str(row_map["Access_Status"]).strip()
        reliability_notes = str(row_map["Reliability_Notes"]).strip()
        pub_text_low = str(row_map["Publication_Date"]).strip().lower()

        if ver_status not in ALLOWED_CSV_VERIFICATION_STATUSES:
            errors.append(
                f"Row {row_num}: invalid Verification_Status '{ver_status}' "
                f"(allowed: {sorted(ALLOWED_CSV_VERIFICATION_STATUSES)})"
            )
        else:
            ver_counts[ver_status] = ver_counts.get(ver_status, 0) + 1

        if ver_status == "Verified":
            if _INACCESSIBLE_STATUS_RE.search(access_status):
                errors.append(
                    f"Row {row_num}: Verification_Status='Verified' contradicts inaccessible Access_Status '{access_status}'"
                )
            if "pending antigravity primary inspection" in reliability_notes.lower():
                errors.append(
                    f"Row {row_num}: Verification_Status='Verified' forbidden on uninspected Stage 1 record"
                )
            if "gdelt görüldü" in pub_text_low:
                errors.append(
                    f"Row {row_num}: Verification_Status='Verified' cannot rely on unverified GDELT seen date '{row_map['Publication_Date']}'"
                )

        if "pending antigravity primary inspection" in reliability_notes.lower() and ver_status == "Verified":
            errors.append(f"Row {row_num}: preliminary automated triage cannot be marked Verified")

        rel_text = f"{row_map['Research_Relevance']} {row_map['Thesis_Relevance']}".lower()
        if "irrelevant" in rel_text and "karşılaştırma" not in rel_text:
            warnings.append(f"Row {row_num}: final curated CSV contains 'Irrelevant' relevance label")

        if window_bounds and pub_date_obj is not None:
            w_s = _parse_iso_date(window_bounds[0])
            w_e = _parse_iso_date(window_bounds[1])
            if w_s and w_e and not (w_s <= pub_date_obj <= w_e):
                warnings.append(
                    f"Row {row_num}: Publication_Date {pub_date_obj.isoformat()} outside inventory window {w_s.isoformat()}..{w_e.isoformat()}"
                )

    if raw_inv_urls:
        inv_summary = {
            **inv_summary,
            "csv_row_count": len(body),
            "inventory_unique_url_count": len(norm_inv_urls),
            "unexported_inventory_count": max(0, len(norm_inv_urls) - len(seen_norm_urls)),
        }

    return CsvValidationReport(
        ok=len(errors) == 0,
        csv_path=csv_path_label,
        row_count=len(body),
        has_utf8_bom=has_utf8_bom,
        windows_excel_compatible=True,
        header=header,
        errors=errors,
        warnings=warnings,
        duplicate_urls=duplicate_urls,
        unknown_inventory_urls=unknown_inventory_urls,
        prohibited_urls=prohibited_urls,
        formula_injection_cells=formula_cells,
        verification_counts=ver_counts,
        inventory_summary=inv_summary,
        coverage_gaps=coverage_gaps,
        coverage_status=coverage_status,
        coverage_gap_count=coverage_gap_count,
    )


def validate_csv_file(
    csv_path: Path,
    *,
    inventory_json_path: Path | None = None,
) -> CsvValidationReport:
    """Read, UTF-8 decode, parse, and validate a 15-column final CSV file."""
    raw_bytes = csv_path.read_bytes()
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return CsvValidationReport(
            ok=False,
            csv_path=str(csv_path),
            row_count=0,
            has_utf8_bom=has_bom,
            windows_excel_compatible=False,
            errors=[f"Invalid UTF-8 encoding in {csv_path}: {exc}"],
        )

    if "\ufffd" in text:
        return CsvValidationReport(
            ok=False,
            csv_path=str(csv_path),
            row_count=0,
            has_utf8_bom=has_bom,
            windows_excel_compatible=has_bom,
            errors=[f"Replacement character (U+FFFD) detected in {csv_path}; corrupt encoding suspected."],
        )

    inventory_data: dict[str, Any] | None = None
    if inventory_json_path is not None:
        inventory_data = json.loads(inventory_json_path.read_text(encoding="utf-8"))

    rows = list(csv.reader(io.StringIO(text, newline="")))
    return validate_csv_rows(
        rows,
        csv_path_label=str(csv_path),
        has_utf8_bom=has_bom,
        inventory_data=inventory_data,
    )


def export_reconciled_csv(
    records: Sequence[dict[str, Any]],
    *,
    output_dir: Path,
    run_date: str,
    tz: ZoneInfo,
    prefix: str = "weekly_sources",
    inventory_data: dict[str, Any] | None = None,
    include_utf8_bom: bool = True,
) -> tuple[Path, CsvValidationReport]:
    """Safely export post-reconciliation rows to a rerun-safe atomic 15-column CSV.

    Raises ValueError if any preliminary Stage 1 / unverified record attempts
    to claim Verification_Status='Verified' or if validation fails.
    """
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(EXPECTED_CSV_COLUMNS))

    raw_rows: list[list[str]] = [list(EXPECTED_CSV_COLUMNS)]
    for idx, rec in enumerate(records, start=1):
        # Refuse exporting records carrying unresolved hard/quarantine errors
        has_unresolved_hard = bool(
            rec.get("hard_errors")
            or rec.get("unresolved_hard_errors")
            or rec.get("quarantined_geographic_claims")
        )
        if has_unresolved_hard and rec.get("hard_errors_resolved") is not True:
            raise ValueError(
                f"Record #{idx}: cannot export record with unresolved hard/quarantine errors to final CSV."
            )

        # Refuse exporting unverified Stage 1 records or bare booleans without traceable evidence as 'Verified'
        ver_status = str(rec.get("Verification_Status") or rec.get("verification_status") or "").strip()
        factual_stage = str(rec.get("factual_claim_verification_status") or "").strip().lower()
        reconciled_flag = rec.get("reconciled_verified")
        if ver_status == "Verified":
            if "pending antigravity primary inspection" in factual_stage or reconciled_flag is not True:
                raise ValueError(
                    f"Record #{idx}: cannot mark preliminary Stage 1 record as Verified without reconciliation/primary inspection."
                )
            if not _has_traceable_reconciliation_evidence(rec):
                raise ValueError(
                    f"Record #{idx}: Verification_Status='Verified' requires traceable 'reconciliation_evidence' (not a bare boolean flag)."
                )

        out_row = [sanitize_csv_cell(rec.get(col, "")) for col in EXPECTED_CSV_COLUMNS]
        writer.writerow(out_row)
        raw_rows.append(out_row)

    report = validate_csv_rows(
        raw_rows,
        csv_path_label="pending_export",
        has_utf8_bom=include_utf8_bom,
        inventory_data=inventory_data,
    )
    if not report.ok:
        raise ValueError("Refusing to export invalid CSV: " + "; ".join(report.errors))

    csv_text = ("\ufeff" if include_utf8_bom else "") + buf.getvalue()
    dest = allocate_output_path(output_dir, prefix, run_date, "csv", tz=tz)
    write_text_atomic(dest, csv_text, allow_overwrite=False)
    report.csv_path = str(dest)
    return dest, report


def verify_cross_format_integrity(
    *,
    structured_json_path: Path | None = None,
    audit_json_path: Path | None = None,
    markdown_path: Path | None = None,
    checkpoint_json_path: Path | None = None,
    csv_path: Path | None = None,
) -> CrossFormatIntegrityReport:
    """Verify metadata, accounting, provenance, cost/token, and CSV alignment across outputs."""
    checks_passed: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []
    summary: dict[str, Any] = {}

    structured = json.loads(structured_json_path.read_text(encoding="utf-8")) if structured_json_path else None
    audit = json.loads(audit_json_path.read_text(encoding="utf-8")) if audit_json_path else None
    md_text = markdown_path.read_text(encoding="utf-8") if markdown_path else None
    checkpoint = json.loads(checkpoint_json_path.read_text(encoding="utf-8")) if checkpoint_json_path else None

    if structured and audit:
        s_meta = structured.get("meta") or {}
        a_meta = audit.get("meta") or {}
        for key in ("provider", "run_date", "start_date", "end_date", "requested_model", "actual_model", "estimated_cost_usd"):
            if s_meta.get(key) != a_meta.get(key):
                errors.append(f"structured vs audit meta mismatch on '{key}': {s_meta.get(key)!r} != {a_meta.get(key)!r}")
        if structured.get("accounting") != audit.get("accounting"):
            errors.append("structured vs audit 'accounting' block mismatch")
        else:
            checks_passed.append("structured_vs_audit_accounting_match")
        if (structured.get("meta") or {}).get("coverage_gaps") != (audit.get("meta") or {}).get("coverage_gaps"):
            errors.append("structured vs audit 'coverage_gaps' mismatch")
        else:
            checks_passed.append("structured_vs_audit_coverage_gaps_match")

    base_obj = structured or audit
    if base_obj:
        meta = base_obj.get("meta") or {}
        acc = base_obj.get("accounting") or {}
        summary["provider"] = meta.get("provider")
        summary["model"] = meta.get("actual_model") or meta.get("requested_model")
        summary["run_date"] = meta.get("run_date")
        summary["research_window"] = {"start": meta.get("start_date"), "end": meta.get("end_date")}
        summary["estimated_cost_usd"] = meta.get("estimated_cost_usd")
        summary["cost_status"] = meta.get("cost_status")
        summary["token_usage_known"] = meta.get("token_usage_known")
        summary["accounting"] = acc

        if not acc.get("accounting_check_passed", False):
            errors.append("Accounting invariant failed in structured/audit JSON")
        else:
            checks_passed.append("zero_discard_accounting_invariant")

        # Never report unknown pricing/usage as $0.0
        if (meta.get("cost_status") in ("unknown_pricing", "unknown_token_usage")) and meta.get("estimated_cost_usd") == 0.0:
            errors.append("Cost integrity violation: unknown pricing/token usage reported as $0.0")

    if checkpoint and structured:
        chk_cands = checkpoint.get("candidates") or []
        chk_urls = {str(c.get("url") or "").strip() for c in chk_cands if str(c.get("url") or "").strip()}
        chk_ids = {str(c.get("candidate_id") or "").strip() for c in chk_cands if str(c.get("candidate_id") or "").strip()}
        all_out = (
            list(structured.get("validated_records") or [])
            + list(structured.get("rejected_or_incomplete_records") or [])
            + list(structured.get("unprocessed_records") or [])
        )
        out_urls = {str(r.get("original_url") or "").strip() for r in all_out}
        out_ids = {str(r.get("candidate_id") or "").strip() for r in all_out}
        missing_urls = sorted(u for u in out_urls if u and u not in chk_urls)
        if missing_urls:
            errors.append(f"Structured output contains URLs missing from checkpoint: {missing_urls}")
        else:
            checks_passed.append("checkpoint_vs_structured_urls_match")
        if chk_ids and not out_ids.issubset(chk_ids):
            errors.append(f"Structured output candidate_ids {sorted(out_ids - chk_ids)} not in checkpoint")
        elif chk_ids:
            checks_passed.append("checkpoint_vs_structured_candidate_ids_match")
        if "coverage_gaps" in checkpoint:
            chk_gaps = checkpoint.get("coverage_gaps") or []
            out_gaps = (structured.get("meta") or {}).get("coverage_gaps") or []
            if out_gaps != chk_gaps:
                errors.append("Checkpoint coverage_gaps not preserved in structured output")
            else:
                checks_passed.append("checkpoint_coverage_gaps_preserved")
        summary["checkpoint_duplicates"] = len(checkpoint.get("duplicate_candidates") or [])
        summary["checkpoint_overflow"] = len(checkpoint.get("overflow_candidates") or [])

    if md_text and base_obj:
        meta = base_obj.get("meta") or {}
        run_d = str(meta.get("run_date") or "")
        if run_d and run_d not in md_text:
            errors.append(f"Markdown report missing run_date '{run_d}'")
        else:
            checks_passed.append("markdown_contains_run_date")
        for rec in (structured or {}).get("validated_records") or []:
            u = str(rec.get("original_url") or "")
            if u and u not in md_text:
                errors.append(f"Markdown report missing validated URL '{u}'")
                break
        else:
            if structured:
                checks_passed.append("markdown_contains_all_validated_urls")

    if csv_path is not None:
        inv_path = checkpoint_json_path or structured_json_path
        csv_rep = validate_csv_file(csv_path, inventory_json_path=inv_path)
        summary["csv_report"] = csv_rep.to_dict()
        if not csv_rep.ok:
            errors.extend(csv_rep.errors)
        else:
            checks_passed.append("csv_15_column_and_provenance_qa")
        warnings.extend(csv_rep.warnings)

    return CrossFormatIntegrityReport(
        ok=len(errors) == 0,
        checks_passed=checks_passed,
        errors=errors,
        warnings=warnings,
        summary=summary,
    )
