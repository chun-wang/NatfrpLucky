"""Update natfrp launcher's auto_start_tunnels and restart its Docker container.

The manager runs on the same Docker host as the natfrp launcher container. It
reads the launcher's config.json from a path mounted into this service's
container and uses the Docker CLI with a mounted /var/run/docker.sock to
inspect/restart the launcher container. No SSH transport is used.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Iterable

DEFAULT_CONTAINER = "natfrp-service"
DEFAULT_CONFIG_PATH = "/config/natfrp/config.json"

CONTAINER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

Runner = Callable[..., subprocess.CompletedProcess]


class NatfrpServiceError(RuntimeError):
    """Raised when the launcher config or Docker container cannot be managed."""


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _decode(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


def _detail(result: subprocess.CompletedProcess) -> str:
    text = _decode(result.stderr).strip() or _decode(result.stdout).strip()
    return text[-800:] if text else ""


def _is_absolute_config_path(text: str) -> bool:
    return PurePosixPath(text).is_absolute() or PureWindowsPath(text).is_absolute()


def normalize_auto_start_tunnels(value: Any) -> list[int]:
    """Validate config.json's auto_start_tunnels value (natfrp type: Int[])."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise NatfrpServiceError("config.json 中 auto_start_tunnels 必须是整数数组")
    result: list[int] = []
    seen: set[int] = set()
    for item in value:
        if isinstance(item, bool):
            raise NatfrpServiceError("config.json 中 auto_start_tunnels 必须是整数数组")
        try:
            tunnel_id = int(str(item).strip())
        except (TypeError, ValueError):
            raise NatfrpServiceError(
                "config.json 中 auto_start_tunnels 必须是整数数组"
            ) from None
        if tunnel_id <= 0:
            raise NatfrpServiceError("config.json 中 auto_start_tunnels 包含无效隧道 ID")
        if tunnel_id not in seen:
            seen.add(tunnel_id)
            result.append(tunnel_id)
    return result


def merge_auto_start_tunnels(
    existing: Any,
    managed_ids: Iterable[Any],
    account_tunnel_ids: Iterable[Any],
) -> dict[str, Any]:
    """Return a safe auto_start_tunnels list after reconciling natfrp state.

    Existing entries whose tunnel no longer exists in the natfrp account are
    removed. Entries for currently existing unmanaged tunnels (for example a
    hand-made IPv6 tunnel or the EasyTier tunnels) are preserved. Managed
    group tunnel IDs are appended when missing.
    """
    current = normalize_auto_start_tunnels(existing)
    accounts = {
        _text(item) for item in account_tunnel_ids if _text(item)
    }

    managed: list[int] = []
    for raw in managed_ids:
        text = _text(raw)
        if not text:
            continue
        try:
            tunnel_id = int(text)
        except ValueError:
            raise NatfrpServiceError(f"托管隧道 ID 无效：{raw}") from None
        if tunnel_id <= 0:
            raise NatfrpServiceError(f"托管隧道 ID 无效：{raw}")
        if str(tunnel_id) not in accounts:
            raise NatfrpServiceError(
                f"托管隧道 #{tunnel_id} 不在当前 natfrp 账号隧道列表中，无法写入启动器配置"
            )
        if tunnel_id not in managed:
            managed.append(tunnel_id)

    kept = [tunnel_id for tunnel_id in current if str(tunnel_id) in accounts]
    added = [tunnel_id for tunnel_id in managed if tunnel_id not in kept]
    merged = kept + added
    removed = [tunnel_id for tunnel_id in current if tunnel_id not in merged]
    return {
        "value": merged,
        "changed": merged != current,
        "added": added,
        "removed": removed,
    }


