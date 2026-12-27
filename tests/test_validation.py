from __future__ import annotations

import unittest

from natfrp_lucky.validation import (
    ValidationError,
    build_proxy_target,
    normalize_base_url,
    normalize_domains,
    normalize_ip,
    normalize_listen_port,
    normalize_lucky_target,
    normalize_mapping_payload,
    normalize_natfrp_node,
    normalize_natfrp_remote,
    normalize_natfrp_tunnel_type,
    normalize_natfrp_type,
    parse_bool,
    parse_port,
    validate_natfrp_name,
)


class ValidationTests(unittest.TestCase):
    def test_domains_normalized_deduplicated_and_supports_unicode(self) -> None:
        domains = normalize_domains(
            "Example.COM, https://WWW.Example.com/path 例子.测试; example.com"
        )
        self.assertEqual(domains, ["example.com", "www.example.com", "xn--fsqu00a.xn--0zwm56d"])

    def test_wildcard_domain_is_kept(self) -> None:
        self.assertEqual(normalize_domains(["*.Example.com"]), ["*.example.com"])

    def test_invalid_domains_rejected(self) -> None:
        for value in ["", "localhost", "bad domain.com", "http://", "a..b.com"]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                normalize_domains(value)

    def test_ip_validation_and_ipv6_compaction(self) -> None:
        self.assertEqual(normalize_ip(" 2001:0db8::1 "), "2001:db8::1")
        self.assertEqual(normalize_ip("192.168.1.10"), "192.168.1.10")
        with self.assertRaises(ValidationError):
            normalize_ip("not-an-ip")
        with self.assertRaises(ValidationError):
            normalize_ip("999.1.1.1")

    def test_ports_and_bools(self) -> None:
        self.assertEqual(parse_port("8080"), 8080)
        for bad in [0, 65536, "abc", True, None]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                parse_port(bad)
        self.assertTrue(parse_bool("yes", "flag"))
        self.assertFalse(parse_bool("0", "flag"))
        self.assertTrue(parse_bool(None, "flag", default=True))
        with self.assertRaises(ValidationError):
            parse_bool("maybe", "flag")

    def test_natfrp_field_validation(self) -> None:
        self.assertEqual(normalize_natfrp_type(" TCP "), "tcp")
        with self.assertRaises(ValidationError):
            normalize_natfrp_type("ftp")
        self.assertEqual(normalize_natfrp_node(" 12 "), "12")
        self.assertEqual(normalize_natfrp_node(""), "")
        with self.assertRaises(ValidationError):
            normalize_natfrp_node("abc")
        self.assertEqual(normalize_natfrp_remote("443"), "443")
        self.assertEqual(
            normalize_natfrp_remote("Example.COM, a.example.com, example.com"),
            "example.com,a.example.com",
        )
        for bad in ["bad remote", "example.com:443", "*.example.com", "a.com,,b.com", "a.com,b.com,c.com,d.com"]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                normalize_natfrp_remote(bad)
        self.assertEqual(validate_natfrp_name("lf_12"), "lf_12")
        with self.assertRaises(ValidationError):
            validate_natfrp_name("no")

    def test_proxy_target_brackets_ipv6(self) -> None:
        self.assertEqual(build_proxy_target("10.0.0.5", 8080), "http://10.0.0.5:8080")
        self.assertEqual(build_proxy_target("fd00::5", 8080), "http://[fd00::5]:8080")

    def test_base_url_and_listen_port(self) -> None:
        self.assertEqual(normalize_base_url("lucky.local:16601/", "Lucky 地址", ""), "https://lucky.local:16601")
        self.assertEqual(
            normalize_base_url("http://lucky.local:16601///", "Lucky 地址", ""),
            "http://lucky.local:16601",
        )
        with self.assertRaises(ValidationError):
            normalize_base_url("ftp://lucky.local", "Lucky 地址", "")
        self.assertEqual(normalize_listen_port("443"), "443")
        self.assertEqual(normalize_listen_port(""), "")
        with self.assertRaises(ValidationError):
            normalize_listen_port("70000")

    def test_mapping_payload_defaults_and_preserves_base_fields(self) -> None:
        values = normalize_mapping_payload(
            {"name": " 博客 ", "domains": ["A.example.com"], "local_ip": "10.0.0.2", "local_port": "3000"}
        )
        self.assertEqual(
            values,
            {
                "name": "博客",
                "domains": "a.example.com",
                "local_ip": "10.0.0.2",
                "local_port": 3000,
                "lucky_target": "",
                "enabled": 1,
                "lucky_enabled": 1,
                "natfrp_enabled": 1,
                "natfrp_name": "",
                "natfrp_node": "",
                "natfrp_type": "tcp",
                "natfrp_remote": "",
            },
        )

        existing = {
            "name": "旧名称",
            "domains": ["old.example.com"],
            "local_ip": "10.0.0.2",
            "local_port": 3000,
            "enabled": True,
            "lucky_enabled": True,
            "natfrp_enabled": True,
            "natfrp_name": "lf_7",
            "natfrp_node": "2",
            "natfrp_type": "tcp",
            "natfrp_remote": "",
        }
        updated = normalize_mapping_payload({"name": "新名称"}, existing=existing)
        self.assertEqual(updated["name"], "新名称")
        self.assertEqual(updated["domains"], "old.example.com")
        self.assertEqual(updated["natfrp_name"], "lf_7")
        self.assertEqual(updated["natfrp_enabled"], 1)

    def test_lucky_target_is_validated_and_preserved_until_address_changes(self) -> None:
        self.assertEqual(normalize_lucky_target("  http://{CRON_fnos_ip_1}:16601  "), "http://{CRON_fnos_ip_1}:16601")
        with self.assertRaises(ValidationError):
            normalize_lucky_target("http://bad target:8080")
        with self.assertRaises(ValidationError):
            normalize_lucky_target("x" * 501)

        existing = {
            "name": "旧名称",
            "domains": "old.example.com",
            "local_ip": "127.0.0.1",
            "local_port": 16601,
            "lucky_target": "http://{CRON_fnos_ip_1}:16601",
            "enabled": True,
            "lucky_enabled": True,
            "natfrp_enabled": False,
        }
        kept = normalize_mapping_payload({"name": "新名称", "local_ip": "127.0.0.1", "local_port": 16601}, existing=existing)
        self.assertEqual(kept["lucky_target"], "http://{CRON_fnos_ip_1}:16601")
        changed = normalize_mapping_payload({"local_ip": "127.0.0.1", "local_port": 18080}, existing=existing)
        self.assertEqual(changed["lucky_target"], "")
        overridden = normalize_mapping_payload({"lucky_target": "http://192.168.4.48:8080"}, existing=existing)
        self.assertEqual(overridden["lucky_target"], "http://192.168.4.48:8080")
        cleared = normalize_mapping_payload({"lucky_target": ""}, existing=existing)
        self.assertEqual(cleared["lucky_target"], "")

    def test_mapping_name_is_optional_and_natfrp_defaults_on(self) -> None:
        values = normalize_mapping_payload(
            {"domains": "lucky.techpoetry.cn", "local_ip": "192.168.4.48", "local_port": 10000}
        )
        self.assertEqual(values["name"], "lucky.techpoetry.cn")
        self.assertEqual(values["natfrp_enabled"], 1)
        self.assertEqual(values["lucky_enabled"], 1)

    def test_natfrp_tunnel_type_accepts_http_and_https(self) -> None:
        self.assertEqual(normalize_natfrp_tunnel_type("HTTPS"), "https")
        self.assertEqual(normalize_natfrp_tunnel_type(" http "), "http")
        self.assertEqual(normalize_natfrp_tunnel_type(""), "https")
        with self.assertRaisesRegex(ValidationError, "HTTP 或 HTTPS"):
            normalize_natfrp_tunnel_type("tcp")

    def test_natfrp_enabled_uses_global_grouping_without_legacy_fields(self) -> None:
        values = normalize_mapping_payload(
            {
                "name": "test",
                "domains": "a.example.com",
                "local_ip": "10.0.0.2",
                "local_port": 80,
                "natfrp_enabled": True,
            }
        )
        self.assertEqual(values["natfrp_enabled"], 1)
        self.assertEqual(values["natfrp_name"], "")
        self.assertEqual(values["natfrp_node"], "")
        self.assertEqual(values["natfrp_remote"], "")

    def test_natfrp_wildcard_is_rejected_only_when_enabled(self) -> None:
        base = {
            "name": "web",
            "domains": "*.example.com",
            "local_ip": "10.0.0.2",
            "local_port": 80,
        }
        with self.assertRaisesRegex(ValidationError, "泛域名"):
            normalize_mapping_payload({**base, "natfrp_enabled": True})
        lucky_only = normalize_mapping_payload({**base, "natfrp_enabled": False})
        self.assertEqual(lucky_only["domains"], "*.example.com")


if __name__ == "__main__":
    unittest.main()
