"""SQLite persistence layer. No ORM, no external dependency."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

DEFAULT_SETTINGS: dict[str, str] = {
    "lucky_base_url": "http://127.0.0.1:16601",
    "lucky_account": "",
    "lucky_password": "",
    "lucky_twofa_code": "",
    # Cached session token returned by Lucky POST /api/login. Not exposed by the API.
    "lucky_admin_token": "",
    "lucky_rule_key": "",
    "lucky_listen_port": "",
    "lucky_ddns_task_key": "",
    "natfrp_base_url": "https://api.natfrp.com/v4",
    "natfrp_token": "",
    "natfrp_tunnel_node": "",
    "natfrp_tunnel_type": "https",
    # Optional natfrp launcher/Docker integration. Disabled until configured.
    # The launcher config and Docker socket are expected to be mounted into
    # this service's container; no SSH transport is used.
    "natfrp_service_enabled": "0",
    "natfrp_service_container": "natfrp-service",
    "natfrp_service_config_path": "/config/natfrp/config.json",
    # Internal retry flag; not exposed by the settings API.
    "natfrp_service_pending": "0",
    # Global variables used by {{name}} references in mappings/settings, plus
    # the raw templates for settings fields (mappings store their own).
    "global_variables": "{}",
    "variable_templates": "{}",
}

SETTING_KEYS = tuple(DEFAULT_SETTINGS)

MAPPING_COLUMNS = (
    "id",
    "name",
    "domains",
    "local_ip",
    "local_port",
    "lucky_target",
    "templates",
    "enabled",
    "lucky_enabled",
    "natfrp_enabled",
    "natfrp_name",
    "natfrp_node",
    "natfrp_type",
    "natfrp_remote",
    "natfrp_remote_actual",
    "natfrp_tunnel_id",
    "lucky_rule_key",
    "lucky_route_key",
    "last_sync_at",
    "last_sync_status",
    "last_sync_message",
    "created_at",
    "updated_at",
)

# Fields the API layer is allowed to write directly.
MAPPING_WRITABLE = (
    "name",
    "domains",
    "local_ip",
    "local_port",
    "lucky_target",
    "templates",
    "enabled",
    "lucky_enabled",
    "natfrp_enabled",
    "natfrp_name",
    "natfrp_node",
    "natfrp_type",
    "natfrp_remote",
    "natfrp_remote_actual",
    "natfrp_tunnel_id",
    "lucky_rule_key",
    "lucky_route_key",
    "last_sync_at",
    "last_sync_status",
    "last_sync_message",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mappings (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    name                  TEXT NOT NULL,
    domains               TEXT NOT NULL,
    local_ip              TEXT NOT NULL,
    local_port            INTEGER NOT NULL,
    lucky_target          TEXT NOT NULL DEFAULT '',
    templates             TEXT NOT NULL DEFAULT '{}',
    enabled               INTEGER NOT NULL DEFAULT 1,
    lucky_enabled         INTEGER NOT NULL DEFAULT 1,
    natfrp_enabled        INTEGER NOT NULL DEFAULT 0,
    natfrp_name           TEXT NOT NULL DEFAULT '',
    natfrp_node           TEXT NOT NULL DEFAULT '',
    natfrp_type           TEXT NOT NULL DEFAULT 'tcp',
    natfrp_remote         TEXT NOT NULL DEFAULT '',
    natfrp_remote_actual  TEXT NOT NULL DEFAULT '',
    natfrp_tunnel_id      TEXT NOT NULL DEFAULT '',
    lucky_rule_key        TEXT NOT NULL DEFAULT '',
    lucky_route_key       TEXT NOT NULL DEFAULT '',
    last_sync_at          TEXT NOT NULL DEFAULT '',
    last_sync_status      TEXT NOT NULL DEFAULT '',
    last_sync_message     TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    mapping_id    INTEGER,
    mapping_name  TEXT NOT NULL DEFAULT '',
    provider      TEXT NOT NULL,
    action        TEXT NOT NULL DEFAULT '',
    ok            INTEGER NOT NULL DEFAULT 1,
    message       TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sync_logs_created ON sync_logs (id DESC);
CREATE INDEX IF NOT EXISTS idx_sync_logs_mapping ON sync_logs (mapping_id);

CREATE TABLE IF NOT EXISTS natfrp_groups (
    slot        INTEGER PRIMARY KEY,
    tunnel_id   TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    node        TEXT NOT NULL DEFAULT '',
    frp_domain  TEXT NOT NULL DEFAULT '',
    remote      TEXT NOT NULL DEFAULT '',
    domains     TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_natfrp_groups_tunnel ON natfrp_groups (tunnel_id);

CREATE TABLE IF NOT EXISTS natfrp_observed (
    tunnel_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL DEFAULT '',
    node        TEXT NOT NULL DEFAULT '',
    local_ip    TEXT NOT NULL DEFAULT '',
    local_port  TEXT NOT NULL DEFAULT '',
    frp_domain  TEXT NOT NULL DEFAULT '',
    remote      TEXT NOT NULL DEFAULT '',
    domains     TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_natfrp_observed_node ON natfrp_observed (node);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(mappings)").fetchall()
            }
            if "lucky_target" not in columns:
                # Existing databases predate raw Lucky upstream preservation.
                conn.execute(
                    "ALTER TABLE mappings ADD COLUMN lucky_target TEXT NOT NULL DEFAULT ''"
                )
            if "templates" not in columns:
                # Existing databases predate template-field preservation.
                conn.execute(
                    "ALTER TABLE mappings ADD COLUMN templates TEXT NOT NULL DEFAULT '{}'"
                )

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------ settings
    def get_settings(self) -> dict[str, str]:
        result = dict(DEFAULT_SETTINGS)
        with self.connection() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            if row["key"] in result:
                result[row["key"]] = row["value"]
        return result

    def update_settings(self, values: dict[str, Any]) -> dict[str, str]:
        with self.connection() as conn:
            for key, value in values.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, "" if value is None else str(value)),
                )
        return self.get_settings()

    # ------------------------------------------------------------------ mappings
    @staticmethod
    def _mapping_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in (
            "enabled",
            "lucky_enabled",
            "natfrp_enabled",
        ):
            item[key] = bool(item[key])
        item["domains"] = [d for d in (item.get("domains") or "").split("\n") if d]
        raw_templates = item.get("templates")
        try:
            parsed_templates = json.loads(raw_templates) if raw_templates else {}
        except (TypeError, ValueError):
            parsed_templates = {}
        if not isinstance(parsed_templates, dict):
            parsed_templates = {}
        item["templates"] = {
            str(key): str(value)
            for key, value in parsed_templates.items()
            if value is not None
        }
        return item

    def list_mappings(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM mappings ORDER BY id DESC").fetchall()
        return [self._mapping_dict(row) for row in rows]

    def get_mapping(self, mapping_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM mappings WHERE id = ?", (mapping_id,)
            ).fetchone()
        return self._mapping_dict(row) if row else None

    def create_mapping(self, values: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        values = dict(values)
        values.setdefault("created_at", now)
        values["updated_at"] = now
        columns = [c for c in MAPPING_COLUMNS if c in values and c != "id"]
        placeholders = ", ".join("?" for _ in columns)
        with self.connection() as conn:
            cursor = conn.execute(
                f"INSERT INTO mappings ({', '.join(columns)}) VALUES ({placeholders})",
                [values[c] for c in columns],
            )
            mapping_id = cursor.lastrowid
        mapping = self.get_mapping(int(mapping_id))
        assert mapping is not None
        return mapping

    def update_mapping(self, mapping_id: int, values: dict[str, Any]) -> dict[str, Any] | None:
        updates = {
            k: v
            for k, v in values.items()
            if k in MAPPING_WRITABLE and k != "id"
        }
        if updates:
            updates["updated_at"] = utc_now()
            assignments = ", ".join(f"{key} = ?" for key in updates)
            with self.connection() as conn:
                cursor = conn.execute(
                    f"UPDATE mappings SET {assignments} WHERE id = ?",
                    [updates[key] for key in updates] + [mapping_id],
                )
                if cursor.rowcount == 0:
                    return None
        return self.get_mapping(mapping_id)

    def update_sync_fields(self, mapping_id: int, values: dict[str, Any]) -> dict[str, Any] | None:
        return self.update_mapping(mapping_id, values)

    def delete_mapping(self, mapping_id: int) -> bool:
        with self.connection() as conn:
            cursor = conn.execute("DELETE FROM mappings WHERE id = ?", (mapping_id,))
            return cursor.rowcount > 0

    # ------------------------------------------------------------- natfrp groups
    @staticmethod
    def _group_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["slot"] = int(item["slot"])
        item["domains"] = [d for d in (item.get("domains") or "").split("\n") if d]
        return item

    def list_natfrp_groups(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM natfrp_groups ORDER BY slot").fetchall()
        return [self._group_dict(row) for row in rows]

    def upsert_natfrp_group(
        self,
        slot: int,
        *,
        tunnel_id: str,
        name: str,
        node: str,
        frp_domain: str,
        remote: str,
        domains: list[str] | str,
    ) -> None:
        domain_text = "\n".join(domains) if isinstance(domains, list) else domains
        with self.connection() as conn:
            conn.execute(
                "INSERT INTO natfrp_groups "
                "(slot, tunnel_id, name, node, frp_domain, remote, domains, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(slot) DO UPDATE SET "
                "tunnel_id = excluded.tunnel_id, name = excluded.name, node = excluded.node, "
                "frp_domain = excluded.frp_domain, remote = excluded.remote, "
                "domains = excluded.domains, updated_at = excluded.updated_at",
                (
                    int(slot),
                    str(tunnel_id),
                    name,
                    node,
                    frp_domain,
                    remote,
                    domain_text,
                    utc_now(),
                ),
            )

    def delete_natfrp_group(self, slot: int) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM natfrp_groups WHERE slot = ?", (int(slot),))

    def delete_natfrp_group_by_tunnel(self, tunnel_id: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "DELETE FROM natfrp_groups WHERE tunnel_id = ?", (str(tunnel_id),)
            )

    def replace_natfrp_groups(self, groups: list[dict[str, Any]]) -> None:
        """Atomically replace the managed natfrp group table."""
        now = utc_now()
        with self.connection() as conn:
            conn.execute("DELETE FROM natfrp_groups")
            for group in groups:
                domains = group.get("domains") or []
                if isinstance(domains, str):
                    domains = domains.split("\n")
                conn.execute(
                    "INSERT INTO natfrp_groups "
                    "(slot, tunnel_id, name, node, frp_domain, remote, domains, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(group["slot"]),
                        str(group["tunnel_id"]),
                        str(group.get("name") or ""),
                        str(group.get("node") or ""),
                        str(group.get("frp_domain") or ""),
                        str(group.get("remote") or ""),
                        "\n".join(str(domain) for domain in domains if str(domain)),
                        now,
                    ),
                )

    # ------------------------------------------------------------ natfrp observed
    @staticmethod
    def _observed_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["domains"] = [d for d in (item.get("domains") or "").split("\n") if d]
        return item

    def list_natfrp_observed(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM natfrp_observed "
                "ORDER BY node COLLATE NOCASE, name COLLATE NOCASE, tunnel_id"
            ).fetchall()
        return [self._observed_dict(row) for row in rows]

    def replace_natfrp_observed(self, tunnels: list[dict[str, Any]]) -> None:
        """Replace the snapshot of natfrp tunnels seen during the last import."""
        now = utc_now()
        rows: list[tuple[Any, ...]] = []
        for tunnel in tunnels:
            if not isinstance(tunnel, dict):
                continue
            tunnel_id = str(tunnel.get("tunnel_id") or tunnel.get("id") or "").strip()
            if not tunnel_id:
                continue
            domains = tunnel.get("domains") or []
            if isinstance(domains, str):
                domains = domains.split("\n")
            domain_list = [str(domain).strip() for domain in domains if str(domain).strip()]
            if not domain_list:
                continue
            rows.append(
                (
                    tunnel_id,
                    str(tunnel.get("name") or ""),
                    str(tunnel.get("type") or ""),
                    str(tunnel.get("node") or ""),
                    str(tunnel.get("local_ip") or ""),
                    str(tunnel.get("local_port") or ""),
                    str(tunnel.get("frp_domain") or ""),
                    str(
                        tunnel.get("remote")
                        or tunnel.get("remote_actual")
                        or ",".join(domain_list)
                    ),
                    "\n".join(domain_list),
                    now,
                )
            )
        with self.connection() as conn:
            conn.execute("DELETE FROM natfrp_observed")
            conn.executemany(
                "INSERT INTO natfrp_observed "
                "(tunnel_id, name, type, node, local_ip, local_port, frp_domain, "
                "remote, domains, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def clear_natfrp_observed(self) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM natfrp_observed")

    # ---------------------------------------------------------------------- logs
    def add_log(
        self,
        *,
        mapping_id: int | None,
        mapping_name: str,
        provider: str,
        action: str,
        ok: bool,
        message: str,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                "INSERT INTO sync_logs "
                "(mapping_id, mapping_name, provider, action, ok, message, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    mapping_id,
                    mapping_name,
                    provider,
                    action,
                    1 if ok else 0,
                    message,
                    utc_now(),
                ),
            )

    def list_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        logs = [dict(row) for row in rows]
        for log in logs:
            log["ok"] = bool(log["ok"])
        return logs
