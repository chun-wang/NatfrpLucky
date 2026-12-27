from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from natfrp_lucky.db import Database
from natfrp_lucky.natfrp_service import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_CONTAINER,
    NatfrpServiceError,
    NatfrpServiceManager,
    merge_auto_start_tunnels,
    normalize_auto_start_tunnels,
)
from natfrp_lucky.sync import SyncEngine
from tests.fakes import FakeLuckyClient, FakeNatfrpClient, FakeNatfrpService


class ScriptedRunner:
    """A subprocess.run double for the container's local docker CLI."""

    def __init__(
        self,
        *,
        status: str = "running",
        fail: set[str] | None = None,
    ) -> None:
        self.status = status
        self.fail = set(fail or ())
        self.calls: list[dict[str, Any]] = []
        self.restarts = 0
        self.inspections = 0

    def _result(
        self,
        argv: list[str],
        code: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    def __call__(
        self,
        argv: list[str],
        *,
        input: bytes | None = None,
        capture_output: bool = True,
        timeout: int | None = None,
        check: bool = False,
    ) -> subprocess.CompletedProcess:
        self.calls.append({"argv": list(argv), "input": input})
        if argv[0] != "docker":
            return self._result(argv, 2, stderr="unexpected command")
        action = argv[1]
        if action == "inspect":
            self.inspections += 1
            if "inspect" in self.fail:
                return self._result(argv, 1, stderr="inspect failed")
            return self._result(argv, 0, self.status)
        if action == "restart":
            if "restart" in self.fail:
                return self._result(argv, 1, stderr="restart failed")
            self.restarts += 1
            return self._result(argv)
        return self._result(argv, 2, stderr="unexpected docker command")


class NatfrpServiceHelperTests(unittest.TestCase):
    def test_merge_preserves_valid_unmanaged_and_drops_stale_entries(self) -> None:
        outcome = merge_auto_start_tunnels(
            [111, 999, 111], ["222", 333], {"111", "222", "333"}
        )
        self.assertEqual(outcome["value"], [111, 222, 333])
        self.assertTrue(outcome["changed"])
        self.assertEqual(outcome["added"], [222, 333])
        self.assertEqual(outcome["removed"], [999])

    def test_merge_is_stable_when_already_in_sync(self) -> None:
        outcome = merge_auto_start_tunnels(
            [111, 222], ["222"], {"111", "222"}
        )
        self.assertEqual(outcome["value"], [111, 222])
        self.assertFalse(outcome["changed"])
        self.assertEqual(outcome["added"], [])
        self.assertEqual(outcome["removed"], [])

    def test_merge_rejects_managed_tunnel_missing_from_account(self) -> None:
        with self.assertRaisesRegex(NatfrpServiceError, "不在当前 natfrp 账号"):
            merge_auto_start_tunnels([], ["222"], {"111"})
        with self.assertRaisesRegex(NatfrpServiceError, "托管隧道 ID 无效"):
            merge_auto_start_tunnels([], ["not-an-id"], {"111"})

    def test_normalize_auto_start_tunnels_validates_shape(self) -> None:
        self.assertEqual(normalize_auto_start_tunnels(None), [])
        self.assertEqual(normalize_auto_start_tunnels(["1", 2, 2]), [1, 2])
        with self.assertRaisesRegex(NatfrpServiceError, "整数数组"):
            normalize_auto_start_tunnels({"id": 1})
        with self.assertRaisesRegex(NatfrpServiceError, "整数数组"):
            normalize_auto_start_tunnels([True])
        with self.assertRaisesRegex(NatfrpServiceError, "整数数组"):
            normalize_auto_start_tunnels(["abc"])
        with self.assertRaisesRegex(NatfrpServiceError, "无效隧道 ID"):
            normalize_auto_start_tunnels([0])


class NatfrpServiceManagerTests(unittest.TestCase):
    def test_manager_updates_mounted_config_and_restarts_only_when_needed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {"auto_start_tunnels": [111, 999], "keep_me": True},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            runner = ScriptedRunner(status="running")
            manager = NatfrpServiceManager(
                {
                    "natfrp_service_container": "natfrp-service",
                    "natfrp_service_config_path": str(config_path),
                },
                runner=runner,
            )

            tested = manager.test_connection()
            self.assertTrue(tested["ok"])
            self.assertEqual(tested["container_status"], "running")
            self.assertEqual(tested["auto_start_count"], 2)
            self.assertEqual(runner.restarts, 0)
            self.assertEqual(runner.inspections, 1)
            self.assertEqual(
                runner.calls[0]["argv"],
                ["docker", "inspect", "--format", "{{.State.Status}}", "natfrp-service"],
            )

            first = manager.apply(["222", 333], {"111", "222", "333"})
            self.assertTrue(first["changed"])
            self.assertTrue(first["restarted"])
            self.assertEqual(first["added"], [222, 333])
            self.assertEqual(first["removed"], [999])
            self.assertEqual(first["auto_start_tunnels"], [111, 222, 333])
            self.assertEqual(runner.restarts, 1)
            self.assertEqual(
                runner.calls[-1]["argv"], ["docker", "restart", "natfrp-service"]
            )
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["auto_start_tunnels"], [111, 222, 333])
            self.assertTrue(config["keep_me"])

            calls_before_noop = len(runner.calls)
            second = manager.apply(["222", 333], {"111", "222", "333"})
            self.assertFalse(second["changed"])
            self.assertFalse(second["restarted"])
            self.assertEqual(len(runner.calls), calls_before_noop)

            restarted = manager.apply(
                ["222", 333], {"111", "222", "333"}, restart_requested=True
            )
            self.assertFalse(restarted["changed"])
            self.assertTrue(restarted["restarted"])
            self.assertEqual(runner.restarts, 2)

    def test_manager_can_create_missing_auto_start_list(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            runner = ScriptedRunner()
            manager = NatfrpServiceManager(
                {
                    "natfrp_service_container": "natfrp-service",
                    "natfrp_service_config_path": str(config_path),
                },
                runner=runner,
            )
            outcome = manager.apply(["42"], {"42"})
            self.assertTrue(outcome["changed"])
            self.assertEqual(outcome["added"], [42])
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8"))[
                    "auto_start_tunnels"
                ],
                [42],
            )

    def test_defaults_and_validation(self) -> None:
        defaults = NatfrpServiceManager({})
        self.assertEqual(defaults.container, DEFAULT_CONTAINER)
        self.assertEqual(defaults.config_path, DEFAULT_CONFIG_PATH)
        self.assertEqual(defaults.container, "natfrp-service")
        self.assertEqual(defaults.config_path, "/config/natfrp/config.json")

        # SSH-era keys are ignored; the integration is always mounted-Docker.
        ignored = NatfrpServiceManager(
            {
                "natfrp_service_transport": "ssh",
                "natfrp_service_ssh_host": "192.0.2.10",
                "natfrp_service_config_path": "/config/natfrp/config.json",
            }
        )
        self.assertEqual(ignored.container, "natfrp-service")
        self.assertEqual(ignored.config_path, "/config/natfrp/config.json")

        with self.assertRaisesRegex(NatfrpServiceError, "Docker 容器名"):
            NatfrpServiceManager({"natfrp_service_container": "bad name"})
        with self.assertRaisesRegex(NatfrpServiceError, "绝对路径"):
            NatfrpServiceManager(
                {"natfrp_service_config_path": "relative/config.json"}
            )

    def test_configuration_and_command_failures_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("[]", encoding="utf-8")
            manager = NatfrpServiceManager(
                {"natfrp_service_config_path": str(config_path)},
                runner=ScriptedRunner(),
            )
            with self.assertRaisesRegex(NatfrpServiceError, "顶层必须是 JSON 对象"):
                manager.test_connection()

            missing = NatfrpServiceManager(
                {"natfrp_service_config_path": str(Path(temp_dir) / "missing.json")},
                runner=ScriptedRunner(),
            )
            with self.assertRaisesRegex(NatfrpServiceError, "读取 config.json 失败"):
                missing.test_connection()

            config_path.write_text("{}", encoding="utf-8")
            failing_restart = NatfrpServiceManager(
                {"natfrp_service_config_path": str(config_path)},
                runner=ScriptedRunner(fail={"restart"}),
            )
            with self.assertRaisesRegex(NatfrpServiceError, "重启 Docker 容器"):
                failing_restart.apply(["1"], {"1"})

            config_path.write_text("{}", encoding="utf-8")
            failing_inspect = NatfrpServiceManager(
                {"natfrp_service_config_path": str(config_path)},
                runner=ScriptedRunner(fail={"inspect"}),
            )
            with self.assertRaisesRegex(NatfrpServiceError, "检查 Docker 容器"):
                failing_inspect.test_connection()


class ServiceSyncIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.db_path = tempfile.mkstemp(prefix="natfrp-service-test-", suffix=".db")
        os.close(fd)
        self.db = Database(self.db_path)
        self.lucky = FakeLuckyClient()
        self.natfrp = FakeNatfrpClient()
        self.service = FakeNatfrpService()

        def service_factory(settings):
            self.service.settings = dict(settings)
            self.service.container = (
                settings.get("natfrp_service_container") or "natfrp-service"
            )
            return self.service

        self.engine = SyncEngine(
            self.db,
            lucky_factory=lambda settings: self.lucky,
            natfrp_factory=lambda settings: self.natfrp,
            natfrp_service_factory=service_factory,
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
                "natfrp_service_enabled": "1",
                "natfrp_service_config_path": "/config/natfrp/config.json",
            }
        )

    def tearDown(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def _create_mapping(self) -> dict[str, Any]:
        return self.db.create_mapping(
            {
                "name": "博客",
                "domains": "a.example.com\nb.example.com",
                "local_ip": "10.0.0.2",
                "local_port": 8080,
                "enabled": 1,
                "lucky_enabled": 1,
                "natfrp_enabled": 1,
            }
        )

    def test_successful_sync_applies_config_and_restarts_container(self) -> None:
        mapping = self._create_mapping()
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertEqual(outcome["sync"]["status"], "success")
        self.assertTrue(outcome["natfrp"]["ok"])
        self.assertTrue(outcome["service"]["ok"])
        self.assertIn("已更新自动启动项", outcome["service"]["message"])
        self.assertIn("已重启容器 natfrp-service", outcome["service"]["message"])
        self.assertTrue(
            any(
                item["provider"] == "natfrp-service"
                for item in outcome["sync"]["providers"]
            )
        )
        call = self.service.calls[-1]
        self.assertEqual(call["managed"], [9001])
        self.assertEqual(call["accounts"], {"9001"})
        self.assertTrue(call["restart_requested"])
        self.assertEqual(self.db.get_settings()["natfrp_service_pending"], "0")
        logs = self.db.list_logs()
        self.assertTrue(
            any(
                log["provider"] == "natfrp-service"
                and "已重启容器 natfrp-service" in log["message"]
                for log in logs
            )
        )

    def test_failed_service_update_is_retried_on_next_sync(self) -> None:
        mapping = self._create_mapping()
        self.service.fail_apply = True
        first = self.engine.sync_mapping(mapping["id"])
        self.assertFalse(first["service"]["ok"])
        self.assertIn("模拟启动器更新失败", first["service"]["message"])
        self.assertEqual(first["sync"]["status"], "partial")
        self.assertTrue(first["natfrp"]["ok"])
        self.assertEqual(self.db.get_settings()["natfrp_service_pending"], "1")
        self.assertTrue(
            any(
                log["provider"] == "natfrp-service" and not log["ok"]
                for log in self.db.list_logs()
            )
        )

        self.service.fail_apply = False
        second = self.engine.sync_mapping(mapping["id"])
        self.assertTrue(second["natfrp"]["ok"])
        self.assertEqual(second["natfrp"]["action"], "noop")
        self.assertTrue(second["service"]["ok"])
        self.assertTrue(self.service.calls[-1]["restart_requested"])
        self.assertEqual(self.db.get_settings()["natfrp_service_pending"], "0")
        self.assertEqual(second["sync"]["status"], "success")

    def test_pending_service_request_retries_without_active_tunnels(self) -> None:
        self.service.changed = False
        self.db.update_settings({"natfrp_service_pending": "1"})
        outcome = self.engine.sync_all()
        self.assertIsNone(outcome["natfrp"])
        self.assertIsNone(outcome["ddns"])
        self.assertTrue(outcome["service"]["ok"])
        self.assertTrue(self.service.calls[-1]["restart_requested"])
        self.assertEqual(self.service.calls[-1]["managed"], [])
        self.assertEqual(self.db.get_settings()["natfrp_service_pending"], "0")

    def test_disabled_service_does_not_call_launcher(self) -> None:
        self.db.update_settings({"natfrp_service_enabled": "0"})
        mapping = self._create_mapping()
        outcome = self.engine.sync_mapping(mapping["id"])
        self.assertIsNone(outcome["service"])
        self.assertEqual(self.service.calls, [])
        self.assertTrue(outcome["natfrp"]["ok"])


if __name__ == "__main__":
    unittest.main()
