"""Synchronization engine: applies mapping records to Lucky and natfrp.

natfrp HTTP/HTTPS tunnels can bind at most three domains.  All domains from
enabled mappings with ``natfrp_enabled`` are therefore sorted in Python string
order and grouped into threes; each group is one HTTP or HTTPS tunnel whose local
target is this machine's Lucky listener.  The CNAME target for every managed domain is
the chosen natfrp node's host (the "frp domain"), maintained in a Lucky DDNS
task.
"""

from __future__ import annotations

import copy
import re
import threading
from typing import Any, Callable
from urllib.parse import urlsplit

from .db import Database, utc_now
from .lucky_client import (
    LuckyClient,
    LuckyError,
    _get_ci,
    _route_domains,
    _route_is_modern,
    _route_key_of,
    _route_locations,
)
from .natfrp_client import NatfrpClient, NatfrpError
from .natfrp_service import NatfrpServiceManager
from .validation import (
    ValidationError,
    build_proxy_target,
    normalize_domain,
    normalize_ip,
    normalize_lucky_target,
)

LuckyFactory = Callable[[dict[str, str]], LuckyClient]
NatfrpFactory = Callable[[dict[str, str]], NatfrpClient]
NatfrpServiceFactory = Callable[[dict[str, str]], NatfrpServiceManager]

NATFRP_GROUP_PREFIX = "lfgrp_"
NATFRP_GROUP_SIZE = 3
LOCAL_TUNNEL_IPS = {"127.0.0.1", "localhost", "::1"}


# --------------------------------------------------------------------- helpers
def _clean_domain(value: Any) -> str:
    return str(value or "").strip().rstrip(".").lower()


def _tunnel_domains(tunnel: dict[str, Any]) -> list[str]:
    raw = tunnel.get("remote")
    if isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw]
    else:
        parts = re.split(r"[\s,，]+", str(raw or "")) if raw is not None else []
    return sorted({_clean_domain(part) for part in parts if _clean_domain(part)})


def _tunnel_order(tunnel_id: str) -> tuple[int, Any]:
    return (0, int(tunnel_id)) if str(tunnel_id).isdigit() else (1, str(tunnel_id))


def _is_lucky_local_tunnel(tunnel: dict[str, Any], local_port: int) -> bool:
    if str(tunnel.get("type") or "").strip().lower() not in ("http", "https"):
        return False
    if str(tunnel.get("local_ip") or "").strip().lower() not in LOCAL_TUNNEL_IPS:
        return False
    try:
        return int(str(tunnel.get("local_port") or "").strip()) == int(local_port)
    except (TypeError, ValueError):
        return False


def _tunnel_matches_spec(
    tunnel: dict[str, Any], spec: dict[str, str], domains: list[str]
) -> bool:
    """Check the parts of a tunnel that the natfrp API and sync can guarantee.

    Tunnel names are immutable in the natfrp API, so the configured group name is
    not part of the comparison.  Node is compared here as the final verification
    target; moving an existing tunnel uses /tunnel/migrate.
    """
    if set(_tunnel_domains(tunnel)) != set(domains):
        return False
    for key in ("node", "local_ip", "local_port"):
        if str(tunnel.get(key, "")) != str(spec.get(key, "")):
            return False
    return str(tunnel.get("type") or "").strip().lower() == str(spec.get("type", "")).lower()


def _tunnel_can_reuse_group(
    tunnel: dict[str, Any], domains: list[str], tunnel_type: str
) -> bool:
    """An owned tunnel can be kept only if its immutable shape already matches."""
    if set(_tunnel_domains(tunnel)) != set(domains):
        return False
    return str(tunnel.get("type") or "").strip().lower() == tunnel_type.lower()


def natfrp_group_name(slot: int) -> str:
    return f"{NATFRP_GROUP_PREFIX}{int(slot):02d}"


