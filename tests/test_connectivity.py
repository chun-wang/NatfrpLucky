from __future__ import annotations

import unittest

import requests

from natfrp_lucky.connectivity import collect_domain_statuses, probe_domain


class FakeResponse:
    def __init__(self, status_code: int = 200, url: str = "") -> None:
        self.status_code = status_code
        self.url = url
        self.closed = False

    def close(self) -> None:
        self.closed = True


class RecordingRequester:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, dict[str, object]]] = []

    def __call__(self, url: str, **kwargs: object) -> FakeResponse:
        self.calls.append((url, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, FakeResponse)
        return outcome


class ProbeDomainTests(unittest.TestCase):
    def test_https_success_is_online(self) -> None:
        response = FakeResponse(200, "https://example.com/")
        requester = RecordingRequester([response])

        result = probe_domain("example.com", timeout=1.5, requester=requester)

        self.assertEqual(result["state"], "online")
        self.assertTrue(result["ok"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["scheme"], "https")
        self.assertEqual(result["url"], "https://example.com/")
        self.assertEqual(result["final_url"], "https://example.com/")
        self.assertTrue(response.closed)
        self.assertEqual(len(requester.calls), 1)
        self.assertEqual(requester.calls[0][0], "https://example.com/")
        self.assertTrue(requester.calls[0][1]["stream"])
        self.assertEqual(requester.calls[0][1]["timeout"], 1.5)

    def test_https_5xx_is_unhealthy_without_http_fallback(self) -> None:
        requester = RecordingRequester([FakeResponse(503, "https://example.com/")])

        result = probe_domain("example.com", requester=requester)

        self.assertEqual(result["state"], "unhealthy")
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 503)
        self.assertEqual(result["scheme"], "https")
        self.assertEqual(len(requester.calls), 1)

    def test_https_failure_falls_back_to_http(self) -> None:
        response = FakeResponse(404, "http://example.com/")
        requester = RecordingRequester(
            [requests.exceptions.SSLError("certificate verify failed"), response]
        )

        result = probe_domain("example.com", requester=requester)

        self.assertEqual(result["state"], "online")
        self.assertTrue(result["ok"])
        self.assertEqual(result["http_status"], 404)
        self.assertEqual(result["scheme"], "http")
        self.assertEqual(result["url"], "http://example.com/")
        self.assertEqual(result["error"], "")
        self.assertEqual(
            [call[0] for call in requester.calls],
            ["https://example.com/", "http://example.com/"],
        )
        self.assertTrue(response.closed)

    def test_offline_combines_https_and_http_errors(self) -> None:
        requester = RecordingRequester(
            [
                requests.exceptions.SSLError("certificate verify failed"),
                requests.exceptions.ConnectionError("connection refused"),
            ]
        )

        result = probe_domain("example.com", requester=requester)

        self.assertEqual(result["state"], "offline")
        self.assertFalse(result["ok"])
        self.assertIsNone(result["http_status"])
        self.assertEqual(result["scheme"], "")
        self.assertEqual(result["url"], "")
        self.assertIn("HTTPS TLS/证书错误", result["error"])
        self.assertIn("HTTP 连接失败", result["error"])
        self.assertEqual(len(requester.calls), 2)

    def test_offline_recognizes_timeout_and_dns_errors(self) -> None:
        timeout_requester = RecordingRequester(
            [
                requests.exceptions.Timeout("read timed out"),
                requests.exceptions.Timeout("read timed out"),
            ]
        )
        timeout_result = probe_domain("example.com", requester=timeout_requester)
        self.assertEqual(timeout_result["state"], "offline")
        self.assertIn("请求超时", timeout_result["error"])

        dns_error = requests.exceptions.ConnectionError(
            "HTTPSConnectionPool: NameResolutionError: getaddrinfo failed"
        )
        dns_requester = RecordingRequester([dns_error, dns_error])
        dns_result = probe_domain("missing.example.com", requester=dns_requester)
        self.assertEqual(dns_result["state"], "offline")
        self.assertIn("DNS 解析失败", dns_result["error"])


class CollectDomainStatusesTests(unittest.TestCase):
    def test_collects_unique_domains_and_skips_disabled_only_domains(self) -> None:
        mappings = [
            {"id": 1, "enabled": True, "domains": ["B.Example.com", "a.example.com"]},
            {"id": 2, "enabled": False, "domains": ["off.example.com", "a.example.com"]},
            {"id": 3, "enabled": True, "domains": ["c.example.com"]},
        ]
        seen: list[str] = []
        states = {
            "a.example.com": "online",
            "b.example.com": "offline",
            "c.example.com": "unhealthy",
        }

        def fake_probe(domain: str, *, timeout: float) -> dict[str, object]:
            seen.append(domain)
            state = states[domain]
            return {
                "domain": domain,
                "state": state,
                "ok": state == "online",
                "http_status": {"online": 200, "offline": None, "unhealthy": 502}[state],
                "url": f"https://{domain}/" if state != "offline" else "",
                "final_url": f"https://{domain}/" if state != "offline" else "",
                "scheme": "https" if state != "offline" else "",
                "latency_ms": 12,
                "error": "连接失败" if state == "offline" else "",
            }

        data = collect_domain_statuses(mappings, probe=fake_probe, timeout=2.5)

        self.assertEqual(
            data["summary"],
            {"total": 4, "online": 1, "unhealthy": 1, "offline": 1, "disabled": 1},
        )
        self.assertIn("checked_at", data)
        self.assertCountEqual(seen, ["a.example.com", "b.example.com", "c.example.com"])
        by_domain = {item["domain"]: item for item in data["domains"]}
        self.assertEqual(
            [item["domain"] for item in data["domains"]],
            ["a.example.com", "b.example.com", "c.example.com", "off.example.com"],
        )
        self.assertTrue(by_domain["a.example.com"]["enabled"])
        self.assertEqual(by_domain["a.example.com"]["mapping_ids"], [1, 2])
        self.assertEqual(by_domain["b.example.com"]["mapping_ids"], [1])
        self.assertEqual(by_domain["c.example.com"]["mapping_ids"], [3])
        self.assertEqual(by_domain["off.example.com"]["state"], "disabled")
        self.assertFalse(by_domain["off.example.com"]["enabled"])
        self.assertEqual(by_domain["off.example.com"]["mapping_ids"], [2])
        self.assertIsNone(by_domain["off.example.com"]["http_status"])

    def test_probe_exception_is_reported_as_offline(self) -> None:
        def broken_probe(domain: str, *, timeout: float) -> dict[str, object]:
            raise RuntimeError("boom")

        data = collect_domain_statuses(
            [{"id": 7, "enabled": True, "domains": ["broken.example.com"]}],
            probe=broken_probe,
        )

        self.assertEqual(
            data["summary"],
            {"total": 1, "online": 0, "unhealthy": 0, "offline": 1, "disabled": 0},
        )
        item = data["domains"][0]
        self.assertEqual(item["state"], "offline")
        self.assertFalse(item["ok"])
        self.assertIn("检测异常", item["error"])

    def test_no_mappings_returns_empty_summary(self) -> None:
        data = collect_domain_statuses([], probe=lambda domain, *, timeout: None)

        self.assertEqual(
            data["summary"],
            {"total": 0, "online": 0, "unhealthy": 0, "offline": 0, "disabled": 0},
        )
        self.assertEqual(data["domains"], [])


if __name__ == "__main__":
    unittest.main()
