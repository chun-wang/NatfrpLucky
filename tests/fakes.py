"""In-memory provider doubles used by the test suite."""

from __future__ import annotations

import copy
from typing import Any

from natfrp_lucky.lucky_client import (
    LuckyError,
    _route_domains,
    _route_key_of,
    _route_matches_domain,
)
from natfrp_lucky.natfrp_client import NatfrpError
from natfrp_lucky.natfrp_service import NatfrpServiceError


class FakeLuckyClient:
    def __init__(self) -> None:
        self.listeners: list[dict[str, Any]] = [
            {
                "RuleKey": "rule-https",
                "RuleName": "HTTPS 入口",
                "Enable": True,
                "EnableTLS": True,
                "ListenPort": 443,
                "ProxyList": [],
            },
            {
                "RuleKey": "rule-http",
                "RuleName": "HTTP 入口",
                "Enable": True,
                "EnableTLS": False,
                "ListenPort": 80,
                "ProxyList": [],
            },
        ]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.ddns_calls: list[tuple[str, Any]] = []
        self.ddns_tasks: dict[str, dict[str, Any]] = {}
        self.fail_apply = False
        self.fail_remove = False
        self.fail_ddns_save = False
        self._route_seq = 0

    def test_connection(self) -> dict[str, Any]:
        return {"ok": True, "message": f"Lucky 连接成功，共发现 {len(self.listeners)} 个规则"}

    def list_listeners(self) -> list[dict[str, Any]]:
        return [
            {
                "rule_key": rule["RuleKey"],
                "name": rule["RuleName"],
                "listen_port": rule["ListenPort"],
                "tls": rule["EnableTLS"],
                "enabled": rule["Enable"],
                "route_count": len(rule["ProxyList"]),
            }
            for rule in self.listeners
        ]

    def list_reverse_proxy_routes(
        self,
        preferred_rule_key: str = "",
        preferred_port: str = "",
        existing_rule_key: str = "",
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "list_reverse_proxy_routes",
                {
                    "preferred_rule_key": preferred_rule_key,
                    "preferred_port": preferred_port,
                    "existing_rule_key": existing_rule_key,
                },
            )
        )
        rule = self._pick_rule(preferred_rule_key, preferred_port, existing_rule_key)
        return {
            "rule_key": rule["RuleKey"],
            "listener_name": rule["RuleName"],
            "listen_port": rule["ListenPort"],
            "tls": rule["EnableTLS"],
            "routes": copy.deepcopy(rule["ProxyList"]),
        }

    def _pick_rule(
        self, preferred_rule_key: str, preferred_port: str, existing_rule_key: str
    ) -> dict[str, Any]:
        enabled = [rule for rule in self.listeners if rule["Enable"]]
        if preferred_rule_key:
            for rule in enabled:
                if rule["RuleKey"] == preferred_rule_key:
                    return rule
            raise LuckyError(f"未找到已启用的 Lucky 监听器「{preferred_rule_key}」")
        if preferred_port:
            for rule in enabled:
                if rule["ListenPort"] == int(preferred_port):
                    return rule
            raise LuckyError(f"未找到监听端口为 {preferred_port} 的已启用 Lucky 监听器")
        if existing_rule_key:
            for rule in enabled:
                if rule["RuleKey"] == existing_rule_key:
                    return rule
        if not enabled:
            raise LuckyError("Lucky 中没有可用的 Web 服务监听器")
        for rule in enabled:
            if rule["EnableTLS"] and rule["ListenPort"] == 443:
                return rule
        return enabled[0]

    def apply_route(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("apply_route", dict(kwargs)))
        if self.fail_apply:
            raise LuckyError("模拟 Lucky 写入失败")
        rule = self._pick_rule(
            kwargs.get("preferred_rule_key", ""),
            kwargs.get("preferred_port", ""),
            kwargs.get("existing_rule_key", ""),
        )
        routes = rule["ProxyList"]
        existing_route_key = kwargs.get("existing_route_key", "")
        domains = kwargs["domains"]
        match = None
        for route in routes:
            if existing_route_key and _route_key_of(route) == existing_route_key:
                match = route
                break
        if match is None:
            for route in routes:
                if _route_matches_domain(route, domains):
                    match = route
                    break
        action = "updated"
        if match is None:
            self._route_seq += 1
            match = {
                "Key": f"route-{self._route_seq}",
                "Enable": True,
                "WebServiceType": "reverseproxy",
                "Domains": [],
                "Locations": [],
            }
            routes.append(match)
            action = "created"
        match["Enable"] = True
        match["WebServiceType"] = "reverseproxy"
        match["Domains"] = list(domains)
        match["Locations"] = [kwargs["proxy_target"]]
        match["Remark"] = kwargs["name"]
        match.pop("ProxyPass", None)
        return {
            "action": action,
            "rule_key": rule["RuleKey"],
            "route_key": _route_key_of(match),
            "listener_name": rule["RuleName"],
            "listen_port": rule["ListenPort"],
            "message": f"Lucky 路由已{'创建' if action == 'created' else '更新'}",
        }

    def remove_route(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("remove_route", dict(kwargs)))
        if self.fail_remove:
            raise LuckyError("模拟 Lucky 删除失败")
        existing_rule_key = kwargs.get("existing_rule_key", "")
        existing_route_key = kwargs.get("existing_route_key", "")
        rule = None
        if existing_rule_key:
            for candidate in self.listeners:
                if candidate["RuleKey"] == existing_rule_key:
                    rule = candidate
                    break
        if rule is None:
            rule = next((r for r in self.listeners if r["Enable"]), None)
        if rule is None:
            return {
                "action": "noop",
                "rule_key": "",
                "route_key": "",
                "message": "未找到可用的 Lucky 监听器，无需删除路由",
            }
        kept = []
        removed = False
        for route in rule["ProxyList"]:
            if not removed and (
                (existing_route_key and _route_key_of(route) == existing_route_key)
                or (
                    not existing_route_key
                    and _route_matches_domain(route, kwargs["domains"])
                )
            ):
                removed = True
                continue
            kept.append(route)
        rule["ProxyList"] = kept
        return {
            "action": "deleted" if removed else "noop",
            "rule_key": rule["RuleKey"] if removed else "",
            "route_key": "",
            "message": "Lucky 路由已删除" if removed else "Lucky 中未找到对应路由，无需删除",
        }

    def list_ddns_tasks(self) -> list[dict[str, Any]]:
        self.ddns_calls.append(("list_ddns_tasks", {}))
        return copy.deepcopy(list(self.ddns_tasks.values()))

    def get_ddns_task(self, task_key: str) -> dict[str, Any]:
        self.ddns_calls.append(("get_ddns_task", str(task_key)))
        task = self.ddns_tasks.get(str(task_key))
        if task is None:
            raise LuckyError(f"Lucky DDNS 任务不存在：{task_key}")
        return copy.deepcopy(task)

    def save_ddns_task(self, task_key: str, task: dict[str, Any]) -> Any:
        self.ddns_calls.append(("save_ddns_task", copy.deepcopy(task)))
        if self.fail_ddns_save:
            raise LuckyError("模拟 Lucky DDNS 保存失败")
        self.ddns_tasks[str(task_key)] = copy.deepcopy(task)
        return {"ret": 0, "msg": "ok"}

    def trigger_ddns_sync(self, task_key: str) -> Any:
        self.ddns_calls.append(("trigger_ddns_sync", str(task_key)))
        return {"ret": 0, "msg": "ok"}