class NatfrpServiceManager:
    """Read/modify a mounted launcher config and restart its Docker container."""

    def __init__(
        self,
        settings: dict[str, str],
        runner: Runner | None = None,
    ):
        self.settings = settings
        self.runner: Runner = runner or subprocess.run
        self.container = _text(settings.get("natfrp_service_container")) or DEFAULT_CONTAINER
        self.config_path = (
            _text(settings.get("natfrp_service_config_path")) or DEFAULT_CONFIG_PATH
        )
        if not CONTAINER_NAME_RE.match(self.container):
            raise NatfrpServiceError("Docker 容器名格式不正确")
        if any(ord(ch) < 32 for ch in self.config_path):
            raise NatfrpServiceError("config.json 路径包含非法字符")
        if not _is_absolute_config_path(self.config_path):
            raise NatfrpServiceError("config.json 必须填写绝对路径")
        if len(self.config_path) > 1000:
            raise NatfrpServiceError("config.json 路径过长")

    # ------------------------------------------------------------- command core
    def _run(
        self,
        argv: list[str],
        *,
        input_data: bytes | None = None,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess:
        try:
            return self.runner(
                argv,
                input=input_data,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            raise NatfrpServiceError(f"找不到可执行命令：{argv[0]}") from None
        except subprocess.TimeoutExpired:
            raise NatfrpServiceError(f"执行命令超时：{argv[0]}") from None
        except OSError as exc:
            raise NatfrpServiceError(f"执行命令失败（{argv[0]}）：{exc}") from exc

    def _docker_command(self, args: list[str]) -> list[str]:
        return ["docker", *args]

    # ------------------------------------------------------------- config I/O
    def _parse_config(self, raw: bytes | str) -> dict[str, Any]:
        text = _decode(raw).lstrip("\ufeff")
        if not text.strip():
            raise NatfrpServiceError("config.json 内容为空")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise NatfrpServiceError(f"config.json 不是合法的 JSON：{exc}") from None
        if not isinstance(data, dict):
            raise NatfrpServiceError("config.json 顶层必须是 JSON 对象")
        return data

    def _read_config(self) -> dict[str, Any]:
        try:
            raw = Path(self.config_path).read_bytes()
        except OSError as exc:
            raise NatfrpServiceError(
                f"读取 config.json 失败（{self.config_path}）：{exc}"
            ) from exc
        return self._parse_config(raw)

    def _write_local_config(self, text: str) -> None:
        path = Path(self.config_path)
        parent = path.parent
        if not parent.is_dir():
            raise NatfrpServiceError(f"config.json 所在目录不存在：{parent}")
        tmp_name = ""
        try:
            mode = path.stat().st_mode if path.exists() else None
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="\n",
                dir=str(parent),
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_name = handle.name
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if mode is not None:
                os.chmod(tmp_name, mode & 0o7777)
            os.replace(tmp_name, path)
            tmp_name = ""
        except OSError as exc:
            raise NatfrpServiceError(
                f"写入 config.json 失败（{self.config_path}）：{exc}"
            ) from exc
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def _write_config(self, config: dict[str, Any]) -> None:
        text = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
        self._write_local_config(text)

    # ------------------------------------------------------------- docker ops
    def _restart_container(self) -> None:
        result = self._run(self._docker_command(["restart", self.container]), timeout=120)
        if result.returncode != 0:
            detail = _detail(result)
            raise NatfrpServiceError(
                f"重启 Docker 容器 {self.container} 失败："
                f"{detail or f'退出码 {result.returncode}'}"
            )

    def _container_status(self) -> str:
        result = self._run(
            self._docker_command(
                ["inspect", "--format", "{{.State.Status}}", self.container]
            ),
            timeout=30,
        )
        if result.returncode != 0:
            detail = _detail(result)
            raise NatfrpServiceError(
                f"检查 Docker 容器 {self.container} 失败："
                f"{detail or f'退出码 {result.returncode}'}"
            )
        return _decode(result.stdout).strip() or "unknown"

    # ---------------------------------------------------------------- public API
    def test_connection(self) -> dict[str, Any]:
        """Read config.json and inspect the container without changing anything."""
        config = self._read_config()
        auto_start = normalize_auto_start_tunnels(config.get("auto_start_tunnels"))
        status = self._container_status()
        return {
            "ok": True,
            "message": (
                f"连接成功：容器 {self.container} 状态 {status}，config.json 可读，"
                f"自动启动项 {len(auto_start)} 条"
            ),
            "container": self.container,
            "container_status": status,
            "auto_start_count": len(auto_start),
        }

    def apply(
        self,
        managed_tunnel_ids: Iterable[Any],
        account_tunnel_ids: Iterable[Any],
        *,
        restart_requested: bool = False,
    ) -> dict[str, Any]:
        """Update auto_start_tunnels when needed and restart the container.

        ``restart_requested`` is used when tunnels changed but the tunnel IDs
        themselves did not (for example after changing a node, local port or
        tunnel type). A restart is performed when the config changed or when
        the caller explicitly requests it. Failures raise NatfrpServiceError;
        the engine keeps a pending flag so the next sync retries without
        needing another natfrp change.
        """
        config = self._read_config()
        merged = merge_auto_start_tunnels(
            config.get("auto_start_tunnels"), managed_tunnel_ids, account_tunnel_ids
        )
        changed = bool(merged["changed"])
        restarted = False
        if changed:
            config["auto_start_tunnels"] = merged["value"]
            self._write_config(config)
        if changed or restart_requested:
            self._restart_container()
            restarted = True
        return {
            "changed": changed,
            "restarted": restarted,
            "added": merged["added"],
            "removed": merged["removed"],
            "auto_start_tunnels": merged["value"],
            "container": self.container,
            "config_path": self.config_path,
        }
