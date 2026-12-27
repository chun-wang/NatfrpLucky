from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from natfrp_lucky.db import Database
from natfrp_lucky.lucky_client import LuckyError
from natfrp_lucky.natfrp_client import NatfrpError
from natfrp_lucky.sync import SyncEngine, plan_natfrp_groups
from tests.fakes import FakeLuckyClient, FakeNatfrpClient


def create_mapping(db: Database, **overrides):
    values = {
        "name": "博客",
        "domains": "blog.example.com",
        "local_ip": "10.0.0.2",
        "local_port": 8080,
        "enabled": 1,
        "lucky_enabled": 1,
        "natfrp_enabled": 0,
    }
    values.update(overrides)
    if isinstance(values.get("domains"), list):
        values["domains"] = "\n".join(values["domains"])
    return db.create_mapping(values)


def ddns_record(
    domain: str,
    *,
    key: str,
    record_type: str = "CNAME",
    content: str = "",
    zone: str = "example.com",
) -> dict:
    sub = domain[: -len(zone)].rstrip(".") if domain.endswith(zone) else domain
    return {
        "Key": key,
        "Disable": False,
        "SyncRecordData": {
            "BizName": "web",
            "type": record_type,
            "fullDomainName": domain,
            "DomainName": zone,
            "SubDomainName": sub or "@",
            "CNAMEContent": content,
            "line": "",
            "ttl": 0,
            "remark": "test",
        },
    }


class SyncEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.db_path = tempfile.mkstemp(prefix="natfrp-lucky-test-", suffix=".db")
        os.close(fd)
        self.db = Database(self.db_path)
        self.lucky = FakeLuckyClient()
        self.natfrp = FakeNatfrpClient()
        self.engine = SyncEngine(
            self.db,
            lucky_factory=lambda settings: self.lucky,
            natfrp_factory=lambda settings: self.natfrp,
        )
        self.db.update_settings(
            {
                "lucky_base_url": "http://lucky.local:16601",
                "lucky_account": "admin",
                "lucky_password": "lucky-password",
                "lucky_rule_key": "rule-https",
                "lucky_listen_port": "443",
                "natfrp_token": "natfrp-token",
                "natfrp_tunnel_node": "1",
            }
        )

    def tearDown(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def test_plan_natfrp_groups_sorts_dedupes_and_batches_by_three(self) -> None:
        mappings = [
            {
                "id": 1,
                "enabled": True,
                "natfrp_enabled": True,
                "domains": ["d.example.com", "a.example.com"],
            },
            {
                "id": 2,
                "enabled": False,
                "natfrp_enabled": True,
                "domains": ["disabled.example.com"],
            },
            {
                "id": 3,
                "enabled": True,
                "natfrp_enabled": False,
                "domains": ["lucky-only.example.com"],
            },
            {
                "id": 4,
                "enabled": True,
                "natfrp_enabled": True,
                "domains": [
                    "D.EXAMPLE.COM",
                    "b.example.com",
                    "c.example.com",
                    "e.example.com",
                    "*.example.com",
                ],
            },
        ]
        plan = plan_natfrp_groups(mappings)
        self.assertEqual(
            [(group["slot"], group["name"], group["domains"]) for group in plan],
            [
                (1, "lfgrp_01", ["*.example.com", "a.example.com", "b.example.com"]),
                (2, "lfgrp_02", ["c.example.com", "d.example.com", "e.example.com"]),
            ],
        )
        self.assertEqual(
            plan[0]["remote"], "*.example.com,a.example.com,b.example.com"
        )

    def test_database_migration_adds_lucky_target_column(self) -> None:
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("ALTER TABLE mappings DROP COLUMN lucky_target")
            connection.commit()
        finally:
            connection.close()
        self.db = Database(self.db_path)
        mapping = create_mapping(self.db, lucky_target="http://{CRON_fnos_ip_1}:16601")
        saved = self.db.get_mapping(mapping["id"])
        self.assertEqual(saved["lucky_target"], "http://{CRON_fnos_ip_1}:16601")

    def test_lucky_route_uses_stored_raw_target(self) -> None:
        mapping = create_mapping(
            self.db,
            local_ip="127.0.0.1",
            local_port=16601,
            lucky_target="http://{CRON_fnos_ip_1}:16601",
        )
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        route = self.lucky.listeners[0]["ProxyList"][0]
        self.assertEqual(route["Locations"], ["http://{CRON_fnos_ip_1}:16601"])

    def test_import_existing_imports_lucky_routes_and_natfrp_bindings(self) -> None:
        self.lucky.listeners[0]["ProxyList"] = [
            {
                "Key": "r-modern",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["a.example.com"],
                "Locations": ["http://{CRON_fnos_ip_1}:16601"],
                "Remark": "A 站",
            },
            {
                "Key": "r-disabled",
                "Enable": False,
                "WebServiceType": "reverseproxy",
                "Domains": ["b.example.com"],
                "Locations": ["https://192.168.1.5"],
            },
            {
                "Key": "r-legacy",
                "Enable": True,
                "Locations": ["c.example.com"],
                "ProxyPass": "http://10.0.0.9:8080",
            },
        ]
        self.natfrp.tunnels = [
            {
                "id": "9001",
                "name": "natfrp0",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": 443,
                "remote": "a.example.com, b.example.com",
            }
        ]

        result = self.engine.import_existing()
        self.assertEqual(result["created_count"], 3)
        self.assertEqual(result["lucky"]["route_count"], 3)
        self.assertEqual(result["lucky"]["rule_key"], "rule-https")
        self.assertEqual(result["natfrp"]["domain_count"], 2)
        self.assertEqual(result["natfrp"]["tunnel_count"], 1)
        self.assertEqual(result["natfrp"]["tunnels"][0]["frp_domain"], "cn.example")
        self.assertEqual(result["natfrp"]["matched_mapping_count"], 2)
        self.assertEqual(
            result["natfrp"]["matched_domains"], ["a.example.com", "b.example.com"]
        )

        by_domain = {
            mapping["domains"][0]: mapping for mapping in self.db.list_mappings()
        }
        site_a = by_domain["a.example.com"]
        self.assertEqual(site_a["name"], "A 站")
        self.assertEqual(site_a["enabled"], 1)
        self.assertEqual(site_a["lucky_enabled"], 1)
        self.assertEqual(site_a["natfrp_enabled"], 1)
        self.assertEqual(site_a["lucky_rule_key"], "rule-https")
        self.assertEqual(site_a["lucky_route_key"], "r-modern")
        self.assertEqual(site_a["lucky_target"], "http://{CRON_fnos_ip_1}:16601")
        self.assertEqual(site_a["local_ip"], "127.0.0.1")
        self.assertEqual(site_a["local_port"], 16601)
        self.assertEqual(site_a["natfrp_tunnel_id"], "9001")
        self.assertEqual(site_a["natfrp_name"], "natfrp0")
        self.assertEqual(site_a["natfrp_node"], "1")
        self.assertEqual(site_a["natfrp_type"], "https")
        self.assertEqual(site_a["natfrp_remote"], "a.example.com")
        self.assertEqual(site_a["natfrp_remote_actual"], "a.example.com, b.example.com")
        self.assertEqual(
            next(item for item in result["created"] if item["id"] == site_a["id"])[
                "natfrp_tunnel_id"
            ],
            "9001",
        )

        site_b = by_domain["b.example.com"]
        self.assertEqual(site_b["enabled"], 1)
        self.assertEqual(site_b["lucky_enabled"], 0)
        self.assertEqual(site_b["natfrp_enabled"], 1)
        self.assertEqual(site_b["lucky_target"], "https://192.168.1.5")
        self.assertEqual(site_b["local_ip"], "192.168.1.5")
        self.assertEqual(site_b["local_port"], 443)
        self.assertEqual(site_b["lucky_rule_key"], "")
        self.assertEqual(site_b["natfrp_tunnel_id"], "9001")
        self.assertEqual(site_b["natfrp_remote"], "b.example.com")

        site_c = by_domain["c.example.com"]
        self.assertEqual(site_c["name"], "c.example.com")
        self.assertEqual(site_c["natfrp_enabled"], 0)
        self.assertEqual(site_c["lucky_enabled"], 1)
        self.assertEqual(site_c["lucky_target"], "http://10.0.0.9:8080")
        self.assertEqual(site_c["local_ip"], "10.0.0.9")
        self.assertEqual(site_c["local_port"], 8080)
        self.assertEqual(site_c["natfrp_tunnel_id"], "")

        groups = self.engine.natfrp_groups_data()
        self.assertEqual(groups["items"], [])
        self.assertEqual(len(groups["observed"]), 1)
        observed = groups["observed"][0]
        self.assertEqual(observed["tunnel_id"], "9001")
        self.assertEqual(observed["name"], "natfrp0")
        self.assertEqual(observed["type"], "https")
        self.assertEqual(observed["node"], "1")
        self.assertEqual(observed["local_ip"], "127.0.0.1")
        self.assertEqual(observed["local_port"], "443")
        self.assertEqual(observed["frp_domain"], "cn.example")
        self.assertEqual(observed["remote"], "a.example.com, b.example.com")
        self.assertEqual(observed["domains"], ["a.example.com", "b.example.com"])

        # Import is read-only against both platforms.
        self.assertEqual(
            [call[0] for call in self.lucky.calls], ["list_reverse_proxy_routes"]
        )
        self.assertEqual(self.natfrp.calls, [("list_tunnels", {})])

    def test_import_existing_skips_duplicates_and_reports_warnings(self) -> None:
        create_mapping(self.db, domains="duplicate.example.com", natfrp_enabled=0)
        self.lucky.listeners[0]["ProxyList"] = [
            {
                "Key": "r-dup",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["duplicate.example.com"],
                "Locations": ["http://10.0.0.5:8080"],
                "Remark": "重复",
            },
            {
                "Key": "r-static",
                "Enable": True,
                "WebServiceType": "static",
                "Domains": ["static.example.com"],
                "Locations": ["/var/www"],
                "Remark": "静态",
            },
            {
                "Key": "r-multi",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["multi.example.com"],
                "Locations": ["http://10.0.0.1:80", "http://10.0.0.2:80"],
                "Remark": "多目标",
            },
            {
                "Key": "r-empty",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": [],
                "Locations": ["http://10.0.0.1:80"],
                "Remark": "无域名",
            },
        ]
        self.natfrp.tunnels = [
            {
                "id": "9002",
                "name": "natfrp-orphan",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": 443,
                "remote": "orphan.example.com",
            }
        ]

        result = self.engine.import_existing()
        self.assertEqual(result["created_count"], 0)
        self.assertEqual(result["skipped"].__len__(), 4)
        reasons = "\n".join(item["reason"] for item in result["skipped"])
        self.assertIn("本地已存在域名：duplicate.example.com", reasons)
        self.assertIn("不是反向代理路由（static）", reasons)
        self.assertIn("上游目标数量为 2", reasons)
        self.assertIn("没有可导入的域名", reasons)
        self.assertEqual(result["natfrp"]["unmanaged_domains"], ["orphan.example.com"])
        self.assertEqual(result["natfrp"]["matched_mapping_count"], 0)
        self.assertTrue(any("未纳入启用的映射" in warning for warning in result["warnings"]))
        observed = self.engine.natfrp_groups_data()["observed"]
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["tunnel_id"], "9002")
        self.assertEqual(observed[0]["name"], "natfrp-orphan")
        self.assertEqual(observed[0]["domains"], ["orphan.example.com"])
        self.assertEqual(self.lucky.calls[-1][0], "list_reverse_proxy_routes")

    def test_import_matches_existing_mapping_to_natfrp_tunnel(self) -> None:
        existing = create_mapping(
            self.db, domains="existing.example.com", natfrp_enabled=0
        )
        self.lucky.listeners[0]["ProxyList"] = [
            {
                "Key": "r-existing",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["existing.example.com"],
                "Locations": ["http://10.0.0.5:8080"],
                "Remark": "已有站点",
            }
        ]
        self.natfrp.tunnels = [
            {
                "id": "9100",
                "name": "natfrp-existing",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": 443,
                "remote": "existing.example.com, unmanaged.example.com",
            }
        ]

        result = self.engine.import_existing()
        self.assertEqual(result["created_count"], 0)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(result["natfrp"]["matched_mapping_count"], 1)
        self.assertEqual(result["natfrp"]["unmanaged_domains"], ["unmanaged.example.com"])
        matched = self.db.get_mapping(existing["id"])
        assert matched is not None
        self.assertTrue(matched["natfrp_enabled"])
        self.assertEqual(matched["natfrp_tunnel_id"], "9100")
        self.assertEqual(matched["natfrp_name"], "natfrp-existing")
        self.assertEqual(matched["natfrp_node"], "1")
        self.assertEqual(matched["natfrp_type"], "https")
        self.assertEqual(matched["natfrp_remote"], "existing.example.com")
        self.assertEqual(
            matched["natfrp_remote_actual"],
            "existing.example.com, unmanaged.example.com",
        )
        observed = self.engine.natfrp_groups_data()["observed"]
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["frp_domain"], "cn.example")

    def test_successful_natfrp_sync_clears_import_snapshot(self) -> None:
        self.lucky.listeners[0]["ProxyList"] = [
            {
                "Key": "r-a",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["a.example.com"],
                "Locations": ["http://10.0.0.1:8080"],
                "Remark": "A",
            },
            {
                "Key": "r-b",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": ["b.example.com"],
                "Locations": ["http://10.0.0.2:8080"],
                "Remark": "B",
            },
        ]
        self.natfrp.tunnels = [
            {
                "id": "9101",
                "name": "natfrp-legacy",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": 443,
                "remote": "a.example.com, b.example.com",
            }
        ]
        imported = self.engine.import_existing()
        self.assertEqual(imported["natfrp"]["matched_mapping_count"], 2)
        self.assertEqual(len(self.engine.natfrp_groups_data()["observed"]), 1)

        outcome = self.engine.sync_all()
        self.assertTrue(outcome["natfrp"]["ok"])
        groups = self.engine.natfrp_groups_data()
        self.assertEqual(groups["observed"], [])
        self.assertEqual(len(groups["items"]), 1)
        self.assertEqual(groups["items"][0]["tunnel_id"], "9101")
        self.assertEqual(groups["items"][0]["domains"], ["a.example.com", "b.example.com"])
        self.assertEqual(groups["items"][0]["frp_domain"], "cn.example")

    def test_import_existing_requires_provider_credentials(self) -> None:
        self.db.update_settings({"natfrp_token": ""})
        with self.assertRaisesRegex(Exception, "natfrp 访问密钥"):
            self.engine.import_existing()
        self.assertEqual(self.lucky.calls, [])

    def test_lucky_route_lifecycle(self) -> None:
        mapping = create_mapping(self.db)
        outcome = self.engine.sync_mapping(mapping["id"])
        sync = outcome["sync"]
        self.assertEqual(sync["status"], "success")
        self.assertEqual(sync["attempted"], 1)
        self.assertEqual(outcome["mapping"]["lucky_rule_key"], "rule-https")
        route_key = outcome["mapping"]["lucky_route_key"]
        self.assertTrue(route_key)
        route = self.lucky.listeners[0]["ProxyList"][0]
        self.assertEqual(route["Key"], route_key)
        self.assertEqual(route["WebServiceType"], "reverseproxy")
        self.assertEqual(route["Domains"], ["blog.example.com"])
        self.assertEqual(route["Locations"], ["http://10.0.0.2:8080"])
        self.assertNotIn("ProxyPass", route)

        # Update the mapping and sync again: the same route is edited, not duplicated.
        self.db.update_mapping(mapping["id"], {"local_port": 9090, "name": "新博客"})
        second = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(second["sync"]["status"], "success")
        self.assertEqual(second["mapping"]["lucky_route_key"], route_key)
        self.assertEqual(len(self.lucky.listeners[0]["ProxyList"]), 1)
        route = self.lucky.listeners[0]["ProxyList"][0]
        self.assertEqual(route["Locations"], ["http://10.0.0.2:9090"])
        self.assertEqual(second["sync"]["providers"][0]["action"], "updated")
        self.assertEqual(second["mapping"]["last_sync_status"], "success")

    def test_lucky_route_is_removed_when_mapping_disabled(self) -> None:
        mapping = create_mapping(self.db)
        synced = self.engine.sync_mapping(mapping["id"])["mapping"]
        self.db.update_mapping(mapping["id"], {"enabled": 0})
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertEqual(outcome["mapping"]["lucky_route_key"], "")
        self.assertEqual(outcome["mapping"]["lucky_rule_key"], "")
        self.assertEqual(self.lucky.listeners[0]["ProxyList"], [])
        self.assertEqual(self.lucky.calls[-1][0], "remove_route")
        self.assertEqual(self.lucky.calls[-1][1]["existing_rule_key"], synced["lucky_rule_key"])
        self.assertEqual(self.lucky.calls[-1][1]["existing_route_key"], synced["lucky_route_key"])

    def test_natfrp_creates_group_tunnel_pointing_at_lucky(self) -> None:
        mapping = create_mapping(self.db, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertTrue(outcome["natfrp"]["ok"])
        self.assertEqual(outcome["natfrp"]["action"], "updated")
        self.assertEqual(outcome["natfrp"]["tunnel_count"], 1)
        self.assertEqual(outcome["natfrp"]["domain_count"], 1)
        self.assertEqual(outcome["ddns"]["action"], "skipped")
        self.assertEqual(outcome["mapping"]["natfrp_tunnel_id"], "")

        create_call = next(call for call in self.natfrp.calls if call[0] == "create_tunnel")
        self.assertEqual(
            create_call[1],
            {
                "name": "lfgrp_01",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": "443",
                "remote": "blog.example.com",
                "note": "natfrp-lucky lfgrp_01",
            },
        )
        self.assertEqual(len(self.natfrp.tunnels), 1)
        tunnel = self.natfrp.tunnels[0]
        self.assertEqual(tunnel["type"], "https")
        self.assertEqual(tunnel["local_ip"], "127.0.0.1")
        self.assertEqual(tunnel["local_port"], "443")
        groups = self.engine.natfrp_groups_data()
        self.assertEqual(len(groups["items"]), 1)
        stored = groups["items"][0]
        self.assertEqual(stored["slot"], 1)
        self.assertEqual(stored["tunnel_id"], "9001")
        self.assertEqual(stored["name"], "lfgrp_01")
        self.assertEqual(stored["node"], "1")
        self.assertEqual(stored["frp_domain"], "cn.example")
        self.assertEqual(stored["domains"], ["blog.example.com"])
        self.assertEqual(groups["plan"][0]["domains"], ["blog.example.com"])
        self.assertEqual(groups["node"], "1")
        self.assertEqual(groups["local_port"], "443")
        self.assertEqual(groups["tunnel_type"], "https")

    def test_natfrp_creates_http_tunnel_when_configured(self) -> None:
        self.db.update_settings({"natfrp_tunnel_type": "http"})
        mapping = create_mapping(self.db, natfrp_enabled=1, lucky_enabled=0)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertTrue(outcome["sync"]["ok"])
        create_call = next(call for call in self.natfrp.calls if call[0] == "create_tunnel")
        self.assertEqual(create_call[1]["type"], "http")
        self.assertEqual(self.natfrp.tunnels[0]["type"], "http")
        groups = self.engine.natfrp_groups_data()
        self.assertEqual(groups["tunnel_type"], "http")
        self.assertEqual(groups["items"][0]["domains"], ["blog.example.com"])

    def test_natfrp_regroups_when_domains_cross_group_boundary(self) -> None:
        first = create_mapping(
            self.db, name="A", domains="d.example.com", lucky_enabled=0, natfrp_enabled=1
        )
        second = create_mapping(
            self.db, name="B", domains="a.example.com", lucky_enabled=0, natfrp_enabled=1
        )
        third = create_mapping(
            self.db, name="C", domains="e.example.com", lucky_enabled=0, natfrp_enabled=1
        )
        self.engine.sync_all()
        self.assertEqual(len(self.natfrp.tunnels), 1)
        original = self.natfrp.tunnels[0]
        self.assertEqual(original["remote"], "a.example.com,d.example.com,e.example.com")

        create_mapping(
            self.db, name="D", domains="b.example.com", lucky_enabled=0, natfrp_enabled=1
        )
        outcome = self.engine.sync_all()
        self.assertEqual(outcome["natfrp"]["ok"], True)
        self.assertEqual(outcome["natfrp"]["tunnel_count"], 2)
        self.assertEqual(outcome["natfrp"]["domain_count"], 4)
        self.assertEqual(outcome["summary"]["success"], 4)

        by_id = {str(tunnel["id"]): tunnel for tunnel in self.natfrp.tunnels}
        self.assertEqual(set(by_id), {"9002", "9003"})
        self.assertEqual(
            by_id["9002"]["remote"],
            "a.example.com,b.example.com,d.example.com",
        )
        self.assertEqual(by_id["9003"]["remote"], "e.example.com")
        groups = self.engine.natfrp_groups_data()["items"]
        self.assertEqual(
            [(group["slot"], group["tunnel_id"], group["domains"]) for group in groups],
            [
                (1, "9002", ["a.example.com", "b.example.com", "d.example.com"]),
                (2, "9003", ["e.example.com"]),
            ],
        )
        # natfrp 的 /tunnel/edit 不能改绑定的域名，因此旧隧道删除后重建；
        # 账号里最终只保留目标分组对应的两条隧道。
        self.assertEqual(
            sorted(t["remote"] for t in self.natfrp.tunnels),
            [
                "a.example.com,b.example.com,d.example.com",
                "e.example.com",
            ],
        )
        self.assertEqual(first["id"], 1)
        self.assertEqual(second["id"], 2)
        self.assertEqual(third["id"], 3)

    def test_natfrp_adopts_eligible_existing_tunnel(self) -> None:
        self.natfrp.tunnels.append(
            {
                "id": "77",
                "name": "manual",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": "443",
                "remote": "blog.example.com",
                "note": "manual",
            }
        )
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertFalse(any(call[0] == "create_tunnel" for call in self.natfrp.calls))
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.assertEqual(self.natfrp.tunnels[0]["id"], "77")
        self.assertEqual(self.natfrp.tunnels[0]["name"], "manual")
        self.assertEqual(self.natfrp.tunnels[0]["remote"], "blog.example.com")
        self.assertEqual(self.natfrp.tunnels[0]["note"], "natfrp-lucky lfgrp_01")
        stored = self.engine.natfrp_groups_data()["items"][0]
        self.assertEqual(stored["tunnel_id"], "77")
        self.assertEqual(stored["name"], "manual")
        self.assertIn("纳管 1", outcome["natfrp"]["message"])

    def test_natfrp_migrates_reusable_tunnel_and_keeps_its_name(self) -> None:
        self.natfrp.tunnels.append(
            {
                "id": "77",
                "name": "legacy",
                "type": "https",
                "node": "2",
                "local_ip": "127.0.0.1",
                "local_port": "443",
                "remote": "blog.example.com",
                "note": "manual",
            }
        )
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        tunnel = self.natfrp.tunnels[0]
        self.assertEqual(tunnel["id"], "77")
        self.assertEqual(tunnel["name"], "legacy")
        self.assertEqual(tunnel["node"], "1")
        self.assertEqual(tunnel["note"], "natfrp-lucky lfgrp_01")
        names = [name for name, _ in self.natfrp.calls]
        self.assertNotIn("create_tunnel", names)
        self.assertNotIn("delete_tunnel", names)
        self.assertIn("migrate_tunnel", names)
        self.assertIn("edit_tunnel", names)
        stored = self.engine.natfrp_groups_data()["items"][0]
        self.assertEqual(stored["name"], "legacy")
        self.assertEqual(stored["node"], "1")
        self.assertIn("更新 1", outcome["natfrp"]["message"])
        self.assertIn("纳管 1", outcome["natfrp"]["message"])

    def test_natfrp_new_group_avoids_existing_tunnel_name(self) -> None:
        self.natfrp.tunnels.append(
            {
                "id": "77",
                "name": "lfgrp_01",
                "type": "https",
                "node": "1",
                "local_ip": "127.0.0.1",
                "local_port": "443",
                "remote": "z.example.com",
                "note": "manual",
            }
        )
        create_mapping(
            self.db,
            name="A",
            domains=["a.example.com", "b.example.com", "c.example.com"],
            lucky_enabled=0,
            natfrp_enabled=1,
        )
        create_mapping(
            self.db, name="Z", domains="z.example.com", lucky_enabled=0, natfrp_enabled=1
        )
        outcome = self.engine.sync_all()
        self.assertTrue(outcome["natfrp"]["ok"])
        created = next(call for call in self.natfrp.calls if call[0] == "create_tunnel")
        self.assertEqual(created[1]["name"], "lfgrp_01-2")
        by_name = {tunnel["name"]: tunnel for tunnel in self.natfrp.tunnels}
        self.assertEqual(set(by_name), {"lfgrp_01", "lfgrp_01-2"})
        self.assertEqual(
            by_name["lfgrp_01-2"]["remote"],
            "a.example.com,b.example.com,c.example.com",
        )
        self.assertEqual(by_name["lfgrp_01"]["remote"], "z.example.com")
        groups = self.engine.natfrp_groups_data()["items"]
        self.assertEqual(
            [(group["slot"], group["name"], group["tunnel_id"]) for group in groups],
            [
                (1, "lfgrp_01-2", "9001"),
                (2, "lfgrp_01", "77"),
            ],
        )
        self.assertEqual(self.engine.natfrp_groups_data()["plan"][0]["name"], "lfgrp_01")

    def test_natfrp_prechecks_quota_before_creating(self) -> None:
        self.natfrp.tunnel_limit = 0
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertFalse(outcome["natfrp"]["ok"])
        self.assertIn("将超出上限", outcome["natfrp"]["message"])
        self.assertIn("未做任何修改", outcome["natfrp"]["message"])
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual(self.engine.natfrp_groups_data()["items"], [])
        self.assertEqual(
            [name for name, _ in self.natfrp.calls],
            ["list_tunnels", "user_info"],
        )

    def test_natfrp_refuses_new_tunnel_when_node_disallows_it(self) -> None:
        self.natfrp.allow_new = False
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertIn("不允许新建隧道", outcome["natfrp"]["message"])
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual([name for name, _ in self.natfrp.calls], ["list_tunnels"])

    def test_natfrp_readback_failure_keeps_existing_groups(self) -> None:
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        first = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(first["sync"]["status"], "success")
        self.natfrp.tunnels[0]["local_port"] = "9999"
        self.natfrp.only_note_edit = True
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertFalse(outcome["natfrp"]["ok"])
        self.assertIn("校验失败", outcome["natfrp"]["message"])
        self.assertEqual(self.natfrp.tunnels[0]["local_port"], "9999")
        groups = self.engine.natfrp_groups_data()["items"]
        self.assertEqual([(group["tunnel_id"], group["domains"]) for group in groups], [("9001", ["blog.example.com"])])

    def test_natfrp_refuses_conflicting_foreign_tunnel_without_mutation(self) -> None:
        self.natfrp.tunnels.append(
            {
                "id": "88",
                "name": "foreign",
                "type": "https",
                "node": "1",
                "local_ip": "10.0.0.9",
                "local_port": "443",
                "remote": "blog.example.com",
                "note": "manual",
            }
        )
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertFalse(outcome["natfrp"]["ok"])
        self.assertIn("冲突", outcome["natfrp"]["message"])
        self.assertIn("未做任何修改", outcome["natfrp"]["message"])
        self.assertIn("foreign", outcome["natfrp"]["message"])
        self.assertEqual(outcome["mapping"]["last_sync_status"], "error")
        self.assertEqual(
            [name for name, _ in self.natfrp.calls],
            ["list_tunnels"],
        )
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.assertEqual(self.engine.natfrp_groups_data()["items"], [])

    def test_natfrp_group_is_deleted_when_last_domain_is_removed(self) -> None:
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        self.engine.sync_mapping(mapping["id"])
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.db.update_mapping(mapping["id"], {"enabled": 0})
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertEqual(outcome["natfrp"]["ok"], True)
        self.assertIn("删除 1", outcome["natfrp"]["message"])
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual(self.engine.natfrp_groups_data()["items"], [])
        self.assertIn(("delete_tunnel", "9001"), self.natfrp.calls)
        self.assertEqual(self.natfrp.calls[-1], ("list_tunnels", {}))

    def test_group_delete_failure_keeps_state_for_retry(self) -> None:
        mapping = create_mapping(self.db, lucky_enabled=0, natfrp_enabled=1)
        self.engine.sync_mapping(mapping["id"])
        self.db.update_mapping(mapping["id"], {"enabled": 0})
        self.natfrp.fail_delete = True
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertEqual(outcome["natfrp"]["ok"], False)
        self.assertIn("删除多余隧道", outcome["natfrp"]["message"])
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.assertEqual(len(self.engine.natfrp_groups_data()["items"]), 1)
        self.assertEqual(outcome["mapping"]["last_sync_status"], "error")

        self.natfrp.fail_delete = False
        retried = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(retried["sync"]["status"], "success")
        self.assertEqual(self.natfrp.tunnels, [])
        self.assertEqual(self.engine.natfrp_groups_data()["items"], [])

    def test_ddns_updates_existing_cname_and_creates_missing_record(self) -> None:
        self.lucky.ddns_tasks["task-1"] = {
            "TaskKey": "task-1",
            "Name": "Aliyun",
            "Enable": True,
            "Records": [
                ddns_record(
                    "blog.example.com",
                    key="record-blog",
                    content="old.example.com",
                ),
                ddns_record(
                    "a.example.com",
                    key="record-a",
                    record_type="A",
                    content="192.0.2.1",
                ),
            ],
        }
        mapping = create_mapping(
            self.db,
            domains=["blog.example.com", "new.example.com"],
            natfrp_enabled=1,
        )
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertEqual(outcome["ddns"]["ok"], True)
        self.assertEqual(outcome["ddns"]["action"], "updated")
        self.assertIn("新增 1", outcome["ddns"]["message"])
        self.assertIn("修改 1", outcome["ddns"]["message"])
        self.assertIn("并已触发同步", outcome["ddns"]["message"])
        self.assertEqual(self.db.get_settings()["lucky_ddns_task_key"], "task-1")
        self.assertEqual(
            [name for name, _ in self.lucky.ddns_calls],
            ["list_ddns_tasks", "get_ddns_task", "save_ddns_task", "trigger_ddns_sync"],
        )
        records = self.lucky.ddns_tasks["task-1"]["Records"]
        by_domain = {
            item["SyncRecordData"]["fullDomainName"]: item["SyncRecordData"]
            for item in records
        }
        self.assertEqual(by_domain["blog.example.com"]["CNAMEContent"], "cn.example")
        self.assertEqual(by_domain["blog.example.com"]["type"], "CNAME")
        self.assertEqual(by_domain["new.example.com"]["CNAMEContent"], "cn.example")
        self.assertEqual(by_domain["new.example.com"]["DomainName"], "example.com")
        self.assertEqual(by_domain["new.example.com"]["SubDomainName"], "new")
        self.assertEqual(by_domain["new.example.com"]["remark"], "natfrp-lucky")
        self.assertEqual(by_domain["a.example.com"]["CNAMEContent"], "192.0.2.1")
        self.assertEqual(len(records), 3)
        logs = self.db.list_logs()
        self.assertEqual({log["mapping_name"] for log in logs}, {"博客", "自动分组", "动态域名"})

    def test_list_ddns_tasks_uses_summary_fields(self) -> None:
        self.lucky.ddns_tasks["task-1"] = {
            "TaskKey": "task-1",
            "TaskName": "Aliyun",
            "Enable": True,
            "Records": [
                {"Type": "CNAME", "DomainName": "example.com", "SubDomain": "blog"},
                {"Type": "A", "DomainName": "example.com", "SubDomain": "www"},
            ],
        }
        self.assertEqual(
            self.engine.list_lucky_ddns_tasks(),
            [
                {
                    "task_key": "task-1",
                    "name": "Aliyun",
                    "enabled": True,
                    "record_count": 2,
                    "cname_count": 1,
                }
            ],
        )

    def test_ddns_multiple_tasks_require_explicit_selection(self) -> None:
        self.lucky.ddns_tasks["task-1"] = {
            "TaskKey": "task-1",
            "Name": "Aliyun",
            "Enable": True,
            "Records": [],
        }
        self.lucky.ddns_tasks["task-2"] = {
            "TaskKey": "task-2",
            "Name": "DNSPod",
            "Enable": True,
            "Records": [],
        }
        mapping = create_mapping(self.db, natfrp_enabled=1)
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "partial")
        self.assertEqual(outcome["natfrp"]["ok"], True)
        self.assertEqual(outcome["ddns"]["ok"], False)
        self.assertIn("多个 DDNS 任务", outcome["ddns"]["message"])
        self.assertEqual(outcome["mapping"]["lucky_route_key"][:6], "route-")
        self.assertEqual(outcome["mapping"]["last_sync_status"], "partial")
        self.assertEqual(len(self.natfrp.tunnels), 1)

    def test_partial_failure_is_reported_and_can_be_retried(self) -> None:
        mapping = create_mapping(self.db, natfrp_enabled=1)
        self.lucky.fail_apply = True
        outcome = self.engine.sync_mapping(mapping["id"])
        sync = outcome["sync"]
        self.assertEqual(sync["status"], "partial")
        self.assertFalse(sync["ok"])
        providers = sync["providers"]
        self.assertEqual([item["ok"] for item in providers], [False, True, True])
        self.assertEqual([item["provider"] for item in providers], ["lucky", "natfrp", "lucky"])
        self.assertEqual(providers[2]["action"], "skipped")
        self.assertEqual(outcome["mapping"]["lucky_route_key"], "")
        self.assertEqual(outcome["mapping"]["natfrp_tunnel_id"], "")
        self.assertEqual(outcome["mapping"]["last_sync_status"], "partial")

        logs = self.db.list_logs()
        self.assertEqual(len(logs), 2)
        by_name = {log["mapping_name"]: log for log in logs}
        self.assertFalse(by_name["博客"]["ok"])
        self.assertIn("模拟 Lucky 写入失败", by_name["博客"]["message"])
        self.assertTrue(by_name["自动分组"]["ok"])
        self.assertEqual(len(self.natfrp.tunnels), 1)

        self.lucky.fail_apply = False
        retried = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(retried["sync"]["status"], "success")
        self.assertEqual(len(self.natfrp.tunnels), 1)
        self.assertEqual(retried["mapping"]["lucky_route_key"][:6], "route-")
        self.assertIn("无变化", retried["natfrp"]["message"])

    def test_both_providers_failing_sets_error_status(self) -> None:
        mapping = create_mapping(self.db, natfrp_enabled=1)
        self.lucky.fail_apply = True

        def failing_list_native():
            raise NatfrpError("模拟 natfrp 列表失败")

        self.natfrp.list_tunnels = failing_list_native  # type: ignore[method-assign]
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "error")
        self.assertEqual(outcome["sync"]["succeeded"], 0)
        self.assertEqual(len(outcome["sync"]["providers"]), 2)
        self.assertEqual(outcome["mapping"]["last_sync_status"], "error")
        self.assertIn("模拟 natfrp 列表失败", outcome["natfrp"]["message"])

    def test_nothing_enabled_is_success_without_provider_calls(self) -> None:
        mapping = create_mapping(
            self.db, lucky_enabled=0, natfrp_enabled=0
        )
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertEqual(outcome["sync"]["attempted"], 0)
        self.assertIn("未启用任何同步项", outcome["sync"]["message"])
        self.assertEqual(self.lucky.calls, [])
        self.assertEqual(self.natfrp.calls, [])

    def test_sync_unknown_mapping_raises(self) -> None:
        with self.assertRaises(LookupError):
            self.engine.sync_mapping(9999)

    def test_sync_all_summarizes_and_groups_all_domains(self) -> None:
        create_mapping(self.db, natfrp_enabled=1)
        create_mapping(
            self.db, name="nas", domains="nas.example.com", natfrp_enabled=1
        )
        result = self.engine.sync_all()
        self.assertEqual(result["summary"]["total"], 2)
        self.assertEqual(result["summary"]["success"], 2)
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(result["natfrp"]["tunnel_count"], 1)
        self.assertEqual(result["natfrp"]["domain_count"], 2)
        self.assertEqual(
            self.natfrp.tunnels[0]["remote"],
            "blog.example.com,nas.example.com",
        )
        self.assertTrue(result["natfrp"]["ok"])
        self.assertEqual(
            [item["status"] for item in result["results"]], ["success", "success"]
        )

    def test_connectivity_wrappers_report_failure(self) -> None:
        self.assertTrue(self.engine.test_lucky()["ok"])
        self.assertTrue(self.engine.test_natfrp()["ok"])
        self.assertIsNone(self.engine.test_lucky().get("error"))
        self.lucky.test_connection = lambda: (_ for _ in ()).throw(LuckyError("down"))  # type: ignore[method-assign]
        failed = self.engine.test_lucky()
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["provider"], "lucky")
        self.assertEqual(failed["message"], "down")

    def test_lucky_login_token_is_cached_across_connections(self) -> None:
        from unittest.mock import patch

        from natfrp_lucky.lucky_client import LuckyClient
        from tests.test_clients import FakeResponse

        self.db.update_settings(
            {"lucky_base_url": "http://lucky.local:16601", "lucky_admin_token": ""}
        )
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs["headers"].get("Lucky-Admin-Token")))
            if url.endswith("/api/login/challenge"):
                return FakeResponse({"msg": "not found"}, status=404)
            if url.endswith("/api/login"):
                return FakeResponse({"ret": 0, "token": "fresh-session-token"})
            return FakeResponse({"ret": 0, "data": []})

        engine = SyncEngine(
            self.db,
            lucky_factory=lambda settings: LuckyClient(
                settings["lucky_base_url"],
                settings["lucky_account"],
                settings["lucky_password"],
                settings["lucky_twofa_code"],
                token=settings["lucky_admin_token"],
            ),
            natfrp_factory=lambda settings: self.natfrp,
        )
        with patch(
            "natfrp_lucky.lucky_client.requests.request", side_effect=fake_request
        ):
            first = engine.test_lucky()
            second = engine.test_lucky()

        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(self.db.get_settings()["lucky_admin_token"], "fresh-session-token")
        login_calls = [call for call in calls if call[1].endswith("/api/login")]
        self.assertEqual(len(login_calls), 1)
        self.assertEqual(
            calls[-1],
            ("GET", "http://lucky.local:16601/api/webservice/rules", "fresh-session-token"),
        )


if __name__ == "__main__":
    unittest.main()
