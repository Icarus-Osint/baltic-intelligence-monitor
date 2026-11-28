"""Phase 7 publication-hygiene regression tests (static, offline, no network)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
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

    def test_offline_ci_gemini_absence_check_handles_all_three_cases(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "offline-ci.yml").read_text(encoding="utf-8")
        # Ensure all continuation lines inside the run: | block keep YAML block indentation (>=10 spaces).
        in_env_run = False
        lines = workflow.splitlines()
        for idx, line in enumerate(lines):
            if "Verify clean offline environment" in line:
                for sub in lines[idx + 1 :]:
                    if sub.strip().startswith("- name:"):
                        break
                    if sub.strip() == "run: |":
                        in_env_run = True
                        continue
                    if in_env_run and sub.strip():
                        self.assertGreaterEqual(len(sub) - len(sub.lstrip(" ")), 10, f"Bad YAML indent: {sub!r}")
                break
        m = re.search(r'python -B -c "(import importlib\.util, sys.*?)"\n', workflow, re.DOTALL)
        self.assertIsNotNone(m, "Could not locate Gemini SDK check snippet in offline-ci.yml")
        ci_snippet = m.group(1)

        def run_isolated(pkg_root: Path) -> subprocess.CompletedProcess[str]:
            # Strip site-packages/dist-packages so installed dev extras never mask Case 1 / Case 2.
            wrapper = (
                "import importlib, sys\n"
                "sys.path[:] = [p for p in sys.path if 'site-packages' not in p and 'dist-packages' not in p]\n"
                f"sys.path.insert(0, {repr(str(pkg_root))})\n"
                "importlib.invalidate_caches()\n"
                f"{ci_snippet}"
            )
            return subprocess.run(
                [sys.executable, "-B", "-I", "-c", wrapper],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )

        # Case 1: No google package installed at all -> must pass cleanly (0)
        no_google_dir = self.tmp_dir / "site_no_google"
        no_google_dir.mkdir()
        p1 = run_isolated(no_google_dir)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        self.assertIn("Core env clean on Python", p1.stdout)

        # Case 2: google namespace package present without google.genai -> must pass cleanly (0)
        ns_only_dir = self.tmp_dir / "site_ns_only"
        (ns_only_dir / "google").mkdir(parents=True)
        p2 = run_isolated(ns_only_dir)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertIn("Core env clean on Python", p2.stdout)

        # Case 3: google.genai installed -> CI safeguard MUST fail cleanly (non-zero + AssertionError)
        with_genai_dir = self.tmp_dir / "site_with_genai"
        genai_pkg = with_genai_dir / "google" / "genai"
        genai_pkg.mkdir(parents=True)
        (genai_pkg / "__init__.py").write_text("# dummy genai\n", encoding="utf-8")
        p3 = run_isolated(with_genai_dir)
        self.assertNotEqual(p3.returncode, 0)
        self.assertIn("google.genai must not be installed in core CI", p3.stderr)
