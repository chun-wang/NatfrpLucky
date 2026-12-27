from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import requests

from natfrp_lucky.lucky_client import LuckyClient, LuckyError
from natfrp_lucky.natfrp_client import NatfrpClient, NatfrpError
from tests.rsa_helpers import TEST_KEY, decrypt_cipher_text


class FakeResponse:
    def __init__(
        self,
        payload: object = None,
        status: int = 200,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status
        self.text = text
        self.headers = {"Content-Type": "application/json"}
        if headers:
            self.headers.update(headers)

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def challenge_payload(
    challenge_id: str = "challenge-1", nonce: str = "nonce-1"
) -> dict[str, object]:
    return {
        "ret": 0,
        "challengeId": challenge_id,
        "nonce": nonce,
        "publicKey": TEST_KEY["public_pem"],
        "binding": "127.0.0.1",
        "expiresIn": 300,
    }


class LuckyClientTests(unittest.TestCase):
    def test_connection_logs_in_with_rsa_challenge_then_sends_admin_token(self) -> None:
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append({"method": method, "url": url, **kwargs})
            if url.endswith("/api/login/challenge"):
                return FakeResponse(challenge_payload())
            if url.endswith("/api/login"):
                return FakeResponse({"ret": 0, "msg": "管理员后台登录成功。", "token": "session-token"})
            return FakeResponse(
                {
                    "ret": 0,
                    "ruleList": [
                        {"RuleKey": "r1", "RuleName": "Web", "ListenPort": "443", "ProxyList": []}
                    ],
                    "statistics": {},
                }
            )

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient(
                "http://lucky.local:16601/", "admin", "secret", "123456"
            ).test_connection()

        self.assertEqual(len(calls), 3)
        challenge_call, login_call, rules_call = calls
        self.assertEqual(challenge_call["method"], "GET")
        self.assertEqual(
            challenge_call["url"], "http://lucky.local:16601/api/login/challenge"
        )
        session_id = challenge_call["headers"]["Lucky-Login-Session"]
        self.assertEqual(len(session_id), 64)
        self.assertEqual(login_call["headers"]["Lucky-Login-Session"], session_id)
        self.assertEqual(login_call["method"], "POST")
        self.assertEqual(login_call["url"], "http://lucky.local:16601/api/login")
        self.assertEqual(set(login_call["json"]), {"challengeId", "cipherText"})
        self.assertEqual(login_call["json"]["challengeId"], "challenge-1")
        decrypted = json.loads(decrypt_cipher_text(login_call["json"]["cipherText"]))
        self.assertEqual(
            decrypted,
            {
                "account": "admin",
                "password": "secret",
                "twoFA": "123456",
                "challengeId": "challenge-1",
                "nonce": "nonce-1",
            },
        )
        self.assertNotIn("Account", login_call["json"])
        self.assertNotIn("openToken", login_call["headers"])

        self.assertEqual(rules_call["method"], "GET")
        self.assertEqual(rules_call["url"], "http://lucky.local:16601/api/webservice/rules")
        self.assertEqual(rules_call["headers"]["Lucky-Admin-Token"], "session-token")
        self.assertNotIn("openToken", rules_call["headers"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["rule_count"], 1)

    def test_login_falls_back_to_plaintext_when_challenge_endpoint_missing(self) -> None:
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/api/login/challenge"):
                return FakeResponse({"msg": "not found"}, status=404)
            if url.endswith("/api/login"):
                return FakeResponse({"ret": 0, "token": "legacy-token"})
            return FakeResponse({"ret": 0, "data": []})

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", "admin", "secret").test_connection()

        self.assertTrue(result["ok"])
        self.assertEqual([method for method, _, _ in calls], ["GET", "POST", "GET"])
        login = calls[1]
        self.assertEqual(
            login[2]["json"],
            {"Account": "admin", "Password": "secret", "TwoFACode": ""},
        )
        self.assertEqual(calls[2][2]["headers"]["Lucky-Admin-Token"], "legacy-token")

    def test_lucky3_rule_list_and_rule_detail_shapes(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "ListenPort": 443,
            "ProxyList": [],
        }

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/api/webservice/rules"):
                return FakeResponse({"ret": 0, "ruleList": [copy.deepcopy(detail)], "statistics": {}})
            if method == "GET" and "/api/webservice/rule/" in url:
                return FakeResponse({"ret": 0, "rule": copy.deepcopy(detail), "version": "3.8.1"})
            raise AssertionError((method, url))

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            client = LuckyClient("http://lucky", token="token")
            listeners = client.list_listeners()
            rule = client.get_rule("r1")

        self.assertEqual(listeners[0]["rule_key"], "r1")
        self.assertEqual(listeners[0]["listen_port"], 443)
        self.assertEqual(listeners[0]["route_count"], 0)
        self.assertEqual(rule["RuleKey"], "r1")
        self.assertEqual(rule["RuleName"], "Web")

    def test_list_listeners_normalizes_fields(self) -> None:
        rules = [
            {
                "Key": "r1",
                "RuleName": "主入口",
                "Enable": "true",
                "EnableTLS": True,
                "ListenPort": "443",
                "ProxyList": [{"Key": "p1"}],
            },
            {"RuleKey": "r2", "RuleName": "停用", "Enable": False, "ListenPort": 80},
        ]
        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            return_value=FakeResponse({"ret": 0, "data": rules}),
        ):
            listeners = LuckyClient("http://lucky", token="token").list_listeners()
        self.assertEqual(
            listeners[0],
            {
                "rule_key": "r1",
                "name": "主入口",
                "listen_port": 443,
                "tls": True,
                "enabled": True,
                "route_count": 1,
            },
        )
        self.assertFalse(listeners[1]["enabled"])
        self.assertEqual(listeners[1]["route_count"], 0)

    def test_apply_route_creates_subroute_and_preserves_rule_fields(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "CustomField": "keep-me",
            "ProxyList": [],
        }
        requests_seen = []

        def fake_request(method, url, **kwargs):
            requests_seen.append((method, url, kwargs))
            if method == "GET" and url.endswith("/api/webservice/rules"):
                return FakeResponse({"ret": 0, "data": [copy.deepcopy(detail)]})
            if method == "GET" and "/api/webservice/rule/" in url:
                return FakeResponse({"ret": 0, "data": copy.deepcopy(detail)})
            if method == "PUT" and "/api/webservice/rule/" in url:
                detail.update(kwargs["json"])
                return FakeResponse({"ret": 0, "msg": "success"})
            raise AssertionError((method, url))

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", token="token").apply_route(
                name="博客",
                domains=["blog.example.com", "www.example.com"],
                proxy_target="http://192.168.1.10:8080",
            )

        self.assertEqual(result["action"], "created")
        self.assertEqual(result["rule_key"], "r1")
        self.assertEqual(detail["CustomField"], "keep-me")
        self.assertEqual(len(detail["ProxyList"]), 1)
        route = detail["ProxyList"][0]
        self.assertEqual(route["Locations"], ["blog.example.com", "www.example.com"])
        self.assertEqual(route["ProxyPass"], "http://192.168.1.10:8080")
        self.assertEqual(route["ProxyType"], "reverseproxy")
        self.assertEqual(route["Remark"], "博客")
        self.assertTrue(route["Key"])
        self.assertEqual(result["route_key"], route["Key"])

        put = next(item for item in requests_seen if item[0] == "PUT")
        self.assertIn("/api/webservice/rule/r1", put[1])
        self.assertEqual(put[2]["json"]["ProxyList"][0]["Key"], route["Key"])

    def test_apply_route_updates_existing_route_by_key(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "ProxyList": [
                {"Key": "keep", "Enable": True, "Locations": ["other.example.com"], "ProxyPass": "http://old"},
                {"Key": "target", "Enable": True, "Locations": ["old.example.com"], "ProxyPass": "http://old"},
            ],
        }
        saved = {}

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/rules"):
                return FakeResponse({"ret": 0, "data": [{"RuleKey": "r1", "Enable": True, "ListenPort": 443, "ProxyList": []}]})
            if method == "GET":
                return FakeResponse({"ret": 0, "data": copy.deepcopy(detail)})
            if method == "PUT":
                saved.update(kwargs["json"])
                return FakeResponse({"ret": 0})
            raise AssertionError

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", token="token").apply_route(
                name="新名字",
                domains=["new.example.com"],
                proxy_target="http://192.168.1.20:9000",
                existing_rule_key="r1",
                existing_route_key="target",
            )

        self.assertEqual(result["action"], "updated")
        self.assertEqual(len(saved["ProxyList"]), 2)
        routes = {item["Key"]: item for item in saved["ProxyList"]}
        self.assertEqual(routes["keep"]["Locations"], ["other.example.com"])
        self.assertEqual(routes["target"]["Locations"], ["new.example.com"])
        self.assertEqual(routes["target"]["ProxyPass"], "http://192.168.1.20:9000")
        self.assertEqual(routes["target"]["Remark"], "新名字")
        self.assertEqual(result["route_key"], "target")

    def test_apply_route_supports_alternate_route_list_field(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "SubRuleList": [{"RuleKey": "sub1", "Locations": ["a.example.com"], "ProxyPass": "http://old"}],
        }
        saved = {}

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/rules"):
                return FakeResponse({"ret": 0, "data": [{"RuleKey": "r1", "Enable": True, "ProxyList": [{"Key": "x"}]}]})
            if method == "GET":
                return FakeResponse({"ret": 0, "data": copy.deepcopy(detail)})
            if method == "PUT":
                saved.update(kwargs["json"])
                return FakeResponse({"ret": 0})
            raise AssertionError

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", token="token").apply_route(
                name="alt",
                domains=["a.example.com"],
                proxy_target="http://10.0.0.2:80",
                existing_rule_key="r1",
                existing_route_key="sub1",
            )

        self.assertIn("SubRuleList", saved)
        self.assertEqual(saved["SubRuleList"][0]["ProxyPass"], "http://10.0.0.2:80")
        self.assertEqual(result["route_key"], "sub1")

    def test_list_reverse_proxy_routes_selects_listener_and_returns_copy(self) -> None:
        rules = {
            "ret": 0,
            "ruleList": [
                {
                    "RuleKey": "r1",
                    "RuleName": "Web",
                    "Enable": True,
                    "EnableTLS": True,
                    "ListenPort": 443,
                    "ProxyList": [
                        {
                            "Key": "route-a",
                            "WebServiceType": "reverseproxy",
                            "Domains": ["a.example.com"],
                            "Locations": ["http://10.0.0.2:8080"],
                        }
                    ],
                },
                {
                    "RuleKey": "r2",
                    "RuleName": "Other",
                    "Enable": True,
                    "EnableTLS": False,
                    "ListenPort": 80,
                    "ProxyList": [],
                },
            ],
            "statistics": {},
        }
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return FakeResponse(copy.deepcopy(rules))

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            selected = LuckyClient("http://lucky", token="token").list_reverse_proxy_routes(
                preferred_rule_key="r1", preferred_port="443"
            )

        self.assertEqual(selected["rule_key"], "r1")
        self.assertEqual(selected["listener_name"], "Web")
        self.assertEqual(selected["listen_port"], 443)
        self.assertTrue(selected["tls"])
        self.assertEqual(selected["routes"][0]["Domains"], ["a.example.com"])
        self.assertEqual([method for method, _, _ in calls], ["GET"])
        self.assertTrue(calls[0][1].endswith("/api/webservice/rules"))
        self.assertEqual(calls[0][2]["headers"]["Lucky-Admin-Token"], "token")

        selected["routes"][0]["Domains"].append("changed.example.com")
        self.assertEqual(rules["ruleList"][0]["ProxyList"][0]["Domains"], ["a.example.com"])

    def test_apply_route_creates_lucky3_route_from_default_proxy_template(self) -> None:
        default_proxy = {
            "Key": "default",
            "Enable": False,
            "WebServiceType": "redirect",
            "Domains": ["*"],
            "Locations": [],
            "Remark": "默认跳转",
            "LocationInsecureSkipVerify": False,
            "EnableAccessLog": False,
            "EnableBasicAuth": True,
            "BasicAuthUser": "old-user",
            "BasicAuthPasswd": "old-pass",
            "BasicAuthMaxLoginErrorCount": 9,
            "ProxyUser": "old-proxy-user",
            "ProxyPassword": "old-proxy-password",
            "OtherParams": {
                "WebAuth": True,
                "OauthClientSecret": "old-secret",
                "HttpClientProxyUser": "old-egress-user",
                "HttpClientProxyPassword": "old-egress-password",
                "KeepMe": "yes",
            },
        }
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "CustomField": "keep-me",
            "DefaultProxy": copy.deepcopy(default_proxy),
            "ProxyList": [
                {
                    "Key": "keep",
                    "Enable": True,
                    "WebServiceType": "reverseproxy",
                    "Domains": ["keep.example.com"],
                    "Locations": ["http://keep"],
                    "Remark": "keep",
                }
            ],
        }
        saved = {}

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/api/webservice/rules"):
                return FakeResponse(
                    {
                        "ret": 0,
                        "ruleList": [
                            {
                                "RuleKey": "r1",
                                "RuleName": "Web",
                                "Enable": True,
                                "EnableTLS": True,
                                "ListenPort": 443,
                                "ProxyList": [],
                            }
                        ],
                        "statistics": {},
                    }
                )
            if method == "GET" and "/api/webservice/rule/" in url:
                return FakeResponse({"ret": 0, "rule": copy.deepcopy(detail), "version": "3.8.1"})
            if method == "PUT" and "/api/webservice/rule/r1" in url:
                saved.update(kwargs["json"])
                return FakeResponse({"ret": 0})
            raise AssertionError((method, url))

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", token="token").apply_route(
                name="博客",
                domains=["blog.example.com", "www.example.com"],
                proxy_target="http://192.168.1.10:8080",
            )

        self.assertEqual(result["action"], "created")
        self.assertEqual(saved["CustomField"], "keep-me")
        self.assertEqual(len(saved["ProxyList"]), 2)
        self.assertEqual(saved["ProxyList"][0], detail["ProxyList"][0])
        self.assertEqual(saved["DefaultProxy"], default_proxy)

        created = next(route for route in saved["ProxyList"] if route["Key"] != "keep")
        self.assertEqual(created["Key"], result["route_key"])
        self.assertEqual(len(created["Key"]), 16)
        self.assertTrue(created["Enable"])
        self.assertEqual(created["WebServiceType"], "reverseproxy")
        self.assertEqual(created["Domains"], ["blog.example.com", "www.example.com"])
        self.assertEqual(created["Locations"], ["http://192.168.1.10:8080"])
        self.assertEqual(created["Remark"], "博客")
        self.assertNotIn("ProxyPass", created)
        self.assertTrue(created["LocationInsecureSkipVerify"])
        self.assertTrue(created["EnableAccessLog"])
        self.assertFalse(created["EnableBasicAuth"])
        self.assertEqual(created["BasicAuthUser"], "")
        self.assertEqual(created["BasicAuthPasswd"], "")
        self.assertEqual(created["BasicAuthMaxLoginErrorCount"], 0)
        self.assertFalse(created["OtherParams"]["WebAuth"])
        self.assertEqual(created["ProxyUser"], "")
        self.assertEqual(created["ProxyPassword"], "")
        self.assertEqual(created["OtherParams"]["OauthClientSecret"], "")
        self.assertEqual(created["OtherParams"]["HttpClientProxyUser"], "")
        self.assertEqual(created["OtherParams"]["HttpClientProxyPassword"], "")
        self.assertEqual(created["OtherParams"]["KeepMe"], "yes")
        source_route = detail["ProxyList"][0]
        self.assertEqual(source_route["Domains"], ["keep.example.com"])

    def test_apply_route_updates_lucky3_route_matched_by_domains(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "ProxyList": [
                {
                    "Key": "keep",
                    "Enable": True,
                    "WebServiceType": "reverseproxy",
                    "Domains": ["other.example.com"],
                    "Locations": ["old.example.com"],  # also the requested domain, but Domains wins
                    "Remark": "keep",
                },
                {
                    "Key": "target",
                    "Enable": True,
                    "WebServiceType": "reverseproxy",
                    "Domains": ["old.example.com"],
                    "Locations": ["http://old"],
                    "Remark": "旧名字",
                },
            ],
        }
        saved = {}

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/api/webservice/rules"):
                return FakeResponse(
                    {
                        "ret": 0,
                        "ruleList": [
                            {"RuleKey": "r1", "RuleName": "Web", "Enable": True, "ListenPort": 443}
                        ],
                    }
                )
            if method == "GET" and "/api/webservice/rule/" in url:
                return FakeResponse({"ret": 0, "rule": copy.deepcopy(detail), "version": "3.8.1"})
            if method == "PUT":
                saved.update(kwargs["json"])
                return FakeResponse({"ret": 0})
            raise AssertionError((method, url))

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            result = LuckyClient("http://lucky", token="token").apply_route(
                name="新名字",
                domains=["old.example.com"],
                proxy_target="http://192.168.1.20:9000",
                preferred_rule_key="r1",
            )

        self.assertEqual(result["action"], "updated")
        self.assertEqual(result["route_key"], "target")
        routes = {route["Key"]: route for route in saved["ProxyList"]}
        self.assertEqual(len(routes), 2)
        self.assertEqual(routes["keep"]["Domains"], ["other.example.com"])
        self.assertEqual(routes["keep"]["Locations"], ["old.example.com"])
        self.assertEqual(routes["keep"]["Remark"], "keep")
        self.assertEqual(routes["target"]["Domains"], ["old.example.com"])
        self.assertEqual(routes["target"]["Locations"], ["http://192.168.1.20:9000"])
        self.assertEqual(routes["target"]["Remark"], "新名字")
        self.assertNotIn("ProxyPass", routes["target"])

    def test_remove_route_by_key_and_noop(self) -> None:
        detail = {
            "RuleKey": "r1",
            "RuleName": "Web",
            "Enable": True,
            "ProxyList": [
                {"Key": "remove-me", "Locations": ["a.example.com"]},
                {"Key": "keep", "Locations": ["b.example.com"]},
            ],
        }
        saved = []

        def fake_request(method, url, **kwargs):
            if method == "GET" and url.endswith("/rules"):
                return FakeResponse({"ret": 0, "data": [copy.deepcopy(detail)]})
            if method == "GET":
                return FakeResponse({"ret": 0, "data": copy.deepcopy(detail)})
            if method == "PUT":
                saved.append(kwargs["json"])
                return FakeResponse({"ret": 0})
            raise AssertionError

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            client = LuckyClient("http://lucky", token="token")
            removed = client.remove_route(
                domains=["a.example.com"],
                existing_rule_key="r1",
                existing_route_key="remove-me",
            )
            noop = client.remove_route(
                domains=["a.example.com"],
                existing_rule_key="r1",
                existing_route_key="does-not-exist",
            )

        self.assertEqual(removed["action"], "deleted")
        self.assertEqual([route["Key"] for route in saved[0]["ProxyList"]], ["keep"])
        self.assertEqual(noop["action"], "noop")
        self.assertEqual(len(saved), 1)

    def test_preferred_listener_missing_raises(self) -> None:
        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            return_value=FakeResponse({"ret": 0, "data": [{"RuleKey": "r1", "Enable": True, "ListenPort": 443}]}),
        ):
            with self.assertRaisesRegex(LuckyError, "未找到已启用的 Lucky 监听器"):
                LuckyClient("http://lucky", token="token").apply_route(
                    name="x",
                    domains=["a.example.com"],
                    proxy_target="http://10.0.0.2:80",
                    preferred_rule_key="missing",
                )

    def test_error_paths(self) -> None:
        with self.assertRaisesRegex(LuckyError, "尚未配置"):
            LuckyClient("http://lucky", token="").get_rules()

        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            return_value=FakeResponse({"ret": 1, "msg": "invalid token"}),
        ):
            with self.assertRaisesRegex(LuckyError, "invalid token"):
                LuckyClient("http://lucky", token="bad").get_rules()

        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            return_value=FakeResponse(None, status=502, text="bad gateway"),
        ):
            with self.assertRaisesRegex(LuckyError, "非 JSON"):
                LuckyClient("http://lucky", token="token").get_rules()

        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            side_effect=requests.ConnectionError("connection refused"),
        ):
            with self.assertRaisesRegex(LuckyError, "无法连接 Lucky"):
                LuckyClient("http://lucky", token="token").get_rules()

    def test_rule_key_is_url_encoded(self) -> None:
        urls = []

        def fake_request(method, url, **kwargs):
            urls.append(url)
            if method == "GET" and url.endswith("/rules"):
                return FakeResponse({"ret": 0, "data": [{"RuleKey": "a/b c", "Enable": True, "ProxyList": []}]})
            if method == "GET":
                return FakeResponse({"ret": 0, "data": {"RuleKey": "a/b c", "Enable": True, "ProxyList": []}})
            return FakeResponse({"ret": 0})

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            LuckyClient("http://lucky", token="token").apply_route(
                name="x", domains=["a.example.com"], proxy_target="http://10.0.0.2:80"
            )
        self.assertEqual(urls[1], "http://lucky/api/webservice/rule/a%2Fb%20c")
        self.assertEqual(unquote(urls[1].rsplit("/", 1)[-1]), "a/b c")

    def test_login_accepts_common_token_shapes(self) -> None:
        cases = [
            ({"ret": "0", "token": "top-token"}, {}, "top-token"),
            ({"ret": 0, "data": {"token": "nested-token"}}, {}, "nested-token"),
            ({"ret": 0, "data": "data-token"}, {}, "data-token"),
            ({"ret": 0}, {"Lucky-Admin-Token": "header-token"}, "header-token"),
        ]
        for payload, headers, expected in cases:
            with self.subTest(expected=expected):
                def fake_request(method, url, **kwargs):
                    if url.endswith("/api/login/challenge"):
                        return FakeResponse({"msg": "not found"}, status=404)
                    return FakeResponse(payload, headers=headers)

                with patch(
                    "natfrp_lucky.lucky_client.requests.request", side_effect=fake_request
                ):
                    client = LuckyClient("http://lucky", "admin", "secret")
                    self.assertEqual(client.login(), expected)
                    self.assertEqual(client.token, expected)

    def test_login_failure_and_missing_token(self) -> None:
        with self.assertRaisesRegex(LuckyError, "尚未配置"):
            LuckyClient("http://lucky").login()

        def fake_request(method, url, **kwargs):
            if url.endswith("/api/login/challenge"):
                return FakeResponse(challenge_payload())
            return FakeResponse({"ret": 1, "msg": "账号或密码错误"})

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            with self.assertRaisesRegex(LuckyError, "登录失败：账号或密码错误"):
                LuckyClient("http://lucky", "admin", "wrong").login()

        def fake_request_no_token(method, url, **kwargs):
            if url.endswith("/api/login/challenge"):
                return FakeResponse(challenge_payload())
            return FakeResponse({"ret": 0})

        with patch(
            "natfrp_lucky.lucky_client.requests.request",
            side_effect=fake_request_no_token,
        ):
            with self.assertRaisesRegex(LuckyError, "没有找到 Token"):
                LuckyClient("http://lucky", "admin", "secret").login()

    def test_expired_session_relogs_in_once_and_retries(self) -> None:
        cases = [
            (401, {"ret": -1, "msg": "unauthorized"}),
            (200, {"ret": "-1", "msg": "登录状态已失效"}),
        ]
        for status, payload in cases:
            with self.subTest(status=status, payload=payload):
                calls = []
                rule_calls = {"count": 0}
                tokens_seen = []

                def fake_request(method, url, **kwargs):
                    calls.append((method, url))
                    if url.endswith("/api/login/challenge"):
                        return FakeResponse(challenge_payload("c2", "n2"))
                    if url.endswith("/api/login"):
                        return FakeResponse({"ret": 0, "token": "new-token"})
                    rule_calls["count"] += 1
                    tokens_seen.append(kwargs["headers"]["Lucky-Admin-Token"])
                    if rule_calls["count"] == 1:
                        return FakeResponse(payload, status=status)
                    return FakeResponse({"ret": 0, "data": []})

                with patch(
                    "natfrp_lucky.lucky_client.requests.request", side_effect=fake_request
                ):
                    client = LuckyClient(
                        "http://lucky",
                        "admin",
                        "secret",
                        token="old-token",
                        on_token=lambda value: tokens_seen.append(f"cb:{value}"),
                    )
                    self.assertEqual(client.get_rules(), [])

                self.assertEqual(
                    [(method, url.split("/api/", 1)[1]) for method, url in calls],
                    [
                        ("GET", "webservice/rules"),
                        ("GET", "login/challenge"),
                        ("POST", "login"),
                        ("GET", "webservice/rules"),
                    ],
                )
                self.assertEqual(tokens_seen[0], "old-token")
                self.assertIn("cb:new-token", tokens_seen)

    def test_persistent_auth_failure_retries_only_once(self) -> None:
        calls = []
        rule_calls = {"count": 0}

        def fake_request(method, url, **kwargs):
            calls.append((method, url))
            if url.endswith("/api/login/challenge"):
                return FakeResponse(challenge_payload("c2", "n2"))
            if url.endswith("/api/login"):
                return FakeResponse({"ret": 0, "token": "new-token"})
            rule_calls["count"] += 1
            if rule_calls["count"] == 1:
                return FakeResponse({"ret": -1, "msg": "unauthorized"})
            return FakeResponse({"ret": -1, "msg": "still unauthorized"})

        with patch("natfrp_lucky.lucky_client.requests.request", side_effect=fake_request):
            with self.assertRaisesRegex(LuckyError, "still unauthorized"):
                LuckyClient("http://lucky", "admin", "secret", token="old-token").get_rules()

        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2][1], "http://lucky/api/login")