class FakeNatfrpClient:
    EDITABLE_FIELDS = ("note", "local_ip", "local_port", "extra")

    def __init__(self) -> None:
        self.tunnels: list[dict[str, Any]] = []
        self.calls: list[tuple[str, Any]] = []
        self.fail_delete = False
        self.fail_edit = False
        self.fail_migrate = False
        self.only_note_edit = False
        self.tunnel_limit: int | None = 10
        self.allow_new = True
        self._next_id = 9001

    def test_connection(self) -> dict[str, Any]:
        return {"ok": True, "message": "natfrp 连接成功，当前用户：tester", "user": "tester"}

    def list_nodes(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "1",
                "name": "华东节点",
                "host": "cn.example",
                "flags": 0,
                "offline": False,
                "allow_new": self.allow_new,
            },
            {
                "id": "2",
                "name": "离线节点",
                "host": "off.example",
                "flags": 512,
                "offline": True,
                "allow_new": self.allow_new,
            },
        ]

    def user_info(self) -> dict[str, Any]:
        self.calls.append(("user_info", {}))
        return {"tunnels": self.tunnel_limit} if self.tunnel_limit is not None else {}

    def list_tunnels(self) -> list[dict[str, Any]]:
        self.calls.append(("list_tunnels", {}))
        return copy.deepcopy(self.tunnels)

    def create_tunnel(self, fields: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("create_tunnel", dict(fields)))
        if self.tunnel_limit is not None and len(self.tunnels) >= self.tunnel_limit:
            raise NatfrpError("模拟隧道数量已达上限")
        tunnel = {
            "id": str(self._next_id),
            "name": fields["name"],
            "type": fields["type"],
            "node": fields["node"],
            "local_ip": fields["local_ip"],
            "local_port": str(fields["local_port"]),
            "remote": fields.get("remote") or f"remote-{self._next_id}.example:10000",
            "note": fields.get("note", ""),
        }
        self._next_id += 1
        self.tunnels.append(tunnel)
        return copy.deepcopy(tunnel)

    def edit_tunnel(self, tunnel_id: str, fields: dict[str, Any]) -> Any:
        self.calls.append(("edit_tunnel", {"id": str(tunnel_id), **fields}))
        unsupported = set(fields) - set(self.EDITABLE_FIELDS)
        if unsupported:
            raise NatfrpError(
                f"natfrp /tunnel/edit 不支持字段：{', '.join(sorted(unsupported))}"
            )
        if self.fail_edit:
            raise NatfrpError("模拟 natfrp 编辑失败")
        for tunnel in self.tunnels:
            if str(tunnel["id"]) == str(tunnel_id):
                if self.only_note_edit:
                    allowed = {"note"}
                else:
                    allowed = set(self.EDITABLE_FIELDS)
                for key, value in fields.items():
                    if key in allowed:
                        tunnel[key] = str(value)
                return {"code": 200, "data": copy.deepcopy(tunnel)}
        raise NatfrpError(f"natfrp 隧道不存在：{tunnel_id}")

    def migrate_tunnel(self, tunnel_id: str, node: str) -> Any:
        self.calls.append(("migrate_tunnel", {"id": str(tunnel_id), "node": node}))
        if self.fail_migrate:
            raise NatfrpError("模拟 natfrp 迁移失败")
        for tunnel in self.tunnels:
            if str(tunnel["id"]) == str(tunnel_id):
                tunnel["node"] = str(node)
                return None
        raise NatfrpError(f"natfrp 隧道不存在：{tunnel_id}")

    def delete_tunnel(self, tunnel_id: str) -> Any:
        self.calls.append(("delete_tunnel", str(tunnel_id)))
        if self.fail_delete:
            raise NatfrpError("模拟 natfrp 删除失败")
        before = len(self.tunnels)
        self.tunnels = [t for t in self.tunnels if str(t["id"]) != str(tunnel_id)]
        return {"code": 200, "deleted": before - len(self.tunnels)}


