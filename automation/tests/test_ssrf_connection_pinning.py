"""Offline connection-level SSRF, DNS rebinding, TLS/SNI, proxy bypass, and redirect tests."""

from __future__ import annotations

import contextlib
import io
import os
import socket
import ssl
import sys
import unittest
from pathlib import Path
from unittest import mock

import urllib3.connection

AUTOMATION_DIR = Path(__file__).resolve().parents[1]
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from osint_agent.http_client import (  # noqa: E402
    HttpClient,
    SSRFBlockedError,
    _PinnedHTTPConnection,
    _PinnedPublicHTTPAdapter,
    build_page_http_policy,
    validate_and_resolve_public_http_url,
    validate_public_http_url,
)
from osint_agent.config import ProjectSettings, load_settings  # noqa: E402


def _make_settings() -> ProjectSettings:
    return load_settings(AUTOMATION_DIR)


def _http_bytes(
    status: int = 200,
    reason: str = "OK",
    headers: dict[str, str] | None = None,
    body: bytes = b"<html><body><p>Public OSINT content</p></body></html>",
) -> bytes:
    hdrs = {"Content-Length": str(len(body)), "Connection": "close"}
    if headers:
        hdrs.update(headers)
    lines = [f"HTTP/1.1 {status} {reason}".encode("ascii")]
    for key, value in hdrs.items():
        lines.append(f"{key}: {value}".encode("ascii"))
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


class _FakeConnectedSocket:
    """In-memory TCP socket stub recording target IP/family/options and serving HTTP bytes."""

    def __init__(
        self,
        family: int,
        sock_type: int,
        responder,
        records: list[dict[str, object]],
        connect_error: OSError | None = None,
    ) -> None:
        self.family = family
        self.type = sock_type
        self._responder = responder
        self._records = records
        self._connect_error = connect_error
        self.record: dict[str, object] = {
            "family": family,
            "type": sock_type,
            "connected_addr": None,
            "setsockopt": [],
            "timeout": None,
            "sent_bytes": b"",
            "closed": False,
        }
        self._records.append(self.record)
        self._sent_chunks: list[bytes] = []
        self._resp_stream: io.BytesIO | None = None

    def setsockopt(self, level: int, optname: int, value: int) -> None:
        self.record["setsockopt"].append((level, optname, value))  # type: ignore[union-attr]

    def settimeout(self, value: float | None) -> None:
        self.record["timeout"] = value

    def bind(self, addr: object) -> None:
        self.record["bound_addr"] = addr

    def connect(self, addr: tuple[object, ...]) -> None:
        self.record["connected_addr"] = addr
        if self._connect_error is not None:
            raise self._connect_error

    def sendall(self, data: bytes) -> None:
        self._sent_chunks.append(bytes(data))
        self.record["sent_bytes"] = b"".join(self._sent_chunks)

    def send(self, data: bytes) -> int:
        self.sendall(data)
        return len(data)

    def makefile(self, mode: str = "rb", *args, **kwargs):
        if self._resp_stream is None:
            raw_req = b"".join(self._sent_chunks)
            raw_resp = self._responder(self.record, raw_req)
            self._resp_stream = io.BytesIO(raw_resp)
        return self._resp_stream

    def getpeername(self) -> object:
        return self.record["connected_addr"]

    def getsockopt(self, level: int, optname: int) -> int:
        return 0

    def close(self) -> None:
        self.record["closed"] = True


def _addrinfo_v4(ip: str, port: int = 80):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))]


def _addrinfo_v6(ip: str, port: int = 80):
    return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port, 0, 0))]