class NatfrpClientTests(unittest.TestCase):
    def test_user_info_and_nodes(self) -> None:
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/user/info"):
                return FakeResponse({"data": {"user": "tester"}})
            if url.endswith("/nodes"):
                return FakeResponse(
                    {
                        "data": {
                            "10": {"name": "主节点", "host": "node.example", "flags": 4},
                            "2": {"name": "离线节点", "flags": 512},
                        }
                    }
                )
            raise AssertionError(url)

        with patch("natfrp_lucky.natfrp_client.requests.request", side_effect=fake_request):
            client = NatfrpClient("secret")
            connection = client.test_connection()
            nodes = client.list_nodes()

        self.assertEqual(connection["user"], "tester")
        self.assertEqual([node["id"] for node in nodes], ["2", "10"])
        self.assertEqual(calls[0][2]["headers"]["Authorization"], "Bearer secret")
        offline = nodes[0]
        self.assertTrue(offline["offline"])
        self.assertFalse(offline["allow_new"])
        self.assertTrue(nodes[1]["allow_new"])

    def test_tunnel_lifecycle_payloads(self) -> None:
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/tunnels") and method == "GET":
                return FakeResponse({"data": {"tunnels": [{"id": 1, "name": "mine"}]}})
            if url.endswith("/tunnels") and method == "POST":
                return FakeResponse({"code": 200, "data": {"id": 5, "name": kwargs["data"]["name"], "remote": "x:123"}})
            if url.endswith("/tunnel/edit"):
                return FakeResponse({"code": 200, "data": {"id": 5}})
            if url.endswith("/tunnel/migrate"):
                return FakeResponse(None, status=204)
            if url.endswith("/tunnel/delete"):
                return FakeResponse({"code": 200})
            raise AssertionError((method, url))

        with patch("natfrp_lucky.natfrp_client.requests.request", side_effect=fake_request):
            client = NatfrpClient("secret", "https://api.example/v4/")
            tunnels = client.list_tunnels()
            created = client.create_tunnel({"name": "lf_1", "type": "tcp", "node": "1", "local_ip": "10.0.0.2", "local_port": 80})
            client.edit_tunnel("5", {"note": "hello", "local_port": 443})
            migrate_result = client.migrate_tunnel("5", "2")
            client.delete_tunnel("5")
            with self.assertRaisesRegex(NatfrpError, "仅支持修改"):
                client.edit_tunnel("5", {"name": "renamed", "remote": "x.example.com"})

        self.assertEqual(tunnels, [{"id": 1, "name": "mine"}])
        self.assertEqual(created["id"], 5)
        self.assertIsNone(migrate_result)
        self.assertEqual(calls[0][1], "https://api.example/v4/tunnels")
        self.assertEqual(calls[1][2]["data"]["name"], "lf_1")
        edit = calls[2][2]["data"]
        self.assertEqual(edit["id"], "5")
        self.assertEqual(edit["note"], "hello")
        self.assertEqual(edit["local_port"], "443")
        self.assertNotIn("name", edit)
        migrate = calls[3][2]["data"]
        self.assertEqual(migrate, {"id": "5", "node": "2"})
        self.assertIsInstance(calls[4][2]["data"]["ids"], str)
        self.assertEqual(calls[4][2]["data"]["ids"], "5")
        self.assertEqual(len(calls), 5)

    def test_error_and_missing_token(self) -> None:
        with self.assertRaisesRegex(NatfrpError, "尚未配置"):
            NatfrpClient("").list_tunnels()
        with patch(
            "natfrp_lucky.natfrp_client.requests.request",
            return_value=FakeResponse({"code": 403, "msg": "bad token"}),
        ):
            with self.assertRaisesRegex(NatfrpError, "bad token"):
                NatfrpClient("bad").list_tunnels()
        with patch(
            "natfrp_lucky.natfrp_client.requests.request",
            return_value=FakeResponse(None, status=500, text="server error"),
        ):
            with self.assertRaisesRegex(NatfrpError, "非 JSON"):
                NatfrpClient("token").list_tunnels()
        with patch(
            "natfrp_lucky.natfrp_client.requests.request",
            side_effect=requests.Timeout("timed out"),
        ):
            with self.assertRaisesRegex(NatfrpError, "无法连接 natfrp"):
                NatfrpClient("token").list_tunnels()

    def test_create_requires_id(self) -> None:
        with patch(
            "natfrp_lucky.natfrp_client.requests.request",
            return_value=FakeResponse({"code": 200, "data": {"name": "x"}}),
        ):
            with self.assertRaisesRegex(NatfrpError, "未返回隧道 ID"):
                NatfrpClient("token").create_tunnel({"name": "x"})


if __name__ == "__main__":
    unittest.main()