def plan_natfrp_groups(mappings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the deterministic three-domain natfrp tunnel plan.

    Domains are de-duplicated and sorted by Python string order.  Disabled
    mappings (or mappings with natfrp disabled) do not contribute.
    """
    domains: set[str] = set()
    for mapping in mappings:
        if not (mapping.get("enabled") and mapping.get("natfrp_enabled")):
            continue
        for domain in mapping.get("domains") or []:
            cleaned = _clean_domain(domain)
            if cleaned:
                domains.add(cleaned)
    ordered = sorted(domains)
    groups: list[dict[str, Any]] = []
    for index in range(0, len(ordered), NATFRP_GROUP_SIZE):
        chunk = ordered[index : index + NATFRP_GROUP_SIZE]
        slot = index // NATFRP_GROUP_SIZE + 1
        groups.append(
            {
                "slot": slot,
                "name": natfrp_group_name(slot),
                "domains": chunk,
                "remote": ",".join(chunk),
            }
        )
    return groups


def _bool_value(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "off", "no", "")
    return bool(value)


def _import_route_error(route: dict[str, Any]) -> str:
    if _route_is_modern(route):
        service_type = str(_get_ci(route, "WebServiceType") or "").strip().lower()
        if service_type and service_type not in (
            "reverseproxy",
            "reverse_proxy",
            "reverse-proxy",
        ):
            return f"不是反向代理路由（{service_type}）"
    return ""


def _import_route_targets(route: dict[str, Any]) -> list[str]:
    if _route_is_modern(route):
        targets = _route_locations(route)
        if not targets:
            legacy = _get_ci(route, "ProxyPass")
            if legacy is not None and str(legacy).strip():
                targets = [str(legacy).strip()]
        return targets
    value = _get_ci(route, "ProxyPass")
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    if value is not None and str(value).strip():
        return [str(value).strip()]
    return []


def _natfrp_binding_for_mapping(
    mapping: dict[str, Any], tunnel_by_domain: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], list[str]] | None:
    """Derive legacy natfrp association fields for a mapping from local tunnels."""
    matches: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for raw_domain in mapping.get("domains") or []:
        domain = _clean_domain(raw_domain)
        if not domain or domain in seen:
            continue
        tunnel = tunnel_by_domain.get(domain)
        if tunnel is None:
            continue
        seen.add(domain)
        matches.append((domain, tunnel))
    if not matches:
        return None

    tunnels: dict[str, dict[str, Any]] = {}
    for _, tunnel in matches:
        tunnel_id = str(tunnel.get("tunnel_id") or tunnel.get("id") or "")
        if tunnel_id:
            tunnels[tunnel_id] = tunnel
    updates: dict[str, Any] = {"natfrp_enabled": 1}
    if len(tunnels) == 1:
        tunnel_id, tunnel = next(iter(tunnels.items()))
        updates.update(
            {
                "natfrp_tunnel_id": tunnel_id,
                "natfrp_name": str(tunnel.get("name") or ""),
                "natfrp_node": str(tunnel.get("node") or ""),
                "natfrp_type": str(tunnel.get("type") or ""),
                "natfrp_remote": ",".join(domain for domain, _ in matches),
                "natfrp_remote_actual": str(
                    tunnel.get("remote") or tunnel.get("remote_actual") or ""
                ),
            }
        )
    else:
        # A legacy mapping row can only reference one tunnel.
        for key in (
            "natfrp_tunnel_id",
            "natfrp_name",
            "natfrp_node",
            "natfrp_type",
            "natfrp_remote",
            "natfrp_remote_actual",
        ):
            updates[key] = ""
    return updates, [domain for domain, _ in matches]


def _import_target_address(target: str) -> tuple[str, int]:
    """Derive (local_ip, local_port) from the raw Lucky upstream string."""
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("上游目标为空")
    candidate = raw if "://" in raw else "//" + raw
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        raise ValueError("无法解析上游地址") from exc
    if not host:
        raise ValueError("无法解析上游地址")
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80
    if not 1 <= int(port) <= 65535:
        raise ValueError("上游端口超出范围")
    try:
        local_ip = normalize_ip(host)
    except ValidationError:
        # Hostnames and Lucky template variables stay in lucky_target; use a
        # harmless placeholder for the editable ip:port pair.
        local_ip = "127.0.0.1"
    return local_ip, int(port)


def _record_data(record: Any) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    data = record.get("SyncRecordData")
    return data if isinstance(data, dict) else None


def _record_type(record: Any) -> str:
    data = _record_data(record)
    # /api/ddnstasklist returns display records with Type directly, while
    # /api/ddns/task/{key} returns records wrapped in SyncRecordData.
    source = data if data is not None else (record if isinstance(record, dict) else {})
    return str(source.get("type") or source.get("Type") or "").upper()


def _record_full_domain(record: Any) -> str:
    data = _record_data(record)
    if not data:
        return ""
    full = _clean_domain(data.get("fullDomainName") or data.get("FullDomainName") or "")
    if full:
        return full
    zone = _clean_domain(data.get("DomainName") or "")
    sub = _clean_domain(data.get("SubDomainName") or "")
    if zone and sub == "@":
        return zone
    if zone and sub:
        return f"{sub}.{zone}"
    return ""


def _record_zones(records: list[Any]) -> list[str]:
    zones: set[str] = set()
    for record in records:
        data = _record_data(record)
        if not data:
            continue
        zone = _clean_domain(data.get("DomainName") or "")
        if zone:
            zones.add(zone)
    return sorted(zones, key=len, reverse=True)


def _pick_zone(domain: str, zones: list[str]) -> str:
    for zone in zones:
        if domain == zone or domain.endswith("." + zone):
            return zone
    return ""


def default_lucky_factory(settings: dict[str, str]) -> LuckyClient:
    return LuckyClient(
        settings.get("lucky_base_url", ""),
        settings.get("lucky_account", ""),
        settings.get("lucky_password", ""),
        settings.get("lucky_twofa_code", ""),
        token=settings.get("lucky_admin_token", ""),
    )


def default_natfrp_factory(settings: dict[str, str]) -> NatfrpClient:
    return NatfrpClient(
        settings.get("natfrp_token", ""),
        settings.get("natfrp_base_url", "https://api.natfrp.com/v4"),
    )


def default_natfrp_service_factory(settings: dict[str, str]) -> NatfrpServiceManager:
    return NatfrpServiceManager(settings)


def _service_enabled(settings: dict[str, str]) -> bool:
    return str(settings.get("natfrp_service_enabled", "")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


class SyncEngine:
    def __init__(
        self,
        db: Database,
        lucky_factory: LuckyFactory | None = None,
        natfrp_factory: NatfrpFactory | None = None,
        natfrp_service_factory: NatfrpServiceFactory | None = None,
    ):
        self.db = db
        self.lucky_factory = lucky_factory or default_lucky_factory
        self.natfrp_factory = natfrp_factory or default_natfrp_factory
        self.natfrp_service_factory = (
            natfrp_service_factory or default_natfrp_service_factory
        )
        # Flask's threaded server can receive overlapping sync requests. Serialize
        # remote mutations so two syncs cannot create duplicate routes/tunnels.
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ helpers
    def _log(
        self,
        mapping: dict[str, Any],
        provider: str,
        action: str,
        ok: bool,
        message: str,
    ) -> None:
        self.db.add_log(
            mapping_id=mapping.get("id"),
            mapping_name=mapping.get("name", ""),
            provider=provider,
            action=action,
            ok=ok,
            message=message,
        )

    def _log_global(self, provider: str, action: str, ok: bool, message: str) -> None:
        self.db.add_log(
            mapping_id=None,
            mapping_name={
                "natfrp": "自动分组",
                "natfrp-service": "启动器容器",
            }.get(provider, "动态域名"),
            provider=provider,
            action=action,
            ok=ok,
            message=message,
        )

    def _state_update(self, mapping_id: int, **fields: Any) -> None:
        self.db.update_sync_fields(mapping_id, fields)

    def _lucky_client(self, settings: dict[str, str]) -> Any:
        client = self.lucky_factory(settings)
        if isinstance(client, LuckyClient):
            # Reuse Lucky's login token between syncs and persist refreshed tokens.
            client.on_token = self._remember_lucky_token
        return client

    def _remember_lucky_token(self, token: str) -> None:
        self.db.update_settings({"lucky_admin_token": token})

    # ----------------------------------------------------------- connectivity QA
    def test_lucky(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        try:
            result = self._lucky_client(settings).test_connection()
            return {"provider": "lucky", **result}
        except Exception as exc:  # noqa: BLE001 - returned to the UI
            return {"provider": "lucky", "ok": False, "message": str(exc)}

    def test_natfrp(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        try:
            result = self.natfrp_factory(settings).test_connection()
            return {"provider": "natfrp", **result}
        except Exception as exc:  # noqa: BLE001
            return {"provider": "natfrp", "ok": False, "message": str(exc)}

    def test_natfrp_service(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        try:
            result = self.natfrp_service_factory(settings).test_connection()
            return {"provider": "natfrp-service", **result}
        except Exception as exc:  # noqa: BLE001
            return {"provider": "natfrp-service", "ok": False, "message": str(exc)}

    def list_lucky_listeners(self) -> list[dict[str, Any]]:
        settings = self.db.get_settings()
        return self._lucky_client(settings).list_listeners()

    def list_natfrp_nodes(self) -> list[dict[str, Any]]:
        settings = self.db.get_settings()
        return self.natfrp_factory(settings).list_nodes()

    def list_lucky_ddns_tasks(self) -> list[dict[str, Any]]:
        settings = self.db.get_settings()
        raw_tasks = self._lucky_client(settings).list_ddns_tasks()
        items: list[dict[str, Any]] = []
        for task in raw_tasks:
            if not isinstance(task, dict):
                continue
            task_key = str(task.get("TaskKey") or task.get("taskKey") or "").strip()
            if not task_key:
                continue
            records = task.get("Records") if isinstance(task.get("Records"), list) else []
            raw_enabled = task.get("Enable", True)
            if isinstance(raw_enabled, str):
                enabled = raw_enabled.strip().lower() not in ("false", "0", "off", "no", "")
            else:
                enabled = bool(raw_enabled)
            items.append(
                {
                    "task_key": task_key,
                    "name": str(
                        task.get("TaskName")
                        or task.get("Name")
                        or task.get("name")
                        or ""
                    ),
                    "enabled": enabled,
                    "record_count": len(records),
                    "cname_count": sum(1 for record in records if _record_type(record) == "CNAME"),
                }
            )
        return items

    def natfrp_groups_data(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        return {
            "items": self.db.list_natfrp_groups(),
            "observed": self.db.list_natfrp_observed(),
            "plan": plan_natfrp_groups(self.db.list_mappings()),
            "node": settings.get("natfrp_tunnel_node", ""),
            "local_port": settings.get("lucky_listen_port", ""),
            "ddns_task_key": settings.get("lucky_ddns_task_key", ""),
            "tunnel_type": settings.get("natfrp_tunnel_type", "https") or "https",
        }

    def import_existing(self) -> dict[str, Any]:
        """Import existing Lucky routes and natfrp bindings into local mappings.

        Only read APIs are used against Lucky and natfrp.  Remote configuration
        changes happen later, when the user explicitly synchronizes.
        """
        with self._lock:
            settings = self.db.get_settings()
            if not (settings.get("lucky_account") and settings.get("lucky_password")):
                raise ValidationError("请先在服务配置中填写并保存 Lucky 管理员账号和密码")
            if not settings.get("natfrp_token"):
                raise ValidationError("请先在服务配置中填写并保存 natfrp 访问密钥")

            lucky = self._lucky_client(settings)
            selected = lucky.list_reverse_proxy_routes(
                preferred_rule_key=settings.get("lucky_rule_key", ""),
                preferred_port=settings.get("lucky_listen_port", ""),
                existing_rule_key="",
            )
            routes = [
                route for route in selected.get("routes", []) if isinstance(route, dict)
            ]

            listen_port: int | None = None
            for candidate in (
                selected.get("listen_port"),
                settings.get("lucky_listen_port"),
            ):
                try:
                    candidate_port = int(str(candidate).strip())
                except (TypeError, ValueError):
                    continue
                if 1 <= candidate_port <= 65535:
                    listen_port = candidate_port
                    break

            natfrp = self.natfrp_factory(settings)
            tunnels = natfrp.list_tunnels()
            nodes = natfrp.list_nodes()
            node_hosts: dict[str, str] = {}
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                node_id = str(node.get("id") or "").strip()
                host = str(node.get("host") or "").strip().rstrip(".")
                if node_id and host:
                    node_hosts[node_id] = host

            natfrp_tunnels: list[dict[str, Any]] = []
            natfrp_domains: set[str] = set()
            if listen_port is not None:
                for tunnel in tunnels:
                    if not isinstance(tunnel, dict) or not _is_lucky_local_tunnel(
                        tunnel, listen_port
                    ):
                        continue
                    domains = _tunnel_domains(tunnel)
                    if not domains:
                        continue
                    node = str(tunnel.get("node") or "").strip()
                    natfrp_domains.update(domains)
                    natfrp_tunnels.append(
                        {
                            "id": str(tunnel.get("id") or ""),
                            "name": str(tunnel.get("name") or ""),
                            "node": node,
                            "type": str(tunnel.get("type") or ""),
                            "local_ip": str(tunnel.get("local_ip") or ""),
                            "local_port": str(tunnel.get("local_port") or ""),
                            "frp_domain": node_hosts.get(node, ""),
                            "remote": str(tunnel.get("remote") or ",".join(domains)),
                            "domains": domains,
                        }
                    )
            self.db.replace_natfrp_observed(natfrp_tunnels)

            existing_domains = {
                _clean_domain(domain)
                for mapping in self.db.list_mappings()
                for domain in (mapping.get("domains") or [])
                if _clean_domain(domain)
            }
            created: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []

            for index, route in enumerate(routes, start=1):
                route_key = _route_key_of(route)
                route_name = str(
                    _get_ci(route, "Remark") or _get_ci(route, "Name") or ""
                ).strip()

                def skip(reason: str, domains: list[str] | None = None) -> None:
                    skipped.append(
                        {
                            "source": "lucky",
                            "name": route_name or route_key or f"route-{index}",
                            "domains": domains or [],
                            "reason": reason,
                        }
                    )

                try:
                    route_domains: list[str] = []
                    for raw_domain in _route_domains(route):
                        domain = normalize_domain(raw_domain)
                        if domain not in route_domains:
                            route_domains.append(domain)
                except ValidationError as exc:
                    skip(f"域名无法解析：{exc}")
                    continue
                if not route_domains:
                    skip("没有可导入的域名")
                    continue

                route_error = _import_route_error(route)
                if route_error:
                    skip(route_error, route_domains)
                    continue

                duplicates = [
                    domain for domain in route_domains if domain in existing_domains
                ]
                if duplicates:
                    skip(f"本地已存在域名：{', '.join(duplicates)}", route_domains)
                    continue

                targets = _import_route_targets(route)
                if len(targets) != 1:
                    skip(
                        f"上游目标数量为 {len(targets)}，仅支持单目标路由",
                        route_domains,
                    )
                    continue
                try:
                    raw_target = normalize_lucky_target(targets[0])
                except ValidationError as exc:
                    skip(str(exc), route_domains)
                    continue
                try:
                    local_ip, local_port = _import_target_address(raw_target)
                except ValueError as exc:
                    skip(f"{exc}（{raw_target}）", route_domains)
                    continue

                route_active = _bool_value(_get_ci(route, "Enable", True), default=True)
                has_wildcard = any(
                    domain.startswith("*.") for domain in route_domains
                )
                natfrp_enabled = bool(
                    not has_wildcard
                    and any(domain in natfrp_domains for domain in route_domains)
                )
                if route_active:
                    enabled = 1
                    lucky_enabled = 1
                    lucky_rule_key = str(selected.get("rule_key") or "")
                    lucky_route_key = route_key
                elif natfrp_enabled:
                    # Disabled in Lucky but still public through natfrp: keep it
                    # active for natfrp grouping without recreating the Lucky route.
                    enabled = 1
                    lucky_enabled = 0
                    lucky_rule_key = ""
                    lucky_route_key = ""
                else:
                    enabled = 0
                    lucky_enabled = 1
                    lucky_rule_key = ""
                    lucky_route_key = ""

                name = (route_name or route_domains[0])[:80]
                mapping = self.db.create_mapping(
                    {
                        "name": name,
                        "domains": "\n".join(route_domains),
                        "local_ip": local_ip,
                        "local_port": local_port,
                        "lucky_target": raw_target,
                        "enabled": enabled,
                        "lucky_enabled": lucky_enabled,
                        "natfrp_enabled": int(natfrp_enabled),
                        "lucky_rule_key": lucky_rule_key,
                        "lucky_route_key": lucky_route_key,
                    }
                )
                existing_domains.update(route_domains)
                created.append(mapping)

            # Match every local mapping (including existing ones that were
            # skipped while importing Lucky routes) against the local natfrp
            # tunnels.  This makes an import idempotently backfill natfrp data
            # that was previously not represented in the local database.
            tunnel_by_domain = {
                _clean_domain(domain): tunnel
                for tunnel in natfrp_tunnels
                for domain in (tunnel.get("domains") or [])
                if _clean_domain(domain)
                and str(tunnel.get("id") or "").strip()
            }
            matched_mapping_count = 0
            matched_mappings: list[int] = []
            matched_domains: set[str] = set()
            for mapping in self.db.list_mappings():
                binding = _natfrp_binding_for_mapping(mapping, tunnel_by_domain)
                if binding is None:
                    continue
                updates, domain_matches = binding
                matched_mapping_count += 1
                matched_mappings.append(int(mapping["id"]))
                matched_domains.update(domain_matches)
                changes: dict[str, Any] = {}
                for key, value in updates.items():
                    current = mapping.get(key)
                    if key == "natfrp_enabled":
                        if bool(current) != bool(value):
                            changes[key] = value
                    elif str(current or "") != str(value or ""):
                        changes[key] = value
                if changes:
                    self.db.update_mapping(int(mapping["id"]), changes)

            # Return created rows with the natfrp association fields applied.
            created = [self.db.get_mapping(int(item["id"])) or item for item in created]
            managed_natfrp = {
                _clean_domain(domain)
                for mapping in self.db.list_mappings()
                if mapping.get("enabled") and mapping.get("natfrp_enabled")
                for domain in (mapping.get("domains") or [])
                if _clean_domain(domain)
            }
            unmanaged = sorted(natfrp_domains - managed_natfrp)
            warnings: list[str] = []
            if listen_port is None:
                warnings.append("无法确定 Lucky 监听端口，未识别关联的 natfrp 隧道")
            if unmanaged:
                preview = "、".join(unmanaged[:8])
                suffix = " 等" if len(unmanaged) > 8 else ""
                warnings.append(
                    f"natfrp 中有 {len(unmanaged)} 个域名未纳入启用的映射：{preview}{suffix}"
                )
            if not created and not skipped:
                warnings.append("Lucky 当前监听器下没有发现可导入的路由")

            message = (
                f"从 Lucky 导入 {len(created)} 条映射，跳过 {len(skipped)} 条；"
                f"发现 natfrp {len(natfrp_tunnels)} 条隧道、{len(natfrp_domains)} 个域名，"
                f"匹配本地映射 {matched_mapping_count} 条"
            )
            self.db.add_log(
                mapping_id=None,
                mapping_name="平台导入",
                provider="import",
                action="import",
                ok=True,
                message=message,
            )
            return {
                "created": created,
                "created_count": len(created),
                "skipped": skipped,
                "warnings": warnings,
                "lucky": {
                    "rule_key": str(selected.get("rule_key") or ""),
                    "listener_name": str(selected.get("listener_name") or ""),
                    "listen_port": selected.get("listen_port"),
                    "route_count": len(routes),
                },
                "natfrp": {
                    "local_port": listen_port,
                    "tunnel_count": len(natfrp_tunnels),
                    "tunnels": natfrp_tunnels,
                    "domain_count": len(natfrp_domains),
                    "domains": sorted(natfrp_domains),
                    "unmanaged_domains": unmanaged,
                    "matched_mapping_count": matched_mapping_count,
                    "matched_mapping_ids": matched_mappings,
                    "matched_domains": sorted(matched_domains),
                },
            }

    # ------------------------------------------------------------------ sync ops
    def sync_mapping(self, mapping_id: int) -> dict[str, Any]:
        with self._lock:
            mapping = self.db.get_mapping(mapping_id)
            if mapping is None:
                raise LookupError("映射不存在")
            lucky_result = self._sync_lucky(mapping)
            pool = self._sync_pool()
            result = self._finish_mapping_sync(mapping, lucky_result, pool)
            fresh = self.db.get_mapping(mapping_id)
            return {
                "mapping": fresh,
                "sync": result,
                "natfrp": pool.get("natfrp"),
                "ddns": pool.get("ddns"),
                "service": pool.get("service"),
            }

    def sync_all(self) -> dict[str, Any]:
        with self._lock:
            mappings = sorted(self.db.list_mappings(), key=lambda item: item["id"])
            lucky_results: dict[int, dict[str, Any] | None] = {}
            for mapping in mappings:
                lucky_results[mapping["id"]] = self._sync_lucky(mapping)
            pool = self._sync_pool()
            results: list[dict[str, Any]] = []
            counts = {"success": 0, "partial": 0, "error": 0}
            for mapping in mappings:
                sync = self._finish_mapping_sync(mapping, lucky_results[mapping["id"]], pool)
                fresh = self.db.get_mapping(mapping["id"]) or mapping
                counts[sync["status"]] = counts.get(sync["status"], 0) + 1
                results.append(
                    {
                        "id": mapping["id"],
                        "name": mapping["name"],
                        "status": sync["status"],
                        "ok": sync["ok"],
                        "message": sync["message"],
                        "providers": sync["providers"],
                        "mapping": fresh,
                    }
                )
            return {
                "summary": {"total": len(results), **counts},
                "results": results,
                "natfrp": pool.get("natfrp"),
                "ddns": pool.get("ddns"),
                "service": pool.get("service"),
            }

    def _finish_mapping_sync(
        self,
        mapping: dict[str, Any],
        lucky_result: dict[str, Any] | None,
        pool: dict[str, dict[str, Any] | None],
    ) -> dict[str, Any]:
        attempted: list[dict[str, Any]] = []
        if lucky_result:
            attempted.append(lucky_result)
        if mapping.get("natfrp_enabled"):
            for key in ("natfrp", "service", "ddns"):
                item = pool.get(key)
                if item:
                    attempted.append(item)
        succeeded = sum(1 for item in attempted if item["ok"])

        if not attempted:
            status = "success"
            message = "未启用任何同步项，无需更新"
        elif succeeded == len(attempted):
            status = "success"
            message = "；".join(item["message"] for item in attempted)
        elif succeeded > 0:
            status = "partial"
            message = "；".join(
                f"{'成功' if item['ok'] else '失败'}：{item['message']}" for item in attempted
            )
        else:
            status = "error"
            message = "；".join(item["message"] for item in attempted)

        self._state_update(
            mapping["id"],
            last_sync_at=utc_now(),
            last_sync_status=status,
            last_sync_message=message[:1000],
        )
        return {
            "mapping_id": mapping["id"],
            "status": status,
            "ok": status == "success",
            "message": message,
            "attempted": len(attempted),
            "succeeded": succeeded,
            "providers": attempted,
        }

    # --------------------------------------------------------------------- lucky
    def _sync_lucky(self, mapping: dict[str, Any]) -> dict[str, Any] | None:
        active = bool(mapping["enabled"]) and bool(mapping["lucky_enabled"])
        has_route = bool(mapping["lucky_route_key"])
        should_remove = not active and has_route
        if not active and not should_remove:
            return None

        settings = self.db.get_settings()
        client = self._lucky_client(settings)
        try:
            if active:
                target = mapping.get("lucky_target") or build_proxy_target(
                    mapping["local_ip"], mapping["local_port"]
                )
                result = client.apply_route(
                    name=mapping["name"],
                    domains=mapping["domains"],
                    proxy_target=target,
                    preferred_rule_key=settings.get("lucky_rule_key", ""),
                    preferred_port=settings.get("lucky_listen_port", ""),
                    existing_rule_key=mapping["lucky_rule_key"],
                    existing_route_key=mapping["lucky_route_key"],
                )
                self._state_update(
                    mapping["id"],
                    lucky_rule_key=result.get("rule_key", ""),
                    lucky_route_key=result.get("route_key", ""),
                )
                action = result.get("action", "updated")
                message = result.get("message", "Lucky 路由已更新")
                if result.get("warning"):
                    message += f"（{result['warning']}）"
            else:
                result = client.remove_route(
                    domains=mapping["domains"],
                    preferred_rule_key=settings.get("lucky_rule_key", ""),
                    preferred_port=settings.get("lucky_listen_port", ""),
                    existing_rule_key=mapping["lucky_rule_key"],
                    existing_route_key=mapping["lucky_route_key"],
                )
                self._state_update(
                    mapping["id"],
                    lucky_rule_key="",
                    lucky_route_key="",
                )
                action = result.get("action", "deleted")
                message = result.get("message", "Lucky 路由已清理")
        except LuckyError as exc:
            message = str(exc)
            self._log(mapping, "lucky", "error", False, message)
            return {"provider": "lucky", "ok": False, "action": "error", "message": message}
        except Exception as exc:  # noqa: BLE001
            message = f"Lucky 同步异常：{exc}"
            self._log(mapping, "lucky", "error", False, message)
            return {"provider": "lucky", "ok": False, "action": "error", "message": message}

        self._log(mapping, "lucky", action, True, message)
        return {"provider": "lucky", "ok": True, "action": action, "message": message}

    # ------------------------------------------------------------- natfrp groups
    def _store_group_row(
        self,
        record_by_tunnel: dict[str, dict[str, Any]],
        slot: int,
        *,
        tunnel_id: str,
        name: str,
        node: str,
        frp_domain: str,
        remote: str,
        domains: list[str],
    ) -> None:
        old = record_by_tunnel.get(tunnel_id)
        if old and int(old.get("slot", 0)) != int(slot):
            self.db.delete_natfrp_group(int(old["slot"]))
        self.db.upsert_natfrp_group(
            slot,
            tunnel_id=tunnel_id,
            name=name,
            node=node,
            frp_domain=frp_domain,
            remote=remote,
            domains=list(domains),
        )
        record_by_tunnel[tunnel_id] = {
            "slot": int(slot),
            "tunnel_id": tunnel_id,
            "name": name,
            "node": node,
            "frp_domain": frp_domain,
            "remote": remote,
            "domains": list(domains),
        }

    def _sync_pool(self) -> dict[str, dict[str, Any] | None]:
        settings = self.db.get_settings()
        service_enabled = _service_enabled(settings)
        mappings = self.db.list_mappings()
        active = [m for m in mappings if m.get("enabled") and m.get("natfrp_enabled")]
        owned = self.db.list_natfrp_groups()
        if not active and not owned:
            service_result = (
                self._sync_natfrp_service(settings, [], False)
                if service_enabled
                else None
            )
            return {"natfrp": None, "ddns": None, "service": service_result}
        try:
            result, groups = self._reconcile_natfrp(mappings, active)
        except Exception as exc:  # noqa: BLE001 - returned to the UI
            message = (
                str(exc)
                if isinstance(exc, NatfrpError)
                else f"natfrp 分组同步异常：{exc}"
            )
            self._log_global("natfrp", "error", False, message)
            return {
                "natfrp": {
                    "provider": "natfrp",
                    "ok": False,
                    "action": "error",
                    "message": message,
                },
                "ddns": None,
                "service": None,
            }
        self._log_global("natfrp", result["action"], True, result["message"])
        # The managed natfrp state is now authoritative; the snapshot captured
        # by the previous platform import is stale.
        self.db.clear_natfrp_observed()

        service_result = None
        if service_enabled:
            natfrp_changed = result.get("action") != "noop"
            if natfrp_changed:
                # Persist the retry marker before touching the launcher.  If the
                # process crashes between the natfrp change and the restart, the
                # next sync still restarts the client.
                settings = self.db.update_settings({"natfrp_service_pending": "1"})
            service_result = self._sync_natfrp_service(
                settings, groups, natfrp_changed
            )

        ddns_result = self._sync_lucky_ddns(active, groups) if active else None
        return {
            "natfrp": result,
            "ddns": ddns_result,
            "service": service_result,
        }

    def _sync_natfrp_service(
        self,
        settings: dict[str, str],
        groups: list[dict[str, Any]],
        natfrp_changed: bool,
    ) -> dict[str, Any] | None:
        """Reconcile the natfrp launcher's auto_start list and restart if needed."""
        pending = str(settings.get("natfrp_service_pending") or "").strip() == "1"
        try:
            tunnels = self.natfrp_factory(settings).list_tunnels()
            account_ids = {
                str(tunnel.get("id"))
                for tunnel in tunnels
                if isinstance(tunnel, dict) and tunnel.get("id") is not None
            }
            managed_ids = [
                str(group.get("tunnel_id"))
                for group in sorted(
                    groups, key=lambda item: int(item.get("slot") or 0)
                )
                if group.get("tunnel_id") not in (None, "")
            ]
            manager = self.natfrp_service_factory(settings)
            outcome = manager.apply(
                managed_ids,
                account_ids,
                restart_requested=bool(natfrp_changed or pending),
            )
        except Exception as exc:  # noqa: BLE001 - returned to the UI and log
            message = f"natfrp 启动器同步失败：{exc}"
            self._log_global("natfrp-service", "error", False, message)
            self.db.update_settings({"natfrp_service_pending": "1"})
            return {
                "provider": "natfrp-service",
                "ok": False,
                "action": "error",
                "message": message,
            }

        self.db.update_settings({"natfrp_service_pending": "0"})
        if not outcome.get("changed") and not outcome.get("restarted"):
            return None

        parts: list[str] = []
        if outcome.get("changed"):
            parts.append(
                "已更新自动启动项"
                f"（新增 {len(outcome.get('added') or [])}，移除 {len(outcome.get('removed') or [])}）"
            )
        if outcome.get("restarted"):
            parts.append(f"已重启容器 {outcome.get('container') or manager.container}")
        message = "；".join(parts) or "启动器配置无变化"
        self._log_global("natfrp-service", "updated", True, message)
        return {
            "provider": "natfrp-service",
            "ok": True,
            "action": "updated",
            "message": message,
        }

    def _reconcile_natfrp(
        self,
        mappings: list[dict[str, Any]],
        active: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        settings = self.db.get_settings()
        tunnel_type = str(settings.get("natfrp_tunnel_type") or "https").strip().lower()
        if tunnel_type not in ("http", "https"):
            raise NatfrpError("natfrp 自动隧道类型仅支持 HTTP 或 HTTPS")
        desired = plan_natfrp_groups(mappings)
        desired_domain_set = {d for group in desired for d in group["domains"]}
        groups_by_slot = {group["slot"]: group for group in desired}

        local_port_text = str(settings.get("lucky_listen_port") or "").strip()
        if desired and not local_port_text:
            raise NatfrpError(
                "尚未配置 Lucky 监听端口（natfrp 隧道需要指向本机 Lucky 的 HTTP/HTTPS 监听端口），"
                "请先在服务配置中填写优先监听端口并保存"
            )
        try:
            local_port = int(local_port_text) if local_port_text else 0
        except ValueError:
            raise NatfrpError("Lucky 监听端口配置无效") from None

        client = self.natfrp_factory(settings)
        try:
            tunnels = client.list_tunnels()
        except NatfrpError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NatfrpError(f"无法读取 natfrp 隧道列表：{exc}") from exc
        by_id = {
            str(tunnel.get("id")): tunnel
            for tunnel in tunnels
            if isinstance(tunnel, dict) and tunnel.get("id") is not None
        }

        node_id = ""
        node_host = ""
        node_info: dict[str, Any] | None = None
        if desired:
            node_id = str(settings.get("natfrp_tunnel_node") or "").strip()
            if not node_id:
                raise NatfrpError(
                    "尚未配置 natfrp 自动隧道节点，请先在服务配置中选择节点并保存"
                )
            try:
                nodes = client.list_nodes()
            except NatfrpError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise NatfrpError(f"无法读取 natfrp 节点列表：{exc}") from exc
            node_info = next(
                (node for node in nodes if str(node.get("id")) == node_id), None
            )
            if node_info is None:
                raise NatfrpError(f"natfrp 节点 {node_id} 不存在，请重新选择节点")
            if node_info.get("offline"):
                raise NatfrpError(f"natfrp 节点 {node_id} 当前离线，无法用于自动隧道")
            node_host = _clean_domain(node_info.get("host") or "")
            if not node_host:
                raise NatfrpError(f"natfrp 节点 {node_id} 没有可用的 FRP 域名（host）")

        records = {int(item["slot"]): item for item in self.db.list_natfrp_groups()}
        for slot, record in list(records.items()):
            if str(record["tunnel_id"]) not in by_id:
                self.db.delete_natfrp_group(slot)
                records.pop(slot, None)
        owned_existing = {str(record["tunnel_id"]) for record in records.values()}

        adopted: list[str] = []
        conflicts: list[str] = []
        if desired:
            for tunnel in tunnels:
                if not isinstance(tunnel, dict) or tunnel.get("id") is None:
                    continue
                tunnel_id = str(tunnel["id"])
                if tunnel_id in owned_existing:
                    continue
                domains = _tunnel_domains(tunnel)
                if not domains:
                    continue
                overlap = [domain for domain in domains if domain in desired_domain_set]
                if not overlap:
                    continue
                eligible = _is_lucky_local_tunnel(tunnel, local_port) and all(
                    domain in desired_domain_set for domain in domains
                )
                if eligible:
                    adopted.append(tunnel_id)
                    owned_existing.add(tunnel_id)
                    continue
                tunnel_label = tunnel.get("name") or tunnel_id
                reasons: list[str] = []
                if not _is_lucky_local_tunnel(tunnel, local_port):
                    reasons.append(f"不是指向本机 Lucky 端口 {local_port} 的 HTTP/HTTPS 隧道")
                extra = [domain for domain in domains if domain not in desired_domain_set]
                if extra:
                    reasons.append(
                        f"还绑定了未纳入本次分组的域名 {', '.join(extra)}"
                    )
                suffix = f"，但{'；'.join(reasons)}" if reasons else ""
                conflicts.append(
                    f"{tunnel_label}（ID {tunnel_id}）占用了 {', '.join(overlap)}{suffix}"
                )
        if conflicts:
            raise NatfrpError(
                "natfrp 现有隧道与目标分组冲突，未做任何修改："
                + "；".join(conflicts)
                + "。请先调整/删除这些隧道，或把其全部域名纳入启用 natfrp 的映射。"
            )

        owned_ids = set(owned_existing)
        assigned: dict[int, str] = {}
        reused_ids: set[str] = set()
        # Only tunnels whose immutable fields (type + bound domains) already
        # match a target group can be kept.  The natfrp API cannot rename a
        # tunnel or change its bound domains, so any other managed tunnel is
        # deleted below and recreated for its target group.
        for group in desired:
            for tunnel_id in sorted(owned_ids, key=_tunnel_order):
                if tunnel_id in reused_ids:
                    continue
                tunnel = by_id.get(tunnel_id)
                if tunnel is None:
                    continue
                if _tunnel_can_reuse_group(tunnel, group["domains"], tunnel_type):
                    assigned[int(group["slot"])] = tunnel_id
                    reused_ids.add(tunnel_id)
                    break
        delete_ids = sorted(owned_ids - reused_ids, key=_tunnel_order)
        missing_groups = [group for group in desired if int(group["slot"]) not in assigned]

        if desired and missing_groups and node_info and node_info.get("allow_new") is False:
            raise NatfrpError(
                f"natfrp 节点 {node_id} 当前不允许新建隧道，无法完成目标分组"
            )

        if desired and missing_groups:
            limit: int | None = None
            try:
                info = client.user_info()
                raw_limit = info.get("tunnels") if isinstance(info, dict) else None
                limit = int(raw_limit) if raw_limit is not None else None
            except Exception:  # noqa: BLE001 - quota check is best effort
                limit = None
            projected = len(tunnels) - len(owned_ids) + len(desired)
            if limit is not None and projected > limit:
                raise NatfrpError(
                    f"natfrp 账号隧道数量将超出上限（当前 {len(tunnels)} 条，上限 {limit} 条，"
                    f"同步后需要 {projected} 条），未做任何修改"
                )

        counts = {"created": 0, "updated": 0, "deleted": 0, "adopted": len(adopted)}

        for tunnel_id in delete_ids:
            tunnel = by_id.get(tunnel_id, {})
            try:
                client.delete_tunnel(tunnel_id)
            except Exception as exc:  # noqa: BLE001
                raise NatfrpError(
                    f"删除多余隧道 {tunnel.get('name') or tunnel_id}（ID {tunnel_id}）失败：{exc}"
                ) from exc
            counts["deleted"] += 1

        remaining_names = {
            str(tunnel.get("name") or "")
            for tunnel_id, tunnel in by_id.items()
            if tunnel_id not in delete_ids
        }
        for group in desired:
            slot = int(group["slot"])
            tunnel_id = assigned.get(slot, "")
            note = f"natfrp-lucky {group['name']}"
            if tunnel_id:
                tunnel = by_id[tunnel_id]
                changed = False
                if str(tunnel.get("node") or "") != node_id:
                    try:
                        client.migrate_tunnel(tunnel_id, node_id)
                    except Exception as exc:  # noqa: BLE001
                        raise NatfrpError(
                            f"迁移隧道 {tunnel.get('name') or tunnel_id}（ID {tunnel_id}）"
                            f"到节点 {node_id} 失败：{exc}"
                        ) from exc
                    changed = True
                edit_fields: dict[str, str] = {}
                if str(tunnel.get("local_ip") or "") != "127.0.0.1":
                    edit_fields["local_ip"] = "127.0.0.1"
                if str(tunnel.get("local_port") or "") != str(local_port):
                    edit_fields["local_port"] = str(local_port)
                if str(tunnel.get("note") or "") != note:
                    edit_fields["note"] = note
                if edit_fields:
                    try:
                        client.edit_tunnel(tunnel_id, edit_fields)
                    except Exception as exc:  # noqa: BLE001
                        raise NatfrpError(
                            f"更新隧道 {tunnel.get('name') or tunnel_id}（ID {tunnel_id}）失败：{exc}"
                        ) from exc
                    changed = True
                if changed:
                    counts["updated"] += 1
            else:
                create_name = group["name"]
                if create_name in remaining_names:
                    suffix = 2
                    while f"{group['name']}-{suffix}" in remaining_names:
                        suffix += 1
                    create_name = f"{group['name']}-{suffix}"
                remaining_names.add(create_name)
                spec = {
                    "name": create_name,
                    "type": tunnel_type,
                    "node": node_id,
                    "local_ip": "127.0.0.1",
                    "local_port": str(local_port),
                    "remote": group["remote"],
                    "note": note,
                }
                try:
                    created = client.create_tunnel(spec)
                except Exception as exc:  # noqa: BLE001
                    raise NatfrpError(
                        f"创建隧道 {create_name}（绑定 {group['remote']}）失败：{exc}"
                    ) from exc
                tunnel_id = str(created.get("id") or "") if isinstance(created, dict) else ""
                if not tunnel_id:
                    raise NatfrpError(f"创建隧道 {create_name} 成功但未返回隧道 ID")
                counts["created"] += 1
                assigned[slot] = tunnel_id

        refreshed_by_id = by_id
        if delete_ids or desired:
            try:
                refreshed = client.list_tunnels()
            except Exception as exc:  # noqa: BLE001
                raise NatfrpError(f"读取 natfrp 隧道校验同步结果失败：{exc}") from exc
            refreshed_by_id = {
                str(tunnel.get("id")): tunnel
                for tunnel in refreshed
                if isinstance(tunnel, dict) and tunnel.get("id") is not None
            }
            problems: list[str] = []
            for tunnel_id in delete_ids:
                if tunnel_id in refreshed_by_id:
                    problems.append(f"旧隧道 {tunnel_id} 仍然存在")
            for group in desired:
                slot = int(group["slot"])
                tunnel_id = assigned.get(slot, "")
                if not tunnel_id or tunnel_id not in refreshed_by_id:
                    problems.append(f"{group['name']} 未找到对应隧道")
                    continue
                tunnel = refreshed_by_id[tunnel_id]
                spec_for_check = {
                    "name": str(tunnel.get("name") or group["name"]),
                    "type": tunnel_type,
                    "node": node_id,
                    "local_ip": "127.0.0.1",
                    "local_port": str(local_port),
                }
                if not _tunnel_matches_spec(tunnel, spec_for_check, group["domains"]):
                    problems.append(
                        f"{group['name']}（隧道 {tunnel.get('name') or tunnel_id} / ID {tunnel_id}）"
                        f"实际为 {', '.join(_tunnel_domains(tunnel)) or '无域名'}"
                        f" / type={tunnel.get('type')} / node={tunnel.get('node')}"
                    )
            if problems:
                raise NatfrpError(
                    "natfrp 隧道状态校验失败（同步结果未按预期生效）：" + "；".join(problems)
                )

        final_groups: list[dict[str, Any]] = []
        for group in desired:
            slot = int(group["slot"])
            tunnel_id = assigned[slot]
            tunnel = refreshed_by_id[tunnel_id]
            final_groups.append(
                {
                    "slot": slot,
                    "tunnel_id": tunnel_id,
                    "name": str(tunnel.get("name") or group["name"]),
                    "node": node_id,
                    "frp_domain": node_host,
                    "remote": group["remote"],
                    "domains": list(group["domains"]),
                }
            )
        self.db.replace_natfrp_groups(final_groups)

        domain_count = sum(len(group["domains"]) for group in desired)
        changes: list[str] = []
        if counts["created"]:
            changes.append(f"新建 {counts['created']}")
        if counts["updated"]:
            changes.append(f"更新 {counts['updated']}")
        if counts["deleted"]:
            changes.append(f"删除 {counts['deleted']}")
        if counts["adopted"]:
            changes.append(f"纳管 {counts['adopted']}")
        if desired:
            summary = f"{len(desired)} 条隧道 / {domain_count} 个域名"
            if changes:
                action = "updated"
                message = f"natfrp 分组已同步：{summary}（{'，'.join(changes)}）"
            else:
                action = "noop"
                message = f"natfrp 分组无变化：{summary}"
        else:
            if counts["deleted"]:
                action = "updated"
                message = f"natfrp 分组已清理：删除 {counts['deleted']} 条隧道"
            else:
                action = "noop"
                message = "natfrp 分组无变化：当前没有启用的 natfrp 域名"
        return (
            {
                "provider": "natfrp",
                "ok": True,
                "action": action,
                "message": message,
                "tunnel_count": len(desired),
                "domain_count": domain_count,
            },
            final_groups,
        )

    # --------------------------------------------------------------- Lucky DDNS
    def _sync_lucky_ddns(
        self,
        active: list[dict[str, Any]],
        groups: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        active_domains = sorted(
            {_clean_domain(domain) for mapping in active for domain in mapping.get("domains") or [] if _clean_domain(domain)}
        )
        if not active_domains:
            return None
        target_by_domain = {
            _clean_domain(domain): str(group.get("frp_domain") or "").strip().rstrip(".").lower()
            for group in groups
            for domain in group.get("domains") or []
        }
        settings = self.db.get_settings()
        task_key = str(settings.get("lucky_ddns_task_key") or "").strip()
        try:
            client = self._lucky_client(settings)
            if not task_key:
                raw_tasks = [
                    task for task in client.list_ddns_tasks() if isinstance(task, dict)
                ]
                if not raw_tasks:
                    message = "Lucky 中没有 DDNS 任务，已跳过 CNAME 更新"
                    return {
                        "provider": "lucky",
                        "ok": True,
                        "action": "skipped",
                        "message": message,
                    }
                if len(raw_tasks) > 1:
                    raise LuckyError(
                        "Lucky 存在多个 DDNS 任务，请先在服务配置中选择用于维护 CNAME 的任务"
                    )
                task_key = str(
                    raw_tasks[0].get("TaskKey") or raw_tasks[0].get("taskKey") or ""
                ).strip()
                if not task_key:
                    raise LuckyError("Lucky DDNS 任务缺少 TaskKey")
                self.db.update_settings({"lucky_ddns_task_key": task_key})

            task = client.get_ddns_task(task_key)
            records = task.get("Records")
            if not isinstance(records, list):
                raise LuckyError("Lucky DDNS 任务缺少 Records 列表")
            zones = _record_zones(records)
            created = 0
            updated = 0
            details: list[str] = []
            for domain in active_domains:
                target = target_by_domain.get(domain, "")
                if not target:
                    raise LuckyError(f"域名 {domain} 找不到对应的 frp 域名")
                matching = [
                    record
                    for record in records
                    if _record_full_domain(record) == domain
                ]
                cnames = [record for record in matching if _record_type(record) == "CNAME"]
                others = [record for record in matching if _record_type(record) != "CNAME"]
                if others:
                    raise LuckyError(
                        f"Lucky DDNS 任务中域名 {domain} 已存在非 CNAME 记录，"
                        "无法自动维护 CNAME"
                    )
                if len(cnames) > 1:
                    raise LuckyError(
                        f"Lucky DDNS 任务中域名 {domain} 存在多条 CNAME 记录，"
                        "请先手动合并"
                    )
                if not cnames:
                    zone = _pick_zone(domain, zones)
                    if not zone:
                        raise LuckyError(
                            f"无法推断域名 {domain} 所在的 DNS 区域，请先在 Lucky 中"
                            "手动添加该域名的 CNAME 记录"
                        )
                    template = next(
                        (
                            record
                            for record in records
                            if _record_type(record) == "CNAME"
                            and _record_data(record) is not None
                        ),
                        None,
                    )
                    data = (
                        copy.deepcopy(_record_data(template))
                        if template is not None
                        else {"BizName": "web", "line": "", "ttl": 0}
                    )
                    assert data is not None
                    sub = domain[: -len(zone)].rstrip(".")
                    data.update(
                        {
                            "BizName": data.get("BizName") or "web",
                            "type": "CNAME",
                            "fullDomainName": domain,
                            "DomainName": zone,
                            "SubDomainName": sub or "@",
                            "CNAMEContent": target,
                            "remark": "natfrp-lucky",
                            "ttl": data.get("ttl", 0),
                        }
                    )
                    records.append({"SyncRecordData": data, "Disable": False})
                    created += 1
                    details.append(f"新增 {domain} → {target}")
                else:
                    data = cnames[0]["SyncRecordData"]
                    current = str(data.get("CNAMEContent") or "").strip().rstrip(".").lower()
                    if current != target:
                        data["CNAMEContent"] = target
                        updated += 1
                        details.append(f"更新 {domain} → {target}")

            if not created and not updated:
                message = f"Lucky DDNS CNAME 已是最新（任务 {task_key}）"
                return {
                    "provider": "lucky",
                    "ok": True,
                    "action": "noop",
                    "message": message,
                }

            try:
                client.save_ddns_task(task_key, task)
            except Exception as exc:  # noqa: BLE001
                raise LuckyError(f"保存 Lucky DDNS 任务失败：{exc}") from exc
            action = "created" if created and not updated else "updated"
            message = (
                f"Lucky DDNS CNAME 已维护：新增 {created}，修改 {updated}"
                f"（任务 {task_key}）"
            )
            try:
                client.trigger_ddns_sync(task_key)
            except Exception as exc:  # noqa: BLE001
                message += f"，但手动触发同步失败：{exc}"
                self._log_global("lucky", "ddns", False, message)
                return {
                    "provider": "lucky",
                    "ok": False,
                    "action": action,
                    "message": message,
                }
            message += "，并已触发同步"
            self._log_global("lucky", "ddns", True, message)
            return {
                "provider": "lucky",
                "ok": True,
                "action": action,
                "message": message,
            }
        except LuckyError as exc:
            message = str(exc)
            self._log_global("lucky", "ddns", False, message)
            return {"provider": "lucky", "ok": False, "action": "error", "message": message}
        except Exception as exc:  # noqa: BLE001
            message = f"Lucky DDNS 同步异常：{exc}"
            self._log_global("lucky", "ddns", False, message)
            return {"provider": "lucky", "ok": False, "action": "error", "message": message}