class FakeNatfrpService:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(settings or {})
        self.container = (
            self.settings.get("natfrp_service_container") or "natfrp-service"
        )
        self.calls: list[dict[str, Any]] = []
        self.test_calls = 0
        self.fail_test = False
        self.fail_apply = False
        self.changed = True
        self.restarted: bool | None = None

    def test_connection(self) -> dict[str, Any]:
        self.test_calls += 1
        if self.fail_test:
            raise NatfrpServiceError("模拟启动器测试失败")
        return {
            "ok": True,
            "message": f"连接成功：容器 {self.container} 状态 running",
            "container": self.container,
            "container_status": "running",
            "auto_start_count": 3,
        }

    def apply(
        self,
        managed_tunnel_ids,
        account_tunnel_ids,
        *,
        restart_requested: bool = False,
    ) -> dict[str, Any]:
        managed = [int(str(item)) for item in managed_tunnel_ids]
        accounts = {str(item) for item in account_tunnel_ids if str(item)}
        self.calls.append(
            {
                "managed": managed,
                "accounts": accounts,
                "restart_requested": restart_requested,
            }
        )
        if self.fail_apply:
            raise NatfrpServiceError("模拟启动器更新失败")
        restarted = (
            bool(restart_requested) if self.restarted is None else self.restarted
        )
        return {
            "changed": self.changed,
            "restarted": restarted,
            "added": managed if self.changed else [],
            "removed": [],
            "auto_start_tunnels": managed,
            "container": self.container,
            "config_path": self.settings.get(
                "natfrp_service_config_path", "/config/natfrp/config.json"
            ),
        }
