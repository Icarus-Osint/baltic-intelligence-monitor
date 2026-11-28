"""Phase 7 publication-hygiene regression tests (static, offline, no network)."""

from __future__ import annotations

import re
from pathlib import Path

from tests.helpers import AUTOMATION_DIR, ROOT, OfflineTestCase

# Pattern pieces are concatenated so this file itself contains no literal personal path strings.
_PERSONAL_PATH_RE = re.compile("(?i)" + "|".join([r"C:[\\/]+" + "Us" + "ers", "Local" + "Dev", "S-1-5-" + "21-"]))


class PublicationHygieneTests(OfflineTestCase):
    def test_setup_bat_defaults_to_core_mistral_profile(self) -> None:
        text = (AUTOMATION_DIR / "setup.bat").read_text(encoding="utf-8")
        self.assertIn("requirements-core.txt", text)
        self.assertIn("--with-gemini", text)
        self.assertIn("MISTRAL_API_KEY", text)
        self.assertNotIn("OSINT Gemini Automation", text)
        self.assertNotIn("Gemini API anahtarinizi ekleyin", text)
        self.assertNotIn("run_mistral_research.py", text)  # setup never runs the analysis
        self.assertNotIn("schtasks", text.lower())
        self.assertNotIn("Register-ScheduledTask", text)

    def test_remove_weekly_task_is_mistral_only_safe_by_default(self) -> None:
        text = (AUTOMATION_DIR / "remove_weekly_task.ps1").read_text(encoding="utf-8")
        self.assertIn("$TaskName = 'OSINT Mistral Weekly Research'", text)
        self.assertEqual(text.count("Unregister-ScheduledTask"), 1)
        self.assertIn("SIL-MISTRAL", text)
        self.assertIn("-Disable", text)
        self.assertNotIn("Start-ScheduledTask", text)
        self.assertNotIn("Enable-ScheduledTask", text)
        # The legacy Gemini task may only be read, never targeted by a state-changing cmdlet.
        for line in text.splitlines():
            if "Gemini" in line and re.search(r"(Disable|Enable|Unregister|Register|Start)-ScheduledTask", line):
                self.fail(f"Gemini task must never be changed: {line}")

    def test_env_example_lists_mistral_first_and_has_only_placeholders(self) -> None:
        text = (AUTOMATION_DIR / ".env.example").read_text(encoding="utf-8")
        self.assertLess(text.index("MISTRAL_API_KEY"), text.index("GEMINI_API_KEY"))
        self.assertIn("MISTRAL_API_KEY=PASTE_YOUR_MISTRAL_API_KEY_HERE", text)
        self.assertIn("GEMINI_API_KEY=PASTE_YOUR_GEMINI_API_KEY_HERE", text)
        self.assertIn("OPTIONAL", text)

    def test_root_readme_is_allowlisted_honest_and_free_of_personal_data(self) -> None:
        readme = ROOT / "README.md"
        self.assertTrue(readme.exists())
        text = readme.read_text(encoding="utf-8")
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("!README.md", gitignore)
        self.assertNotRegex(text, _PERSONAL_PATH_RE)
        self.assertNotRegex(text, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        for heading in (
            "Research methodology",
            "Architecture",
            "Multilingual validation",
            "Provenance and source integrity",
            "Budget management",
            "Offline replay and testing",
            "Automated quality assurance",
            "Limitations",
            "Ethical principles",
        ):
            self.assertIn(heading, text, f"README missing section: {heading}")
        low = text.lower().replace("*", "")
        self.assertIn("not independent factual verification", low)
        self.assertIn("preliminary", low)
        self.assertIn("do not guarantee the final provider invoice", low)
        for overclaim in ("fully verified", "guarantees accuracy", "100% accurate", "production-grade intelligence"):
            self.assertNotIn(overclaim, low)

    def test_tracked_text_files_contain_no_personal_filesystem_paths(self) -> None:
        for rel in (
            "README.md",
            "automation/setup.bat",
            "automation/remove_weekly_task.ps1",
            "automation/install_weekly_task.ps1",
            "automation/run_now.bat",
            "automation/.env.example",
        ):
            content = (ROOT / Path(rel)).read_text(encoding="utf-8")
            self.assertNotRegex(content, _PERSONAL_PATH_RE, rel)
