"""Tests proving strict provider independence, SDK/credential isolation, budget/retry safety, and secret redaction."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from unittest import mock

import collect_osint_sources as cos
import run_gemini_research as rg
import run_mistral_research as rm
from osint_agent.config import load_settings
from osint_agent.providers.base import ProviderRequest
from osint_agent.providers.gemini import GeminiProvider
from osint_agent.providers.mistral import MistralProvider
from tests.helpers import (
    AUTOMATION_DIR,
    DISCOVERY_PROMPT_MD,
    GDELT_2026_11_22,
    OfflineTestCase,
    build_stub_genai_types,
)


def _run_py_probe(code: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-B", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


class ProvidersAndIndependenceTests(OfflineTestCase):
    def test_independent_imports_never_load_unused_provider(self) -> None:
        auto_path = repr(str(AUTOMATION_DIR))
        probes = [
            (
                f"import sys; sys.path.insert(0, {auto_path}); "
                "import osint_agent.providers.mistral; "
                "assert 'google.genai' not in sys.modules; "
                "assert 'osint_agent.providers.gemini' not in sys.modules; "
                "print('MISTRAL_ONLY_OK')"
            ),
            (
                f"import sys; sys.path.insert(0, {auto_path}); "
                "import osint_agent.providers.gemini; "
                "assert 'google.genai' not in sys.modules; "
                "assert 'osint_agent.providers.mistral' not in sys.modules; "
                "print('GEMINI_LAZY_OK')"
            ),
            (
                f"import sys; sys.path.insert(0, {auto_path}); "
                "import run_mistral_research; "
                "assert 'google.genai' not in sys.modules; "
                "assert 'osint_agent.providers.gemini' not in sys.modules; "
                "print('RM_ISOLATED_OK')"
            ),
            (
                f"import sys; sys.path.insert(0, {auto_path}); "
                "import test_mistral_connection; "
                "assert 'google.genai' not in sys.modules; "
                "assert 'osint_agent.providers.gemini' not in sys.modules; "
                "print('TMC_ISOLATED_OK')"
            ),
            (
                f"import sys; sys.path.insert(0, {auto_path}); "
                "import collect_osint_sources; "
                "assert 'google.genai' not in sys.modules; "
                "assert 'osint_agent.providers.gemini' not in sys.modules; "
                "assert 'osint_agent.providers.mistral' not in sys.modules; "
                "print('COLLECT_ISOLATED_OK')"
            ),
        ]
        for code in probes:
            proc = _run_py_probe(code)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_missing_gemini_sdk_does_not_break_mistral_collector_or_safe_gemini_failure(self) -> None:
        auto_path = repr(str(AUTOMATION_DIR))
        sample_in = repr(str(GDELT_2026_11_22))
        prompt_in = repr(str(DISCOVERY_PROMPT_MD))
        tmp_out = repr(str(self.tmp_dir / "no_sdk_inbox"))
        tmp_log = repr(str(self.tmp_dir / "no_sdk_logs"))
        code = "\n".join([
            "import os, sys",
            "from pathlib import Path",
            "from unittest import mock",
            f"sys.path.insert(0, {auto_path})",
            "sys.modules['google'] = None",
            "sys.modules['google.genai'] = None",
            "sys.modules['google.genai.types'] = None",
            "import run_mistral_research as rm, collect_osint_sources, run_gemini_research as rg",
            "from osint_agent.providers.base import ProviderRequest",
            "from osint_agent.providers.gemini import GeminiProvider",
            f"with mock.patch.object(rm, 'MISTRAL_INBOX_DIR', Path({tmp_out})), \\",
            f"     mock.patch.object(rm, 'LOG_DIR', Path({tmp_log})), \\",
            f"     mock.patch.object(rm, 'PROMPT_FILE', Path({prompt_in})), \\",
            f"     mock.patch.object(sys, 'argv', ['run_mistral_research.py', '--input-json', {sample_in}, '--structured', '--dry-run']):",
            "    assert rm.main() == 0",
            "gp = GeminiProvider(api_key='FAKE_KEY', allow_env_lookup=False)",
            "resp = gp.complete(ProviderRequest(model='gemini-3.1-flash-lite', messages=[{'role': 'user', 'content': 'hi'}], max_tokens=100, structured=True))",
            "assert resp.ok is False and resp.error_type == 'missing_sdk'",
            "print('MISSING_SDK_ISOLATION_OK')",
        ])
        proc = _run_py_probe(code)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("MISSING_SDK_ISOLATION_OK", proc.stdout)

    def test_missing_credentials_for_unused_provider_isolated(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        clean_env_no_gemini = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        clean_env_no_gemini["MISTRAL_API_KEY"] = "FAKE_MISTRAL_KEY_ONLY"
        with mock.patch.dict(os.environ, clean_env_no_gemini, clear=True):
            mp = MistralProvider(settings=settings, allow_env_lookup=False, api_key="FAKE_MISTRAL_KEY_ONLY")
            self.assertTrue(mp.has_credentials)

        clean_env_no_mistral = {k: v for k, v in os.environ.items() if k != "MISTRAL_API_KEY"}
        clean_env_no_mistral["GEMINI_API_KEY"] = "FAKE_GEMINI_KEY_ONLY"
        with mock.patch.dict(os.environ, clean_env_no_mistral, clear=True):
            gp = GeminiProvider(settings=settings, allow_env_lookup=False, api_key="FAKE_GEMINI_KEY_ONLY")
            self.assertTrue(gp.has_credentials)

        # Unconfigured provider fails safely without throwing unhandled crash
        no_cred_mp = MistralProvider(settings=settings, api_key="", allow_env_lookup=False)
        resp_m = no_cred_mp.complete(ProviderRequest(model="mistral-small-latest", messages=[{"role": "user", "content": "x"}], max_tokens=16))
        self.assertFalse(resp_m.ok)
        self.assertEqual(resp_m.error_type, "missing_credentials")

        no_cred_gp = GeminiProvider(settings=settings, api_key="", allow_env_lookup=False)
        resp_g = no_cred_gp.complete(ProviderRequest(model="gemini-3.1-flash-lite", messages=[{"role": "user", "content": "x"}], max_tokens=16))
        self.assertFalse(resp_g.ok)
        self.assertEqual(resp_g.error_type, "missing_credentials")

    def test_provider_schema_isolation_and_structured_unsupported_guard(self) -> None:
        # 1) Provider-specific schema extraction works independently per adapter
        fake_genai = mock.Mock()
        fake_types = mock.Mock()
        fake_types.HttpOptions.return_value = mock.Mock(retry_options=mock.Mock(attempts=1))
        fake_types.GenerateContentConfig.return_value = mock.Mock()
        fake_genai.types = fake_types
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text='{"ok": true}',
            model_version="gemini-unpriced-test-model-001",
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=mock.Mock(prompt_token_count=321, candidates_token_count=45, total_token_count=366),
        )
        fake_genai.Client.return_value = fake_client

        gp = GeminiProvider(api_key="FAKE_G", settings=load_settings(AUTOMATION_DIR), genai_module=fake_genai, allow_env_lookup=False)
        gres = gp.complete(
            ProviderRequest(
                model="gemini-unpriced-test-model",
                messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "USR"}],
                max_tokens=500,
                structured=True,
            )
        )
        self.assertTrue(gres.ok)
        self.assertEqual(gres.finish_reason, "stop")
        self.assertEqual(gres.actual_model, "gemini-unpriced-test-model-001")
        self.assertEqual(gres.prompt_tokens, 321)
        self.assertEqual(gres.completion_tokens, 45)
        self.assertTrue(gres.token_usage_available)
        self.assertFalse(gres.pricing_known)
        self.assertIsNone(gres.estimated_cost_usd)  # Pricing not invented!
        fake_types.GenerateContentConfig.assert_called_once()
        cfg_kwargs = fake_types.GenerateContentConfig.call_args.kwargs
        self.assertEqual(cfg_kwargs["response_mime_type"], "application/json")
        self.assertEqual(cfg_kwargs["system_instruction"], "SYS")

        # 2) If structured config is unsupported in SDK/mock, fail safely with zero fallback to unstructured!
        broken_types = mock.Mock()
        broken_types.HttpOptions.return_value = mock.Mock()
        broken_types.GenerateContentConfig.side_effect = TypeError("unexpected keyword argument 'response_mime_type'")
        fake_genai_bad = mock.Mock(types=broken_types)
        gp_bad = GeminiProvider(api_key="FAKE_G", settings=load_settings(AUTOMATION_DIR), genai_module=fake_genai_bad, allow_env_lookup=False)
        gres_bad = gp_bad.complete(ProviderRequest(model="gemini-3.1-flash-lite", messages=[{"role": "user", "content": "USR"}], max_tokens=500, structured=True))
        self.assertFalse(gres_bad.ok)
        self.assertEqual(gres_bad.error_type, "structured_output_unsupported")
        self.assertEqual(fake_genai_bad.Client.call_count, 0)

    def test_unknown_token_usage_not_zero_and_unknown_pricing_strict_budget_block(self) -> None:
        settings = load_settings(AUTOMATION_DIR)
        # 1) Missing token usage in Mistral stays None (NOT 0!)
        m_body = json.dumps({
            "model": "mistral-small-latest",
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
            "usage": None,
        })
        m_resp = mock.Mock(status_code=200, url=settings.mistral_endpoint, headers={"Content-Type": "application/json"}, text=m_body, content=m_body.encode())
        with mock.patch("requests.Session.request", return_value=m_resp):
            mp = MistralProvider(api_key="FAKE_M", settings=settings, allow_env_lookup=False)
            res_m = mp.complete(ProviderRequest(model="mistral-small-latest", messages=[{"role": "user", "content": "x"}], max_tokens=50, structured=True))
        self.assertTrue(res_m.ok)
        self.assertIsNone(res_m.prompt_tokens)
        self.assertIsNone(res_m.completion_tokens)
        self.assertFalse(res_m.token_usage_available)
        self.assertIsNone(res_m.estimated_cost_usd)

        # 2) Missing usage_metadata in Gemini stays None (NOT 0!)
        fake_genai = mock.Mock()
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text="{}",
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=None,
        )
        fake_genai.Client.return_value = fake_client
        gp = GeminiProvider(api_key="FAKE_G", settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        res_g = gp.complete(ProviderRequest(model="gemini-3.1-flash-lite", messages=[{"role": "user", "content": "x"}], max_tokens=50, structured=True))
        self.assertTrue(res_g.ok)
        self.assertIsNone(res_g.prompt_tokens)
        self.assertIsNone(res_g.completion_tokens)
        self.assertFalse(res_g.token_usage_available)
        self.assertIsNone(res_g.estimated_cost_usd)

        # 3) Strict budget policy blocks unpriced Gemini structured execution unless --allow-unknown-pricing
        inbox = self.tmp_dir / "strict_budget_inbox"
        logs = self.tmp_dir / "strict_budget_logs"
        with mock.patch.object(rg, "INBOX_DIR", inbox), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_KEY"}, clear=False), \
             mock.patch.object(rg.genai, "Client") as mock_ctor:
            rc_dry = rg.main(["--input-json", str(GDELT_2026_11_22), "--model", "gemini-unpriced-test-model", "--structured", "--dry-run"])
            rc_live = rg.main(["--input-json", str(GDELT_2026_11_22), "--model", "gemini-unpriced-test-model", "--structured"])

        self.assertEqual(rc_dry, 5)
        self.assertEqual(rc_live, 5)
        self.assertEqual(mock_ctor.call_count, 0)  # Zero paid API calls made!
        dry_plan = json.loads([p for p in inbox.glob("*_dryrun_*.json")][0].read_text(encoding="utf-8"))
        self.assertFalse(dry_plan["pricing_known"])
        self.assertEqual(dry_plan["cost_status"], "unknown_pricing_blocked")
        self.assertIsNone(dry_plan["total_worst_case_cost_usd"])

    def test_exception_redaction_and_zero_retries_for_both_providers(self) -> None:
        try:
            from google.genai import types as genai_types
        except ImportError:
            genai_types = build_stub_genai_types()

        settings = load_settings(AUTOMATION_DIR)
        g_secret = "SECRET_GEMINI_XYZ_001"
        fake_genai = mock.Mock(types=genai_types)
        fake_client = mock.Mock()
        fake_client.models.generate_content.side_effect = RuntimeError(f"429 failed token={g_secret}")
        fake_genai.Client.return_value = fake_client

        gp = GeminiProvider(api_key=g_secret, settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        resp_g = gp.complete(ProviderRequest(model="gemini-3.1-flash-lite", messages=[{"role": "user", "content": "hi"}], max_tokens=50, structured=True))
        self.assertFalse(resp_g.ok)
        self.assertEqual(fake_client.models.generate_content.call_count, 1)  # Zero retries
        self.assertNotIn(g_secret, resp_g.error)
        self.assertIn("[REDACTED]", resp_g.error)
        # Verify HttpRetryOptions(attempts=1) passed to Client
        self.assertEqual(fake_genai.Client.call_args.kwargs["http_options"].retry_options.attempts, 1)

        m_secret = "SECRET_MISTRAL_XYZ_002"
        with mock.patch(
            "requests.Session.request",
            return_value=mock.Mock(
                status_code=503,
                text=f"bad {m_secret}",
                content=f"bad {m_secret}".encode("utf-8"),
                headers={},
            ),
        ) as mr:
            mp = MistralProvider(api_key=m_secret, settings=settings, allow_env_lookup=False)
            resp_m = mp.complete(ProviderRequest(model="mistral-small-latest", messages=[{"role": "user", "content": "hi"}], max_tokens=50, structured=True))
        self.assertFalse(resp_m.ok)
        self.assertEqual(mr.call_count, 1)  # Zero retries
        self.assertNotIn(m_secret, resp_m.error)
        self.assertIn("[REDACTED]", resp_m.error)

        import requests

        with mock.patch("requests.Session.request", side_effect=requests.Timeout(f"timeout {m_secret}")) as mr_to:
            resp_m_to = MistralProvider(api_key=m_secret, settings=settings, allow_env_lookup=False).complete(
                ProviderRequest(model="mistral-small-latest", messages=[{"role": "user", "content": "hi"}], max_tokens=50, structured=True)
            )
        self.assertFalse(resp_m_to.ok)
        self.assertEqual(mr_to.call_count, 1)
        self.assertNotIn(m_secret, resp_m_to.error)
        self.assertIn("[REDACTED]", resp_m_to.error)

    def test_no_automatic_cross_provider_or_paid_fallback(self) -> None:
        inbox_g = self.tmp_dir / "fb_g"
        inbox_m = self.tmp_dir / "fb_m"
        logs = self.tmp_dir / "fb_logs"
        chk = self.tmp_dir / "fb_chk.json"
        chk.write_text(
            json.dumps({
                "run_date": "2026-11-27",
                "research_window": {"start": "2026-11-21", "end": "2026-11-27", "inclusive": True},
                "candidates": [{"title": "T", "url": "https://err.ee/fb1", "domain": "err.ee"}],
            }),
            encoding="utf-8",
        )

        # Gemini failure must NEVER fall back to Mistral HTTP requests
        fake_client = mock.Mock()
        fake_client.models.generate_content.side_effect = RuntimeError("Gemini outage")
        with mock.patch.object(rg, "INBOX_DIR", inbox_g), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg, "load_dotenv"), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "G_KEY", "MISTRAL_API_KEY": "M_KEY"}, clear=False), \
             mock.patch.object(rg.genai, "Client", return_value=fake_client), \
             mock.patch("requests.Session.request", side_effect=AssertionError("Gemini must never fall back to HTTP/Mistral")):
            rc_g = rg.main(["--input-json", str(chk), "--structured", "--allow-unknown-pricing"])
        self.assertEqual(rc_g, 4)

        # Mistral HTTP 503 failure must NEVER fall back to Gemini SDK or alternate model
        resp_503 = mock.Mock(status_code=503, url=rm.MISTRAL_ENDPOINT, headers={}, text="Service Unavailable", content=b"Service Unavailable")
        with mock.patch.object(rm, "MISTRAL_INBOX_DIR", inbox_m), \
             mock.patch.object(rm, "LOG_DIR", logs), \
             mock.patch.object(rm, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rm, "load_dotenv"), \
             mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "M_KEY", "GEMINI_API_KEY": "G_KEY"}, clear=False), \
             mock.patch("requests.Session.request", return_value=resp_503) as mr, \
             mock.patch.object(rg.genai, "Client", side_effect=AssertionError("Mistral must never fall back to Gemini")), \
             mock.patch.object(sys, "argv", ["run_mistral_research.py", "--input-json", str(chk), "--structured"]):
            rc_m = rm.main()
        self.assertEqual(rc_m, 4)
        self.assertEqual(mr.call_count, 1)

    def test_gemini_verified_pricing_and_thinking_tokens_billed(self) -> None:
        try:
            from google.genai import types as genai_types
        except ImportError:
            genai_types = build_stub_genai_types()
        from osint_agent.config_loader import load_pricing_config

        pricing_cfg = load_pricing_config(AUTOMATION_DIR / "config")
        self.assertEqual(pricing_cfg.model_pricing_per_m.get("gemini-3.1-flash-lite"), (0.25, 1.50))

        fake_genai = mock.Mock(types=genai_types)
        fake_client = mock.Mock()
        fake_client.models.generate_content.return_value = mock.Mock(
            text='{"executive_summary": "ok", "records": []}',
            model_version="gemini-3.1-flash-lite",
            candidates=[mock.Mock(finish_reason="STOP")],
            usage_metadata=mock.Mock(
                prompt_token_count=1000,
                candidates_token_count=400,
                thoughts_token_count=200,
                total_token_count=1600,
            ),
        )
        fake_genai.Client.return_value = fake_client

        settings = load_settings(AUTOMATION_DIR)
        gp = GeminiProvider(api_key="FAKE_G", settings=settings, genai_module=fake_genai, allow_env_lookup=False)
        res = gp.complete(
            ProviderRequest(
                model="gemini-3.1-flash-lite",
                messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "USR"}],
                max_tokens=3500,
                structured=True,
            )
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pricing_known)
        self.assertTrue(res.token_usage_available)
        self.assertEqual(res.prompt_tokens, 1000)
        self.assertEqual(res.completion_tokens, 600)
        self.assertEqual(res.total_tokens, 1600)
        self.assertAlmostEqual(res.estimated_cost_usd or 0.0, 0.00115, places=8)
        self.assertEqual(res.raw_metadata["candidates_token_count"], 400)
        self.assertEqual(res.raw_metadata["thoughts_token_count"], 200)

    def test_gemini_verified_pricing_dry_run_enforces_budget_without_bypass(self) -> None:
        inbox_ok = self.tmp_dir / "verified_dry_ok"
        inbox_cap = self.tmp_dir / "verified_dry_cap"
        logs = self.tmp_dir / "verified_dry_logs"
        with mock.patch.object(rg, "CONFIG_DIR", AUTOMATION_DIR / "config"), \
             mock.patch.object(rg, "INBOX_DIR", inbox_ok), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg.genai, "Client") as mock_ctor:
            rc_ok = rg.main([
                "--input-json", str(GDELT_2026_11_22),
                "--sample-size", "4",
                "--batch-size", "4",
                "--model", "gemini-3.1-flash-lite",
                "--structured",
                "--max-tokens", "3500",
                "--max-total-cost", "0.02",
                "--dry-run",
            ])
        self.assertEqual(rc_ok, 0)
        self.assertEqual(mock_ctor.call_count, 0)
        plan_ok = json.loads([p for p in inbox_ok.glob("*_dryrun_*.json")][0].read_text(encoding="utf-8"))
        self.assertTrue(plan_ok["pricing_known"])
        self.assertEqual(plan_ok["cost_status"], "estimated")
        self.assertTrue(plan_ok["all_batches_fit_within_ceiling"])

        with mock.patch.object(rg, "CONFIG_DIR", AUTOMATION_DIR / "config"), \
             mock.patch.object(rg, "INBOX_DIR", inbox_cap), \
             mock.patch.object(rg, "LOG_DIR", logs), \
             mock.patch.object(rg, "PROMPT_FILE", DISCOVERY_PROMPT_MD), \
             mock.patch.object(rg.genai, "Client") as mock_ctor_cap:
            rc_cap = rg.main([
                "--input-json", str(GDELT_2026_11_22),
                "--sample-size", "4",
                "--batch-size", "4",
                "--model", "gemini-3.1-flash-lite",
                "--structured",
                "--max-tokens", "3500",
                "--max-total-cost", "0.0001",
                "--dry-run",
            ])
        self.assertEqual(rc_cap, 5)
        self.assertEqual(mock_ctor_cap.call_count, 0)
        plan_cap = json.loads([p for p in inbox_cap.glob("*_dryrun_*.json")][0].read_text(encoding="utf-8"))
        self.assertTrue(plan_cap["pricing_known"])
        self.assertEqual(plan_cap["cost_status"], "estimated")
        self.assertFalse(plan_cap["all_batches_fit_within_ceiling"])
        self.assertGreater(plan_cap["total_worst_case_cost_usd"], 0.0001)