class SsrfConnectionPinningTests(unittest.TestCase):
    """Comprehensive offline SSRF security tests using mocked DNS and socket layers."""

    def _run_with_fake_sockets(self, responder, socket_factory_override=None):
        records: list[dict[str, object]] = []

        def fake_socket(family=socket.AF_INET, sock_type=socket.SOCK_STREAM, proto=0):
            if socket_factory_override is not None:
                return socket_factory_override(family, sock_type, responder, records)
            return _FakeConnectedSocket(family, sock_type, responder, records)

        return records, mock.patch.object(socket, "socket", side_effect=fake_socket)

    def test_dns_rebinding_toctou_prevented_by_connection_pinning(self) -> None:
        """Even if a second DNS lookup would return 127.0.0.1, connect binds strictly to initial validated IP."""
        dns_answers = [
            _addrinfo_v4("93.184.216.34", 80),
            _addrinfo_v4("127.0.0.1", 80),
        ]

        def responder(rec, raw_req):
            return _http_bytes(200, "OK", body=b"<html><body>Pinned OK</body></html>")

        records, sock_patch = self._run_with_fake_sockets(responder)
        with (
            mock.patch.object(socket, "getaddrinfo", side_effect=dns_answers) as gai_mock,
            sock_patch,
        ):
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            result = client.request("GET", "http://rebind.example/article?id=1")

        self.assertTrue(result.ok, msg=result.error)
        self.assertEqual(result.status_code, 200)
        self.assertIn("Pinned OK", result.text)
        self.assertEqual(gai_mock.call_count, 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["connected_addr"], ("93.184.216.34", 80))
        self.assertEqual(records[0]["family"], socket.AF_INET)
        sent_text = records[0]["sent_bytes"].decode("ascii", errors="replace")
        self.assertIn("Host: rebind.example", sent_text)
        self.assertNotIn("Host: 93.184.216.34", sent_text)

    def test_https_preserves_tls_sni_and_certificate_hostname_verification(self) -> None:
        """HTTPS connections bind TCP to pinned IP while TLS verifies certificate against original hostname."""
        tls_wrap_calls: list[dict[str, object]] = []

        class _FakeWrappedTlsSocket:
            def __init__(self, inner_sock: _FakeConnectedSocket) -> None:
                self._inner = inner_sock

            def makefile(self, mode="rb", *args, **kwargs):
                return self._inner.makefile(mode, *args, **kwargs)

            def sendall(self, data: bytes) -> None:
                self._inner.sendall(data)

            def send(self, data: bytes) -> int:
                return self._inner.send(data)

            def settimeout(self, val) -> None:
                self._inner.settimeout(val)

            def selected_alpn_protocol(self) -> str | None:
                return None

            def close(self) -> None:
                self._inner.close()

        def fake_ssl_wrap(**kwargs):
            tls_wrap_calls.append(kwargs)
            return _FakeWrappedTlsSocket(kwargs["sock"]), True

        def responder(rec, raw_req):
            return _http_bytes(200, "OK", body=b"TLS verified body")

        records, sock_patch = self._run_with_fake_sockets(responder)
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=_addrinfo_v4("93.184.216.34", 443)) as gai_mock,
            sock_patch,
            mock.patch.object(
                urllib3.connection,
                "_ssl_wrap_socket_and_match_hostname",
                side_effect=fake_ssl_wrap,
            ),
        ):
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            result = client.request("GET", "https://tls-check.example/story")

        self.assertTrue(result.ok, msg=result.error)
        self.assertEqual(result.text, "TLS verified body")
        self.assertEqual(gai_mock.call_count, 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["connected_addr"], ("93.184.216.34", 443))
        self.assertEqual(len(tls_wrap_calls), 1)
        self.assertEqual(tls_wrap_calls[0]["server_hostname"], "tls-check.example")
        self.assertIn(tls_wrap_calls[0]["cert_reqs"], (ssl.CERT_REQUIRED, "CERT_REQUIRED"))
        self.assertNotEqual(tls_wrap_calls[0]["assert_hostname"], False)
        sent_text = records[0]["sent_bytes"].decode("ascii", errors="replace")
        self.assertIn("Host: tls-check.example", sent_text)

    def test_verify_false_rejected_by_pinned_adapter(self) -> None:
        """Disabling TLS verification fails closed even when invoked directly on the pinned adapter."""
        adapter = _PinnedPublicHTTPAdapter(max_retries=0)
        req = mock.MagicMock()
        req.url = "https://public.example/page"
        with self.assertRaises(SSRFBlockedError):
            adapter.send(req, verify=False)

    def test_mixed_public_and_non_public_ipv4_ipv6_records_rejected_fail_closed(self) -> None:
        """If DNS returns ANY non-public IPv4 or IPv6 record alongside a public IP, block without connecting."""
        bad_records = [
            _addrinfo_v4("93.184.216.34") + _addrinfo_v4("10.0.0.5"),
            _addrinfo_v4("93.184.216.34") + _addrinfo_v4("100.64.0.1"),  # CGNAT
            _addrinfo_v4("93.184.216.34") + _addrinfo_v4("169.254.169.254"),  # IMDS
            _addrinfo_v4("93.184.216.34") + _addrinfo_v4("224.0.0.1"),  # Multicast
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("::1"),  # IPv6 loopback
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("fc00::1"),  # IPv6 ULA
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("fe80::1"),  # IPv6 link-local
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("fe80::1%eth0"),  # Scoped link-local
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("::ffff:127.0.0.1"),  # IPv4-mapped loopback
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("::ffff:93.184.216.34"),  # IPv4-mapped disallowed
            _addrinfo_v4("93.184.216.34") + _addrinfo_v6("2002:7f00:0001::1"),  # 6to4 -> 127.0.0.1
        ]
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes())
        client = HttpClient(policy=build_page_http_policy(_make_settings()))

        for idx, addr_list in enumerate(bad_records):
            with self.subTest(case=idx):
                with mock.patch.object(socket, "getaddrinfo", return_value=addr_list), sock_patch:
                    res = client.request("GET", f"http://dual-stack-{idx}.example/news")
                self.assertFalse(res.ok)
                self.assertEqual(res.error_type, "blocked_private_network")
        self.assertEqual(len(records), 0)

    def test_valid_public_ipv6_is_pinned_and_connected_via_af_inet6(self) -> None:
        """Public IPv6 DNS resolution pins the AF_INET6 literal without re-resolution."""
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes(200, body=b"IPv6 OK"))
        public_v6 = "2606:2800:220:1:248:1893:25c8:1946"
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=_addrinfo_v6(public_v6, 80)) as gai_mock,
            sock_patch,
        ):
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            res = client.request("GET", "http://ipv6-public.example/report")

        self.assertTrue(res.ok, msg=res.error)
        self.assertEqual(res.text, "IPv6 OK")
        self.assertEqual(gai_mock.call_count, 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["family"], socket.AF_INET6)
        self.assertEqual(records[0]["connected_addr"], (public_v6, 80))

    def test_dns_failure_and_empty_resolution_fail_closed(self) -> None:
        """DNS resolution failures and empty answers must fail closed and open zero sockets."""
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes())
        client = HttpClient(policy=build_page_http_policy(_make_settings()))

        with mock.patch.object(socket, "getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")), sock_patch:
            ok, reason = validate_public_http_url("https://missing-host.example/article", resolve_dns=True)
            res = client.request("GET", "https://missing-host.example/article")
        self.assertFalse(ok)
        self.assertIn("DNS resolution failed", reason)
        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "blocked_private_network")

        with mock.patch.object(socket, "getaddrinfo", return_value=[]), sock_patch:
            res_empty = client.request("GET", "https://empty-dns.example/article")
        self.assertFalse(res_empty.ok)
        self.assertEqual(res_empty.error_type, "blocked_private_network")
        self.assertEqual(len(records), 0)

    def test_embedded_credentials_disallowed_schemes_and_invalid_ports_blocked(self) -> None:
        """URLs with userinfo, non-HTTP schemes, or invalid ports are rejected before DNS or sockets."""
        bad_urls = [
            "https://user:secret@public.example/article",
            "http://admin@public.example/article",
            "file:///etc/passwd",
            "gopher://public.example/1",
            "ftp://public.example/file",
            "https://public.example:99999/badport",
            "https://[fe80::1]/scoped",
            "https://[::ffff:127.0.0.1]/mapped",
            "http://100.64.0.5/cgnat",
            "http://metadata.google.internal/computeMetadata/v1/",
        ]
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes())
        client = HttpClient(policy=build_page_http_policy(_make_settings()))

        with mock.patch.object(socket, "getaddrinfo") as gai_mock, sock_patch:
            for url in bad_urls:
                with self.subTest(url=url):
                    ok, _reason, _ips, _host, _port = validate_and_resolve_public_http_url(url, resolve_dns=True)
                    self.assertFalse(ok)
                    res = client.request("GET", url)
                    self.assertFalse(res.ok)
                    self.assertEqual(res.error_type, "blocked_private_network")
        self.assertEqual(gai_mock.call_count, 0)
        self.assertEqual(len(records), 0)

    def test_unpinned_connection_and_adapter_bypass_fail_closed(self) -> None:
        """Direct calls to _PinnedPublicHTTPAdapter or _PinnedHTTPConnection without a pin fail closed."""
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes())
        adapter = _PinnedPublicHTTPAdapter(max_retries=0)
        req = mock.MagicMock()
        req.url = "https://public.example/direct"

        with sock_patch:
            with self.assertRaises(SSRFBlockedError):
                adapter.send(req)
            conn = _PinnedHTTPConnection("public.example", 80)
            with self.assertRaises(SSRFBlockedError):
                conn._new_conn()
        self.assertEqual(len(records), 0)

    def test_env_proxies_ignored_and_explicit_proxies_rejected(self) -> None:
        """trust_env is disabled, HTTP(S)_PROXY env vars cannot bypass validation, and explicit proxies fail closed."""
        records, sock_patch = self._run_with_fake_sockets(lambda *_: _http_bytes(200, body=b"Direct public OK"))
        env_proxies = {
            "HTTP_PROXY": "http://127.0.0.1:8080",
            "HTTPS_PROXY": "http://127.0.0.1:8080",
            "ALL_PROXY": "socks5h://127.0.0.1:9050",
        }
        with (
            mock.patch.dict(os.environ, env_proxies, clear=False),
            mock.patch.object(socket, "getaddrinfo", return_value=_addrinfo_v4("93.184.216.34", 80)),
            sock_patch,
        ):
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            self.assertFalse(client._session.trust_env)
            res = client.request("GET", "http://proxy-env-test.example/news")
            self.assertTrue(res.ok, msg=res.error)
            self.assertEqual(records[0]["connected_addr"], ("93.184.216.34", 80))

            # Injecting proxies into session must fail closed.
            client._session.proxies = {"http": "http://127.0.0.1:8080"}
            blocked = client.request("GET", "http://proxy-env-test.example/news")
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.error_type, "blocked_private_network")

        adapter = _PinnedPublicHTTPAdapter(max_retries=0)
        with self.assertRaises(SSRFBlockedError):
            adapter.proxy_manager_for("http://127.0.0.1:8080")
        mock_req = mock.MagicMock()
        mock_req.url = "http://proxy-env-test.example/news"
        with self.assertRaises(SSRFBlockedError):
            adapter.send(mock_req, proxies={"http": "http://127.0.0.1:8080"})

    def test_redirect_to_private_or_rebinding_target_blocked_before_connect(self) -> None:
        """Redirects resolving to private IPs or metadata endpoints are blocked with zero second socket connects."""
        def responder(rec, raw_req):
            if rec["connected_addr"] == ("93.184.216.34", 80):
                return _http_bytes(
                    302,
                    "Found",
                    headers={"Location": "http://internal-redirect.example/secret"},
                    body=b"",
                )
            return _http_bytes(200, body=b"should-not-connect")

        records, sock_patch = self._run_with_fake_sockets(responder)
        dns_sequence = [
            _addrinfo_v4("93.184.216.34", 80),
            _addrinfo_v4("10.20.30.40", 80),
        ]
        with mock.patch.object(socket, "getaddrinfo", side_effect=dns_sequence), sock_patch:
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            res = client.request("GET", "http://origin-public.example/start")

        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "blocked_private_network")
        self.assertIn("non-public", res.error.lower())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["connected_addr"], ("93.184.216.34", 80))

    def test_cross_origin_redirect_strips_sensitive_headers_and_pins_new_host(self) -> None:
        """Cross-origin redirects strip Authorization/Proxy-Authorization/Cookie and pin the target IP."""
        def responder(rec, raw_req):
            addr = rec["connected_addr"]
            if addr == ("93.184.216.34", 80):
                return _http_bytes(
                    302,
                    "Found",
                    headers={
                        "Location": "http://origin-b.example/final",
                        "Set-Cookie": "sid=secret_session_cookie; Path=/",
                    },
                    body=b"",
                )
            return _http_bytes(200, "OK", body=b"Destination B")

        records, sock_patch = self._run_with_fake_sockets(responder)

        def fake_gai(host, port, *args, **kwargs):
            if host == "origin-a.example":
                return _addrinfo_v4("93.184.216.34", 80)
            if host == "origin-b.example":
                return _addrinfo_v4("93.184.216.35", 80)
            raise socket.gaierror(f"Unexpected host {host}")

        with mock.patch.object(socket, "getaddrinfo", side_effect=fake_gai), sock_patch:
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            res = client.request(
                "GET",
                "http://origin-a.example/start",
                params={"token": "one"},
                headers={
                    "Authorization": "Bearer super_secret_token",
                    "Proxy-Authorization": "Basic abc123",
                    "Cookie": "auth=xyz",
                    "Accept": "text/html",
                },
            )

        self.assertTrue(res.ok, msg=res.error)
        self.assertEqual(res.text, "Destination B")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["connected_addr"], ("93.184.216.34", 80))
        self.assertEqual(records[1]["connected_addr"], ("93.184.216.35", 80))

        hop1_req = records[0]["sent_bytes"].decode("ascii", errors="replace")
        hop2_req = records[1]["sent_bytes"].decode("ascii", errors="replace")
        self.assertIn("Authorization: Bearer super_secret_token", hop1_req)
        self.assertIn("GET /start?token=one HTTP/1.1", hop1_req)

        self.assertIn("Host: origin-b.example", hop2_req)
        self.assertIn("GET /final HTTP/1.1", hop2_req)
        self.assertIn("Accept: text/html", hop2_req)
        self.assertNotIn("Authorization:", hop2_req)
        self.assertNotIn("Proxy-Authorization:", hop2_req)
        self.assertNotIn("Cookie:", hop2_req)
        self.assertNotIn("super_secret_token", hop2_req)
        self.assertNotIn("secret_session_cookie", hop2_req)

    def test_redirect_with_embedded_credentials_or_excess_hops_blocked(self) -> None:
        """Redirects with embedded credentials or exceeding max_redirects are blocked cleanly."""
        def responder_creds(rec, raw_req):
            return _http_bytes(
                302,
                "Found",
                headers={"Location": "http://user:pass@origin-b.example/final"},
                body=b"",
            )

        records, sock_patch = self._run_with_fake_sockets(responder_creds)
        with mock.patch.object(socket, "getaddrinfo", return_value=_addrinfo_v4("93.184.216.34", 80)), sock_patch:
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            res = client.request("GET", "http://origin-a.example/start")
        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "blocked_private_network")
        self.assertEqual(len(records), 1)

        def responder_loop(rec, raw_req):
            return _http_bytes(
                302,
                "Found",
                headers={"Location": "http://origin-a.example/next"},
                body=b"",
            )

        records_loop, sock_patch_loop = self._run_with_fake_sockets(responder_loop)
        with mock.patch.object(socket, "getaddrinfo", return_value=_addrinfo_v4("93.184.216.34", 80)), sock_patch_loop:
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            res_loop = client.request("GET", "http://origin-a.example/start")
        self.assertFalse(res_loop.ok)
        self.assertEqual(res_loop.error_type, "blocked_private_network")
        self.assertIn("Too many redirects", res_loop.error)
        self.assertEqual(len(records_loop), client.policy.max_redirects + 1)

    def test_non_blocking_policies_do_not_require_pin_context(self) -> None:
        """GDELT/LLM policies with block_private_networks=False continue working via standard adapters."""
        settings = _make_settings()
        from osint_agent.http_client import build_gdelt_http_policy, build_llm_http_policy

        for policy in (build_gdelt_http_policy(settings), build_llm_http_policy(settings)):
            client = HttpClient(policy=policy)
            self.assertFalse(policy.block_private_networks)
            self.assertNotIsInstance(client._session.adapters["https://"], _PinnedPublicHTTPAdapter)

    def test_keepalive_pool_cleared_when_resolved_ips_change_and_public_ip_literal_pinned(self) -> None:
        """Pool clears if origin's resolved IP set changes across requests; public IP literals connect without DNS."""
        dns_answers = [
            _addrinfo_v4("93.184.216.34", 80),
            _addrinfo_v4("93.184.216.35", 80),
        ]

        def responder(rec, raw_req):
            return _http_bytes(200, "OK", headers={"Connection": "keep-alive"}, body=b"OK")

        records, sock_patch = self._run_with_fake_sockets(responder)
        with mock.patch.object(socket, "getaddrinfo", side_effect=dns_answers) as gai_mock, sock_patch:
            client = HttpClient(policy=build_page_http_policy(_make_settings()))
            r1 = client.request("GET", "http://rotating.example/1")
            r2 = client.request("GET", "http://rotating.example/2")
            r3 = client.request("GET", "http://93.184.216.36/literal")

        self.assertTrue(r1.ok, msg=r1.error)
        self.assertTrue(r2.ok, msg=r2.error)
        self.assertTrue(r3.ok, msg=r3.error)
        self.assertEqual(gai_mock.call_count, 2)
        self.assertEqual(
            [rec["connected_addr"] for rec in records],
            [("93.184.216.34", 80), ("93.184.216.35", 80), ("93.184.216.36", 80)],
        )


if __name__ == "__main__":
    unittest.main()
