"""Offline CLI for 15-column final CSV Quality Assurance & cross-format verification.

Requires ONLY core packages / stdlib (never imports Gemini or Mistral LLM clients).
Exit codes:
  0 = QA passed
  1 = QA errors detected
  2 = missing file or invalid CLI arguments
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

AUTOMATION_DIR = Path(__file__).resolve().parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent.export.csv_qa import (  # noqa: E402
    validate_csv_file,
    verify_cross_format_integrity,
)
from osint_agent.export.json_exporter import write_json_atomic  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate final 15-column OSINT CSV and optional JSON/Audit/Markdown cross-format integrity."
    )
    parser.add_argument("--csv", type=Path, required=True, help="Path to final 15-column curated CSV file")
    parser.add_argument(
        "--inventory-json",
        type=Path,
        default=None,
        help="Optional GDELT raw checkpoint or reconciled inventory JSON to check URL membership & coverage gaps",
    )
    parser.add_argument("--structured-json", type=Path, default=None, help="Optional structured JSON output")
    parser.add_argument("--audit-json", type=Path, default=None, help="Optional structured audit JSON output")
    parser.add_argument("--markdown", type=Path, default=None, help="Optional consolidated Markdown report")
    parser.add_argument("--report-json", type=Path, default=None, help="Optional path to write atomic JSON QA report")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if argv is not None:
        args = parse_args(argv)
    elif sys.argv and Path(sys.argv[0]).name == Path(__file__).name:
        args = parse_args(sys.argv[1:])
    else:
        args = parse_args([])

    for label, path in (
        ("--csv", args.csv),
        ("--inventory-json", args.inventory_json),
        ("--structured-json", args.structured_json),
        ("--audit-json", args.audit_json),
        ("--markdown", args.markdown),
    ):
        if path is not None and not path.exists():
            print(f"ERROR: {label} file not found: {path}", file=sys.stderr)
            return 2

    if any((args.structured_json, args.audit_json, args.markdown)):
        cross = verify_cross_format_integrity(
            structured_json_path=args.structured_json,
            audit_json_path=args.audit_json,
            markdown_path=args.markdown,
            checkpoint_json_path=args.inventory_json,
            csv_path=args.csv,
        )
        payload = cross.to_dict()
        passed = cross.ok
        csv_summary = (cross.summary.get("csv_report") or {})
        print(
            f"CROSS_FORMAT_QA: status={'PASS' if passed else 'FAIL'} "
            f"checks={len(cross.checks_passed)} errors={len(cross.errors)} warnings={len(cross.warnings)} "
            f"csv_rows={csv_summary.get('row_count', 0)}"
        )
        print(f"QA_SCOPE: {cross.qa_scope_disclaimer}")
        for err in cross.errors:
            print(f"ERROR: {err}")
        for warn in cross.warnings:
            print(f"WARNING: {warn}")
    else:
        report = validate_csv_file(args.csv, inventory_json_path=args.inventory_json)
        payload = report.to_dict()
        passed = report.ok
        if report.coverage_status == "unknown_legacy_inventory":
            gaps_label = "unknown(legacy)"
        elif report.coverage_status == "not_checked":
            gaps_label = "n/a"
        else:
            gaps_label = str(report.coverage_gap_count if report.coverage_gap_count is not None else len(report.coverage_gaps))
        print(
            f"CSV_QA: status={'PASS' if passed else 'FAIL'} rows={report.row_count} "
            f"bom={report.has_utf8_bom} errors={len(report.errors)} warnings={len(report.warnings)} "
            f"verification={report.verification_counts} gaps={gaps_label}"
        )
        print(f"QA_SCOPE: {report.qa_scope_disclaimer}")
        for err in report.errors:
            print(f"ERROR: {err}")
        for warn in report.warnings:
            print(f"WARNING: {warn}")

    if args.report_json is not None:
        write_json_atomic(args.report_json, payload)

    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
