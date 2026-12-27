from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from natfrp_lucky import create_app
from tests.fakes import FakeLuckyClient, FakeNatfrpClient, FakeNatfrpService


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.db_path = tempfile.mkstemp(prefix="natfrp-lucky-api-", suffix=".db")
        os.close(fd)
        self.lucky = FakeLuckyClient()
        self.natfrp = FakeNatfrpClient()
        self.service = FakeNatfrpService()

        def service_factory(settings):
            self.service.settings = dict(settings)
            self.service.container = (
                settings.get("natfrp_service_container") or "natfrp-service"
            )
            return self.service

        self.app = create_app(
            db_path=self.db_path,
            lucky_factory=lambda settings: self.lucky,
            natfrp_factory=lambda settings: self.natfrp,
            natfrp_service_factory=service_factory,
        )
        self.app.testing = True
        self.client = self.app.test_client()
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def _save_settings(self, **extra):
        payload = {
            "lucky_base_url": "http://lucky.local:16601",
            "lucky_account": "admin",
            "lucky_password": "lucky-secret-password",
            "lucky_twofa_code": "654321",
            "lucky_rule_key": "rule-https",
            "lucky_listen_port": "443",
            "natfrp_base_url": "https://api.natfrp.com/v4",
            "natfrp_token": "natfrp-secret-token",
            "natfrp_tunnel_node": "1",
        }
        payload.update(extra)
        return self.client.put("/api/settings", json=payload)

    def _create_mapping(self, **extra):
        payload = {
            "name": "博客",
            "domains": ["Blog.Example.com"],
            "local_ip": "10.0.0.2",
            "local_port": 8080,
            "enabled": True,
            "lucky_enabled": True,
            "natfrp_enabled": True,
        }
        payload.update(extra)
        return self.client.post("/api/mappings", json=payload)

    def test_index_and_health(self) -> None:
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        page = index.get_data(as_text=True)
        self.assertIn("natfrp", page.lower())
        self.assertIn('id="importMappingsBtn"', page)
        self.assertIn('id="importReport"', page)
        for element_id in (
            "natfrpServiceForm",
            "natfrpServiceEnabled",
            "natfrpServiceContainer",
            "natfrpServiceConfigPath",
            "testNatfrpServiceBtn",
            "saveNatfrpServiceBtn",
            "statusRefreshBtn",
            "statusSummaryText",
            "statusSummaryDot",
            "variablesForm",
            "variableRows",
            "addVariableBtn",
            "saveVariablesBtn",
            "variablesResult",
            "variablesState",
            "mappingVariableHint",
        ):
            self.assertIn(f'id="{element_id}"', page)
        self.assertIn("外网状态", page)
        self.assertIn("全局变量", page)
        for removed_id in (
            "natfrpServiceTransport",
            "natfrpServiceSshFields",
            "natfrpServiceSshHost",
            "natfrpServiceSshKey",
        ):
            self.assertNotIn(f'id="{removed_id}"', page)
        health = self.client.get("/api/health")
        self.assertEqual(health.get_json()["ok"], True)

    def test_domain_status_endpoint_probes_enabled_domains(self) -> None:
        enabled = self._create_mapping(
            auto_sync=False, domains=["Blog.Example.com"], natfrp_enabled=False
        )
        self.assertEqual(enabled.status_code, 201)
        enabled_id = enabled.get_json()["mapping"]["id"]
        disabled = self._create_mapping(
            name="停用站点",
            auto_sync=False,
            domains=["off.example.com"],
            enabled=False,
            natfrp_enabled=False,
        )
        self.assertEqual(disabled.status_code, 201)

        class Response:
            status_code = 204
            url = "https://blog.example.com/"

        calls: list[str] = []

        def fake_get(url: str, **kwargs: object) -> Response:
            calls.append(url)
            if url == "https://blog.example.com/":
                return Response()
            raise AssertionError(f"unexpected probe: {url}")

        with patch("natfrp_lucky.connectivity.requests.get", side_effect=fake_get):
            response = self.client.get("/api/domains/status")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(
            data["summary"],
            {"total": 2, "online": 1, "unhealthy": 0, "offline": 0, "disabled": 1},
        )
        self.assertIn("checked_at", data)
        self.assertEqual(calls, ["https://blog.example.com/"])
        by_domain = {item["domain"]: item for item in data["domains"]}
        self.assertEqual(by_domain["blog.example.com"]["state"], "online")
        self.assertEqual(by_domain["blog.example.com"]["http_status"], 204)
        self.assertEqual(by_domain["blog.example.com"]["mapping_ids"], [enabled_id])
        self.assertTrue(by_domain["blog.example.com"]["enabled"])
        self.assertEqual(by_domain["off.example.com"]["state"], "disabled")
        self.assertFalse(by_domain["off.example.com"]["enabled"])

    def test_settings_mask_credentials_and_preserve_blank_updates(self) -> None:
        response = self._save_settings()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["lucky_account"], "admin")
        self.assertTrue(data["lucky_configured"])
        self.assertTrue(data["lucky_password_set"])
        self.assertTrue(data["lucky_twofa_set"])
        self.assertTrue(data["natfrp_token_set"])
        self.assertNotIn("lucky-secret-password", str(data))
        self.assertNotIn("654321", str(data))
        self.assertNotIn("natfrp-secret-token", str(data))
        self.assertNotIn("lucky_admin_token", data)
        self.assertTrue(data["lucky_password_hint"])
        self.assertEqual(data["lucky_base_url"], "http://lucky.local:16601")

        # Saving the form again with blank credential inputs must keep stored values.
        kept = self.client.put(
            "/api/settings",
            json={
                "lucky_base_url": "http://lucky.local:16601",
                "lucky_account": "admin",
                "lucky_password": "",
                "lucky_twofa_code": "   ",
                "natfrp_base_url": "https://api.natfrp.com/v4",
                "natfrp_token": "   ",
            },
        )
        kept_data = kept.get_json()
        self.assertTrue(kept_data["lucky_password_set"])
        self.assertTrue(kept_data["lucky_twofa_set"])
        self.assertTrue(kept_data["natfrp_token_set"])

        cleared = self.client.put(
            "/api/settings", json={"clear_lucky_credentials": True}
        ).get_json()
        self.assertFalse(cleared["lucky_configured"])
        self.assertFalse(cleared["lucky_password_set"])
        self.assertFalse(cleared["lucky_twofa_set"])
        self.assertEqual(cleared["lucky_account"], "")
        self.assertEqual(cleared["lucky_password_hint"], "")
        self.assertTrue(cleared["natfrp_token_set"])

    def test_credential_changes_invalidate_cached_lucky_session(self) -> None:
        db = self.app.extensions["manager_db"]
        self._save_settings()
        db.update_settings({"lucky_admin_token": "cached-session"})

        # Unchanged credentials keep the cached session token.
        self.client.put(
            "/api/settings",
            json={"lucky_account": "admin", "lucky_password": "", "lucky_twofa_code": ""},
        )
        self.assertEqual(db.get_settings()["lucky_admin_token"], "cached-session")

        # A new password invalidates it.
        self.client.put("/api/settings", json={"lucky_password": "new-password"})
        self.assertEqual(db.get_settings()["lucky_admin_token"], "")

        db.update_settings({"lucky_admin_token": "cached-session"})
        self.client.put("/api/settings", json={"lucky_account": "another-admin"})
        self.assertEqual(db.get_settings()["lucky_admin_token"], "")

        db.update_settings({"lucky_admin_token": "cached-session"})
        self.client.put(
            "/api/settings", json={"lucky_base_url": "http://other-lucky:16601"}
        )
        self.assertEqual(db.get_settings()["lucky_admin_token"], "")

        db.update_settings({"lucky_admin_token": "cached-session"})
        self.client.put("/api/settings", json={"clear_lucky_session": True})
        self.assertEqual(db.get_settings()["lucky_admin_token"], "")

    def test_settings_validation_errors_are_json(self) -> None:
        response = self.client.put(
            "/api/settings", json={"lucky_base_url": "ftp://bad.example"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.get_json())
        not_json = self.client.put(
            "/api/settings", data="not-json", content_type="text/plain"
        )
        self.assertEqual(not_json.status_code, 400)
        self.assertIn("JSON", not_json.get_json()["error"])
        self.assertEqual(
            self.client.get("/api/settings").get_json()["lucky_base_url"],
            "http://127.0.0.1:16601",
        )

    def test_natfrp_service_settings_and_test_endpoint(self) -> None:
        defaults = self.client.get("/api/settings").get_json()
        self.assertFalse(defaults["natfrp_service_enabled"])
        self.assertEqual(defaults["natfrp_service_container"], "natfrp-service")
        self.assertEqual(
            defaults["natfrp_service_config_path"], "/config/natfrp/config.json"
        )
        self.assertFalse(defaults["natfrp_service_configured"])
        self.assertNotIn("natfrp_service_pending", defaults)
        for removed_key in (
            "natfrp_service_transport",
            "natfrp_service_ssh_host",
            "natfrp_service_ssh_port",
            "natfrp_service_ssh_user",
            "natfrp_service_ssh_key",
        ):
            self.assertNotIn(removed_key, defaults)

        relative_path = self.client.put(
            "/api/settings",
            json={"natfrp_service_config_path": "relative/config.json"},
        )
        self.assertEqual(relative_path.status_code, 400)
        self.assertIn("绝对路径", relative_path.get_json()["error"])

        enabled = self.client.put(
            "/api/settings",
            json={
                "natfrp_service_enabled": True,
                "natfrp_service_container": "natfrp-custom",
                "natfrp_service_config_path": "/srv/natfrp/config.json",
            },
        )
        self.assertEqual(enabled.status_code, 200)
        saved = enabled.get_json()
        self.assertTrue(saved["natfrp_service_enabled"])
        self.assertEqual(saved["natfrp_service_container"], "natfrp-custom")
        self.assertEqual(saved["natfrp_service_config_path"], "/srv/natfrp/config.json")
        self.assertTrue(saved["natfrp_service_configured"])
        self.assertNotIn("natfrp_service_pending", saved)
        self.assertNotIn("natfrp_service_transport", saved)

        tested = self.client.post("/api/providers/test/natfrp-service")
        self.assertEqual(tested.status_code, 200)
        result = tested.get_json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["provider"], "natfrp-service")
        self.assertIn("natfrp-custom", result["message"])
        self.assertEqual(self.service.test_calls, 1)

        self.service.fail_test = True
        failed = self.client.post("/api/providers/test/natfrp-service")
        self.assertEqual(failed.status_code, 200)
        self.assertFalse(failed.get_json()["ok"])
        self.assertIn("模拟启动器测试失败", failed.get_json()["message"])

        # Removed SSH keys and other unrelated settings do not disturb the
        # mounted-Docker integration, and an unrelated save keeps it intact.
        kept = self.client.put(
            "/api/settings",
            json={
                "lucky_base_url": "http://lucky.local:16601",
                "natfrp_service_ssh_host": "192.0.2.10",
                "natfrp_service_transport": "ssh",
            },
        ).get_json()
        self.assertEqual(kept["natfrp_service_container"], "natfrp-custom")
        self.assertEqual(kept["natfrp_service_config_path"], "/srv/natfrp/config.json")
        self.assertNotIn("natfrp_service_ssh_host", kept)
        self.assertNotIn("natfrp_service_transport", kept)

    def test_disabling_natfrp_service_clears_pending_marker(self) -> None:
        db = self.app.extensions["manager_db"]
        self._save_settings(
            natfrp_service_enabled=True,
            natfrp_service_config_path="/config/natfrp/config.json",
        )
        db.update_settings({"natfrp_service_pending": "1"})
        disabled = self.client.put(
            "/api/settings", json={"natfrp_service_enabled": False}
        ).get_json()
        self.assertFalse(disabled["natfrp_service_enabled"])
        self.assertFalse(disabled["natfrp_service_configured"])
        self.assertEqual(db.get_settings()["natfrp_service_pending"], "0")

    def test_provider_test_and_list_endpoints(self) -> None:
        self._save_settings()
        lucky = self.client.post("/api/providers/test/lucky").get_json()
        self.assertTrue(lucky["ok"])
        natfrp = self.client.post("/api/providers/test/natfrp").get_json()
        self.assertEqual(natfrp["user"], "tester")
        self.assertEqual(self.client.post("/api/providers/test/nope").status_code, 404)

        listeners = self.client.get("/api/lucky/listeners").get_json()["items"]
        self.assertEqual(len(listeners), 2)
        self.assertEqual(listeners[0]["rule_key"], "rule-https")
        nodes = self.client.get("/api/natfrp/nodes").get_json()["items"]
        self.assertEqual(nodes[0]["name"], "华东节点")

    def test_create_mapping_without_sync_does_not_call_providers(self) -> None:
        response = self._create_mapping(auto_sync=False)
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertIsNone(data["sync"])
        mapping = data["mapping"]
        self.assertEqual(mapping["domains"], ["blog.example.com"])
        self.assertIs(mapping["enabled"], True)
        self.assertIs(mapping["natfrp_enabled"], True)
        self.assertEqual(mapping["natfrp_name"], "")
        self.assertEqual(mapping["natfrp_node"], "")
        self.assertEqual(self.lucky.calls, [])
        self.assertEqual(self.natfrp.calls, [])

    def test_create_mapping_auto_sync_persists_remote_references(self) -> None:
        self._save_settings()
        response = self._create_mapping()
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        sync = data["sync"]
        self.assertEqual(sync["status"], "success")
        mapping = data["mapping"]
        self.assertEqual(mapping["lucky_rule_key"], "rule-https")
        self.assertTrue(mapping["lucky_route_key"])
        self.assertEqual(mapping["natfrp_tunnel_id"], "")
        self.assertTrue(data["natfrp"]["ok"])
        self.assertEqual(data["ddns"]["action"], "skipped")
        self.assertEqual(mapping["last_sync_status"], "success")
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.assertEqual(len(self.lucky.listeners[0]["ProxyList"]), 1)
        self.assertEqual(self.lucky.listeners[0]["ProxyList"][0]["Domains"], ["blog.example.com"])

        groups = self.client.get("/api/natfrp/groups").get_json()
        self.assertEqual(groups["items"][0]["tunnel_id"], "9001")
        self.assertEqual(groups["items"][0]["domains"], ["blog.example.com"])
        self.assertEqual(groups["items"][0]["frp_domain"], "cn.example")
        self.assertEqual(groups["plan"][0]["domains"], ["blog.example.com"])

        logs = self.client.get("/api/logs").get_json()["items"]
        self.assertEqual(len(logs), 2)
        self.assertEqual({log["provider"] for log in logs}, {"lucky", "natfrp"})

    def test_import_endpoint_imports_existing_domains_without_remote_mutation(self) -> None:
        self._save_settings()
        self.lucky.listeners[0]["ProxyList"] = [
            {
                "Key": "r-import",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["import.example.com"],
                "Locations": ["http://{CRON_fnos_ip_1}:16601"],
                "Remark": "导入站点",
            }
        ]
        self.natfrp.tunnels = [
            {
                "id": "9001",
                "name": "natfrp0",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": 443,
                "remote": "import.example.com",
            }
        ]

        response = self.client.post("/api/mappings/import")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["created_count"], 1)
        self.assertEqual(data["skipped"], [])
        mapping = data["created"][0]
        self.assertEqual(mapping["domains"], ["import.example.com"])
        self.assertEqual(mapping["lucky_target"], "http://{CRON_fnos_ip_1}:16601")
        self.assertEqual(mapping["local_ip"], "127.0.0.1")
        self.assertEqual(mapping["local_port"], 16601)
        self.assertIs(mapping["natfrp_enabled"], True)
        self.assertEqual(mapping["natfrp_tunnel_id"], "9001")
        self.assertEqual(mapping["natfrp_node"], "1")
        self.assertEqual(data["natfrp"]["tunnels"][0]["frp_domain"], "cn.example")
        self.assertEqual(data["natfrp"]["matched_mapping_count"], 1)

        fetched = self.client.get(f"/api/mappings/{mapping['id']}").get_json()["mapping"]
        self.assertEqual(fetched["lucky_target"], "http://{CRON_fnos_ip_1}:16601")
        self.assertEqual(fetched["natfrp_tunnel_id"], "9001")
        self.assertEqual(fetched["natfrp_name"], "natfrp0")
        self.assertEqual(fetched["natfrp_type"], "https")
        self.assertEqual(fetched["natfrp_remote"], "import.example.com")

        groups = self.client.get("/api/natfrp/groups").get_json()
        self.assertEqual(groups["items"], [])
        self.assertEqual(len(groups["observed"]), 1)
        self.assertEqual(groups["observed"][0]["tunnel_id"], "9001")
        self.assertEqual(groups["observed"][0]["name"], "natfrp0")
        self.assertEqual(groups["observed"][0]["frp_domain"], "cn.example")
        self.assertEqual(groups["observed"][0]["domains"], ["import.example.com"])
        self.assertEqual(
            [call[0] for call in self.lucky.calls], ["list_reverse_proxy_routes"]
        )
        self.assertEqual(self.natfrp.calls, [("list_tunnels", {})])
        logs = self.client.get("/api/logs").get_json()["items"]
        self.assertEqual(logs[0]["provider"], "import")
        self.assertEqual(logs[0]["mapping_name"], "平台导入")

    def test_import_endpoint_requires_credentials(self) -> None:
        response = self.client.post("/api/mappings/import")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Lucky 管理员账号和密码", response.get_json()["error"])
        self.assertEqual(self.lucky.calls, [])
        self.assertEqual(self.natfrp.calls, [])

    def test_natfrp_wildcard_domain_is_rejected_when_enabled(self) -> None:
        payload = {
            "name": "wildcard",
            "domains": "*.example.com",
            "local_ip": "10.0.0.3",
            "local_port": 80,
            "natfrp_enabled": True,
            "auto_sync": False,
        }
        response = self.client.post("/api/mappings", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertIn("泛域名", response.get_json()["error"])
        self.assertEqual(self.client.get("/api/mappings").get_json()["items"], [])

        lucky_only = self.client.post(
            "/api/mappings", json={**payload, "natfrp_enabled": False}
        )
        self.assertEqual(lucky_only.status_code, 201)
        self.assertEqual(lucky_only.get_json()["mapping"]["domains"], ["*.example.com"])

    def test_validation_error_returns_400(self) -> None:
        response = self._create_mapping(domains=[])
        self.assertEqual(response.status_code, 400)
        self.assertIn("域名", response.get_json()["error"])
        response = self._create_mapping(local_port=70000, auto_sync=False)
        self.assertEqual(response.status_code, 400)

    def test_mapping_accepts_domain_and_service_address_only(self) -> None:
        self._save_settings(natfrp_tunnel_type="http")
        response = self.client.post(
            "/api/mappings",
            json={
                "domains": "lucky.techpoetry.cn",
                "local_ip": "192.168.4.48",
                "local_port": 10000,
                "auto_sync": True,
            },
        )
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertEqual(data["mapping"]["name"], "lucky.techpoetry.cn")
        self.assertIs(data["mapping"]["lucky_enabled"], True)
        self.assertIs(data["mapping"]["natfrp_enabled"], True)
        self.assertTrue(data["sync"]["ok"])
        self.assertTrue(data["natfrp"]["ok"])
        self.assertEqual(self.natfrp.tunnels[0]["type"], "http")
        self.assertEqual(self.natfrp.tunnels[0]["remote"], "lucky.techpoetry.cn")
        lucky_route = self.lucky.listeners[0]["ProxyList"][0]
        self.assertEqual(lucky_route["Domains"], ["lucky.techpoetry.cn"])
        self.assertEqual(lucky_route["Locations"], ["http://192.168.4.48:10000"])

    def test_update_mapping_and_get(self) -> None:
        created = self._create_mapping(auto_sync=False).get_json()["mapping"]
        mapping_id = created["id"]
        response = self.client.put(
            f"/api/mappings/{mapping_id}",
            json={"name": "新名字", "local_port": 9090, "enabled": False, "auto_sync": False},
        )
        self.assertEqual(response.status_code, 200)
        mapping = response.get_json()["mapping"]
        self.assertEqual(mapping["name"], "新名字")
        self.assertEqual(mapping["local_port"], 9090)
        self.assertFalse(mapping["enabled"])
        self.assertEqual(mapping["domains"], ["blog.example.com"])
        self.assertEqual(
            self.client.get(f"/api/mappings/{mapping_id}").get_json()["mapping"]["name"],
            "新名字",
        )
        self.assertEqual(self.client.get("/api/mappings/99999").status_code, 404)
        self.assertEqual(
            self.client.put("/api/mappings/99999", json={"name": "x"}).status_code, 404
        )

    def test_disable_mapping_cleans_both_providers(self) -> None:
        self._save_settings()
        mapping = self._create_mapping().get_json()["mapping"]
        mapping_id = mapping["id"]
        self.assertEqual(len(self.lucky.listeners[0]["ProxyList"]), 1)
        self.assertEqual(len(self.natfrp.tunnels), 1)

        response = self.client.put(
            f"/api/mappings/{mapping_id}", json={"enabled": False}
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["sync"]["status"], "success")
        self.assertFalse(data["mapping"]["enabled"])
        self.assertEqual(data["mapping"]["lucky_route_key"], "")
        self.assertEqual(data["mapping"]["natfrp_tunnel_id"], "")
        self.assertTrue(data["natfrp"]["ok"])
        self.assertEqual(self.lucky.listeners[0]["ProxyList"], [])
        self.assertEqual(self.natfrp.tunnels, [])
        groups = self.client.get("/api/natfrp/groups").get_json()
        self.assertEqual(groups["items"], [])
        self.assertEqual(groups["plan"], [])

    def test_delete_mapping_cleans_remote_resources(self) -> None:
        self._save_settings()
        mapping = self._create_mapping().get_json()["mapping"]
        mapping_id = mapping["id"]

        response = self.client.delete(f"/api/mappings/{mapping_id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["deleted"])
        self.assertEqual(self.client.get(f"/api/mappings/{mapping_id}").status_code, 404)
        self.assertEqual(self.lucky.listeners[0]["ProxyList"], [])
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual(self.client.get("/api/mappings").get_json()["items"], [])

    def test_delete_mapping_keeps_record_when_cleanup_fails(self) -> None:
        self._save_settings()
        mapping = self._create_mapping().get_json()["mapping"]
        mapping_id = mapping["id"]
        self.lucky.fail_remove = True
        self.natfrp.fail_delete = True

        response = self.client.delete(f"/api/mappings/{mapping_id}")
        self.assertEqual(response.status_code, 409)
        data = response.get_json()
        self.assertIn("清理失败", data["error"])
        self.assertEqual(data["mapping"]["id"], mapping_id)
        self.assertFalse(data["mapping"]["enabled"])
        self.assertEqual(data["sync"]["status"], "error")

        stored = self.client.get(f"/api/mappings/{mapping_id}").get_json()["mapping"]
        self.assertFalse(stored["enabled"])
        self.assertTrue(stored["lucky_route_key"])
        groups = self.client.get("/api/natfrp/groups").get_json()["items"]
        self.assertEqual(groups[0]["tunnel_id"], "9001")
        self.assertEqual(len(self.natfrp.tunnels), 1)

        self.lucky.fail_remove = False
        self.natfrp.fail_delete = False
        retry = self.client.delete(f"/api/mappings/{mapping_id}")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(self.client.get(f"/api/mappings/{mapping_id}").status_code, 404)
        self.assertEqual(self.lucky.listeners[0]["ProxyList"], [])
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual(self.client.get("/api/natfrp/groups").get_json()["items"], [])

    def test_sync_endpoints_and_unknown_sync(self) -> None:
        self._save_settings()
        first = self._create_mapping(auto_sync=False).get_json()["mapping"]
        second = self._create_mapping(
            name="NAS",
            domains="nas.example.com",
            auto_sync=False,
        ).get_json()["mapping"]

        single = self.client.post(f"/api/mappings/{first['id']}/sync")
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.get_json()["sync"]["status"], "success")
        self.assertTrue(single.get_json()["mapping"]["lucky_route_key"])

        result = self.client.post("/api/sync").get_json()
        self.assertEqual(result["summary"]["total"], 2)
        self.assertEqual(result["summary"]["success"], 2)
        self.assertEqual(len(result["results"]), 2)

        self.assertEqual(self.client.post("/api/mappings/99999/sync").status_code, 404)
        self.assertEqual(self.client.post("/api/sync").get_json()["summary"]["total"], 2)

    def test_ddns_tasks_and_group_settings_endpoints(self) -> None:
        self._save_settings()
        self.lucky.ddns_tasks["task-1"] = {
            "TaskKey": "task-1",
            "Name": "Aliyun",
            "Enable": True,
            "Records": [
                {
                    "Key": "record-1",
                    "Disable": False,
                    "SyncRecordData": {
                        "type": "CNAME",
                        "fullDomainName": "blog.example.com",
                        "CNAMEContent": "old.example.com",
                    },
                }
            ],
        }
        self.lucky.ddns_tasks["task-2"] = {
            "TaskKey": "task-2",
            "Name": "DNSPod",
            "Enable": False,
            "Records": [],
        }
        tasks = self.client.get("/api/lucky/ddns-tasks").get_json()["items"]
        self.assertEqual(
            tasks,
            [
                {
                    "task_key": "task-1",
                    "name": "Aliyun",
                    "enabled": True,
                    "record_count": 1,
                    "cname_count": 1,
                },
                {
                    "task_key": "task-2",
                    "name": "DNSPod",
                    "enabled": False,
                    "record_count": 0,
                    "cname_count": 0,
                },
            ],
        )

        updated = self.client.put(
            "/api/settings",
            json={
                "lucky_ddns_task_key": "task-1",
                "natfrp_tunnel_node": "1",
                "natfrp_tunnel_type": "http",
            },
        ).get_json()
        self.assertEqual(updated["lucky_ddns_task_key"], "task-1")
        self.assertEqual(updated["natfrp_tunnel_node"], "1")
        self.assertEqual(updated["natfrp_tunnel_type"], "http")
        bad_type = self.client.put("/api/settings", json={"natfrp_tunnel_type": "tcp"})
        self.assertEqual(bad_type.status_code, 400)
        self.assertIn("HTTP 或 HTTPS", bad_type.get_json()["error"])

        mapping = self._create_mapping(auto_sync=False).get_json()["mapping"]
        groups = self.client.get("/api/natfrp/groups").get_json()
        self.assertEqual(groups["node"], "1")
        self.assertEqual(groups["local_port"], "443")
        self.assertEqual(groups["tunnel_type"], "http")
        self.assertEqual(groups["ddns_task_key"], "task-1")
        self.assertEqual(groups["plan"][0]["domains"], ["blog.example.com"])
        self.assertEqual(groups["items"], [])

        synced = self.client.post(f"/api/mappings/{mapping['id']}/sync")
        self.assertEqual(synced.status_code, 200)
        data = synced.get_json()
        self.assertEqual(data["sync"]["status"], "success")
        self.assertTrue(data["ddns"]["ok"])
        self.assertEqual(data["ddns"]["action"], "updated")
        groups = self.client.get("/api/natfrp/groups").get_json()
        self.assertEqual(groups["items"][0]["tunnel_id"], "9001")
        records = self.lucky.ddns_tasks["task-1"]["Records"]
        self.assertEqual(records[0]["SyncRecordData"]["CNAMEContent"], "cn.example")

    def test_logs_endpoint_returns_latest_first_and_handles_bad_limit(self) -> None:
        self._save_settings()
        self._create_mapping(auto_sync=True)
        logs = self.client.get("/api/logs?limit=1").get_json()["items"]
        self.assertEqual(len(logs), 1)
        bad = self.client.get("/api/logs?limit=not-int")
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(len(bad.get_json()["items"]), 2)

    def test_invalid_auto_sync_does_not_mutate_mappings(self) -> None:
        invalid_create = self._create_mapping(auto_sync="maybe")
        self.assertEqual(invalid_create.status_code, 400)
        self.assertEqual(self.client.get("/api/mappings").get_json()["items"], [])

        created = self._create_mapping(auto_sync=False).get_json()["mapping"]
        invalid_update = self.client.put(
            f"/api/mappings/{created['id']}",
            json={"name": "不应保存", "auto_sync": "maybe"},
        )
        self.assertEqual(invalid_update.status_code, 400)
        stored = self.client.get(f"/api/mappings/{created['id']}").get_json()["mapping"]
        self.assertEqual(stored["name"], "博客")

    def test_variables_template_settings_and_mapping_resolution(self) -> None:
        saved = self.client.put(
            "/api/variables",
            json={
                "items": [
                    {"name": "host", "value": "10.0.0.5"},
                    {"name": "port", "value": "8080"},
                    {"name": "app", "value": "blog"},
                    {"name": "domain", "value": "example.com"},
                ]
            },
        )
        self.assertEqual(saved.status_code, 200)
        saved_data = saved.get_json()
        self.assertEqual([item["name"] for item in saved_data["items"]], ["host", "port", "app", "domain"])
        self.assertEqual(saved_data["updated_mapping_count"], 0)
        self.assertEqual(saved_data["settings"]["templates"], {})

        settings = self.client.put(
            "/api/settings",
            json={
                "lucky_base_url": "http://{{host}}:16601",
                "lucky_listen_port": "{{port}}",
                "lucky_account": "admin",
            },
        )
        self.assertEqual(settings.status_code, 200)
        settings_data = settings.get_json()
        self.assertEqual(settings_data["lucky_base_url"], "http://10.0.0.5:16601")
        self.assertEqual(settings_data["lucky_listen_port"], "8080")
        self.assertEqual(
            settings_data["templates"],
            {
                "lucky_base_url": "http://{{host}}:16601",
                "lucky_listen_port": "{{port}}",
            },
        )

        created = self.client.post(
            "/api/mappings",
            json={
                "name": "{{app}}站点",
                "domains": "{{app}}.{{domain}}",
                "local_ip": "{{host}}",
                "local_port": "{{port}}",
                "auto_sync": False,
            },
        )
        self.assertEqual(created.status_code, 201)
        mapping = created.get_json()["mapping"]
        self.assertEqual(mapping["name"], "blog站点")
        self.assertEqual(mapping["domains"], ["blog.example.com"])
        self.assertEqual(mapping["local_ip"], "10.0.0.5")
        self.assertEqual(mapping["local_port"], 8080)
        self.assertEqual(
            mapping["templates"],
            {
                "name": "{{app}}站点",
                "domains": "{{app}}.{{domain}}",
                "local_ip": "{{host}}",
                "local_port": "{{port}}",
            },
        )
        self.assertIsNone(created.get_json()["sync"])
        self.assertEqual(self.lucky.calls, [])
        self.assertEqual(self.natfrp.calls, [])

        updated = self.client.put(
            "/api/variables",
            json={
                "items": [
                    {"name": "host", "value": "10.0.0.9"},
                    {"name": "port", "value": "9090"},
                    {"name": "app", "value": "api"},
                    {"name": "domain", "value": "example.com"},
                ]
            },
        )
        self.assertEqual(updated.status_code, 200)
        updated_data = updated.get_json()
        self.assertEqual(updated_data["updated_mapping_count"], 1)
        self.assertEqual(updated_data["settings"]["lucky_base_url"], "http://10.0.0.9:16601")
        self.assertEqual(updated_data["settings"]["lucky_listen_port"], "9090")
        self.assertEqual(
            updated_data["settings"]["templates"]["lucky_base_url"],
            "http://{{host}}:16601",
        )
        re_mapped = self.client.get(f"/api/mappings/{mapping['id']}").get_json()["mapping"]
        self.assertEqual(re_mapped["name"], "api站点")
        self.assertEqual(re_mapped["domains"], ["api.example.com"])
        self.assertEqual(re_mapped["local_ip"], "10.0.0.9")
        self.assertEqual(re_mapped["local_port"], 9090)
        self.assertEqual(re_mapped["templates"]["local_ip"], "{{host}}")

        literal_settings = self.client.put(
            "/api/settings", json={"lucky_base_url": "http://literal:16601"}
        ).get_json()
        self.assertEqual(literal_settings["lucky_base_url"], "http://literal:16601")
        self.assertNotIn("lucky_base_url", literal_settings["templates"])
        self.assertEqual(literal_settings["templates"]["lucky_listen_port"], "{{port}}")

        literal_mapping = self.client.put(
            f"/api/mappings/{mapping['id']}",
            json={"local_ip": "10.0.0.8", "auto_sync": False},
        ).get_json()["mapping"]
        self.assertEqual(literal_mapping["local_ip"], "10.0.0.8")
        self.assertNotIn("local_ip", literal_mapping["templates"])
        self.assertEqual(literal_mapping["templates"]["local_port"], "{{port}}")

        variables = self.client.get("/api/variables").get_json()
        self.assertEqual(
            variables["items"],
            [
                {"name": "host", "value": "10.0.0.9"},
                {"name": "port", "value": "9090"},
                {"name": "app", "value": "api"},
                {"name": "domain", "value": "example.com"},
            ],
        )

    def test_variables_direct_mapping_and_validation_errors(self) -> None:
        saved = self.client.put("/api/variables", json={"alpha": "one"})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["items"], [{"name": "alpha", "value": "one"}])

        cases = [
            ([{"name": "a b", "value": "x"}], "变量名不能包含"),
            ([{"name": "a", "value": "1"}, {"name": "a", "value": "2"}], "变量名重复"),
            ([{"name": "a", "value": "{{b}}"}, {"name": "b", "value": "{{a}}"}], "变量循环引用"),
            ({"nested": {"bad": "value"}}, "变量值必须是字符串"),
        ]
        for raw, expected in cases:
            payload = {"items": raw} if isinstance(raw, list) else raw
            response = self.client.put("/api/variables", json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertIn(expected, response.get_json()["error"])
            self.assertEqual(
                self.client.get("/api/variables").get_json()["items"],
                [{"name": "alpha", "value": "one"}],
            )

    def test_variables_update_is_atomic_when_resolution_fails(self) -> None:
        self.client.put(
            "/api/variables",
            json={"host": "10.0.0.5", "port": "8080"},
        )
        created = self.client.post(
            "/api/mappings",
            json={
                "name": "原子测试",
                "domains": "atomic.example.com",
                "local_ip": "{{host}}",
                "local_port": "{{port}}",
                "auto_sync": False,
            },
        ).get_json()["mapping"]

        invalid_ip = self.client.put(
            "/api/variables", json={"host": "not-an-ip", "port": "8080"}
        )
        self.assertEqual(invalid_ip.status_code, 400)
        self.assertIn("配置在变量更新后不合法", invalid_ip.get_json()["error"])

        missing_port = self.client.put("/api/variables", json={"host": "10.0.0.9"})
        self.assertEqual(missing_port.status_code, 400)
        self.assertIn("未定义的变量：port", missing_port.get_json()["error"])

        self.assertEqual(
            self.client.get("/api/variables").get_json()["items"],
            [{"name": "host", "value": "10.0.0.5"}, {"name": "port", "value": "8080"}],
        )
        stored = self.client.get(f"/api/mappings/{created['id']}").get_json()["mapping"]
        self.assertEqual(stored["local_ip"], "10.0.0.5")
        self.assertEqual(stored["local_port"], 8080)
        self.assertEqual(stored["templates"]["local_ip"], "{{host}}")
        self.assertEqual(self.lucky.calls, [])
        self.assertEqual(self.natfrp.calls, [])

    def test_unknown_api_route_is_json_404(self) -> None:
        response = self.client.get("/api/not-exists")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "接口不存在")
        self.assertEqual(self.client.post("/api/settings").status_code, 405)


if __name__ == "__main__":
    unittest.main()
