"""Read-only QA tests for the 15-column final CSV schema and Verification_Status rules."""

from __future__ import annotations

import csv
import json
import unittest

from tests.helpers import CSV_2026_11_22, GDELT_2026_11_22, OfflineTestCase

EXPECTED_CSV_COLUMNS = [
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
]

ALLOWED_VERIFICATION_STATUSES = {"Verified", "Partially verified", "Not verified"}


class CsvSchemaBaselineTests(OfflineTestCase):
    def test_final_15_column_csv_schema_and_verification_statuses(self) -> None:
        self.assertTrue(CSV_2026_11_22.exists(), f"Missing baseline CSV: {CSV_2026_11_22}")
        raw_text = CSV_2026_11_22.read_text(encoding="utf-8")
        self.assertNotIn("vertexaisearch.cloud.google.com", raw_text)

        gdelt_data = json.loads(GDELT_2026_11_22.read_text(encoding="utf-8"))
        candidate_urls = {c["url"] for c in gdelt_data["candidates"]}

        with CSV_2026_11_22.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))

        self.assertGreater(len(rows), 1)
        header, body = rows[0], rows[1:]
        self.assertEqual(header, EXPECTED_CSV_COLUMNS)
        self.assertEqual(len(body), 20)

        seen_urls: set[str] = set()
        for row_num, row in enumerate(body, start=2):
            self.assertEqual(len(row), 15, f"Row {row_num} column count mismatch")
            url = row[5]
            ver_status = row[13]
            self.assertIn(url, candidate_urls, f"Row {row_num} URL not in GDELT inventory: {url}")
            self.assertNotIn(url, seen_urls, f"Duplicate URL in CSV: {url}")
            seen_urls.add(url)
            self.assertIn(ver_status, ALLOWED_VERIFICATION_STATUSES, f"Invalid status: {ver_status}")
            self.assertTrue(all(cell.strip() for cell in row), f"Empty field in row {row_num}")


if __name__ == "__main__":
    unittest.main()
