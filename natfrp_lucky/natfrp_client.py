"""SakuraFrp / natfrp API v4 client."""

from __future__ import annotations

from typing import Any

import requests


class NatfrpError(Exception):
    """Any failure while talking to natfrp."""


def _error_message(payload: Any, fallback: str = "") -> str:
    if isinstance(payload, dict):
        for field in ("msg", "message", "error"):
            value = payload.get(field)
            if value:
                return str(value)
    if payload:
        return str(payload)[:300]
    return fallback


def _node_flag_summary(flags: Any) -> dict[str, bool]:
    try:
        value = int(flags)
    except (TypeError, ValueError):
        value = 0
    return {
        "offline": bool(value & 512),
        "allow_new": bool(value & 4),
        "udp": bool(value & 32),
        "mainland": bool(value & 8),
        "secure": bool(value & 16),
    }


class NatfrpClient:
    # The natfrp API only accepts these fields on /tunnel/edit.  Name, type,
    # node and bound domains are immutable there (node uses /tunnel/migrate and
    # the other fields require deleting and recreating the tunnel).
    EDITABLE_FIELDS = ("note", "local_ip", "local_port", "extra")

    def __init__(
        self,
        token: str,
        base_url: str = "https://api.natfrp.com/v4",
        timeout: float = 20.0,
    ):
        self.token = (token or "").strip()
        self.base_url = (base_url or "https://api.natfrp.com/v4").rstrip("/")
        self.timeout = timeout

    def _request(
        self, method: str, path: str, data: dict[str, Any] | None = None
    ) -> Any:
        if not self.token:
            raise NatfrpError("尚未配置 natfrp 访问密钥")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "User-Agent": "natfrp-lucky-manager/1.0",
        }
        try:
            response = requests.request(
                method,
                self.base_url + path,
                headers=headers,
                data=data,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise NatfrpError(f"无法连接 natfrp（{self.base_url}）：{exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            # Some endpoints (for example /tunnel/migrate) answer 204 with no
            # body on success.
            if 200 <= response.status_code < 300 and not (response.text or "").strip():
                return None
            raise NatfrpError(
                f"natfrp 返回了非 JSON 内容（HTTP {response.status_code}）："
                f"{response.text[:200]}"
            ) from None
        if isinstance(payload, dict):
            code = payload.get("code")
            try:
                numeric_code = int(code) if code is not None else None
            except (TypeError, ValueError):
                numeric_code = None
            if numeric_code is not None and numeric_code >= 400:
                raise NatfrpError(
                    f"natfrp 拒绝请求（code={numeric_code}）："
                    f"{_error_message(payload, '请求失败')}"
                )
        if response.status_code >= 400:
            raise NatfrpError(
                f"natfrp 返回 HTTP {response.status_code}："
                f"{_error_message(payload, '请求失败')}"
            )
        return payload

    # ------------------------------------------------------------------- reading
    def list_tunnels(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/tunnels")
        if isinstance(payload, list):
            data = payload
        elif isinstance(payload, dict):
            data = payload.get("tunnels")
            if data is None and isinstance(payload.get("data"), list):
                data = payload["data"]
            if data is None and isinstance(payload.get("data"), dict):
                data = payload["data"].get("tunnels") or payload["data"].get("list")
        else:
            data = None
        if not isinstance(data, list):
            raise NatfrpError("natfrp /tunnels 返回格式无法识别")
        return [item for item in data if isinstance(item, dict)]

    def user_info(self) -> dict[str, Any]:
        payload = self._request("GET", "/user/info")
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            return payload["data"]
        if not isinstance(payload, dict):
            raise NatfrpError("natfrp /user/info 返回格式无法识别")
        return payload

    def list_nodes(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/nodes")
        raw_nodes: list[tuple[Any, dict[str, Any]]] = []
        if isinstance(payload, list):
            for node in payload:
                if isinstance(node, dict):
                    raw_nodes.append((node.get("id"), node))
        elif isinstance(payload, dict):
            data = payload
            if isinstance(payload.get("data"), (dict, list)):
                data = payload["data"]
            if isinstance(data, list):
                for node in data:
                    if isinstance(node, dict):
                        raw_nodes.append((node.get("id"), node))
            elif isinstance(data, dict):
                for node_id, node in data.items():
                    if isinstance(node, dict):
                        raw_nodes.append((node_id, node))
        else:
            raise NatfrpError("natfrp /nodes 返回格式无法识别")

        nodes: list[dict[str, Any]] = []
        for node_id, node in raw_nodes:
            flags = node.get("flags", node.get("flag", 0))
            summary = _node_flag_summary(flags)
            nodes.append(
                {
                    "id": str(node.get("id", node_id)),
                    "name": str(node.get("name") or node.get("host") or node_id),
                    "host": str(node.get("host") or ""),
                    "flags": flags,
                    **summary,
                }
            )
        nodes.sort(
            key=lambda item: (0, int(item["id"])) if item["id"].isdigit() else (1, item["id"])
        )
        return nodes

    def test_connection(self) -> dict[str, Any]:
        info = self.user_info()
        username = info.get("user") or info.get("name") or info.get("username") or ""
        message = "natfrp 连接成功"
        if username:
            message += f"，当前用户：{username}"
        return {"ok": True, "message": message, "user": username}

    # ------------------------------------------------------------------- mutations
    def create_tunnel(self, fields: dict[str, Any]) -> dict[str, Any]:
        payload = self._request(
            "POST", "/tunnels", data={k: str(v) for k, v in fields.items()}
        )
        if not isinstance(payload, dict):
            raise NatfrpError("natfrp 创建隧道返回格式无法识别")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict) or data.get("id") is None:
            raise NatfrpError("natfrp 创建隧道成功但未返回隧道 ID")
        return data

    def edit_tunnel(self, tunnel_id: str, fields: dict[str, Any]) -> Any:
        unsupported = sorted(set(fields) - set(self.EDITABLE_FIELDS))
        if unsupported:
            raise NatfrpError(
                "natfrp /tunnel/edit 仅支持修改 note、local_ip、local_port、extra；"
                f"不支持字段：{', '.join(unsupported)}（名称、类型、节点和绑定域名需迁移或重建隧道）"
            )
        payload = {
            key: str(value) for key, value in fields.items() if value is not None
        }
        payload["id"] = str(tunnel_id)
        return self._request("POST", "/tunnel/edit", data=payload)

    def migrate_tunnel(self, tunnel_id: str, node: str) -> Any:
        """Move an existing tunnel to another node (API answers 204)."""
        return self._request(
            "POST", "/tunnel/migrate", data={"id": str(tunnel_id), "node": str(node)}
        )

    def delete_tunnel(self, tunnel_id: str) -> Any:
        # The API requires ``ids`` to be a string, an array causes a server-side
        # ClassCastException.
        return self._request("POST", "/tunnel/delete", data={"ids": str(tunnel_id)})
