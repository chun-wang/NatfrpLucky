"""Input validation and normalization helpers."""

from __future__ import annotations

import ipaddress
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

NATFRP_TYPES = ("tcp", "udp", "http", "https")
NATFRP_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
NATFRP_HTTP_TYPES = ("http", "https")
SERVICE_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class ValidationError(ValueError):
    """Raised when user input is invalid."""


def parse_bool(value: Any, field: str, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    raise ValidationError(f"{field} 必须是布尔值")


def parse_port(value: Any, field: str = "local_port") -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{field} 必须是 1-65535 的整数")
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError(f"{field} 必须是 1-65535 的整数") from None
    if not 1 <= port <= 65535:
        raise ValidationError(f"{field} 必须是 1-65535 的整数")
    return port


def normalize_ip(value: Any, field: str = "local_ip") -> str:
    text = str(value or "").strip()
    if not text:
        raise ValidationError(f"{field} 不能为空")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise ValidationError(f"{field} 不是合法的 IP 地址") from None


def normalize_domain(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not text:
        raise ValidationError("域名不能为空")
    candidate = text if "://" in text else "//" + text
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname
    except ValueError:
        host = None
    if not host:
        raise ValidationError(f"无法解析域名：{raw}")
    host = host.rstrip(".")
    wildcard = host.startswith("*.")
    core = host[2:] if wildcard else host
    if not core:
        raise ValidationError(f"无法解析域名：{raw}")
    try:
        core = core.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValidationError(f"域名不合法：{raw}") from None
    if len(core) > 253:
        raise ValidationError(f"域名过长：{raw}")
    labels = core.split(".")
    if len(labels) < 2 or any(not DOMAIN_LABEL_RE.match(label) for label in labels):
        raise ValidationError(f"域名不合法：{raw}")
    return ("*." if wildcard else "") + core


def normalize_domains(value: Any) -> list[str]:
    if value is None:
        raw_items: list[str] = []
    elif isinstance(value, str):
        raw_items = re.split(r"[\s,，;；]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = []
        for item in value:
            raw_items.extend(re.split(r"[\s,，;；]+", str(item)))
    else:
        raise ValidationError("域名格式不正确")
    result: list[str] = []
    for raw in raw_items:
        if not raw.strip():
            continue
        domain = normalize_domain(raw)
        if domain not in result:
            result.append(domain)
    if not result:
        raise ValidationError("至少需要配置一个域名")
    return result


def normalize_natfrp_type(value: Any) -> str:
    text = str(value or "tcp").strip().lower()
    if text not in NATFRP_TYPES:
        raise ValidationError(f"natfrp 隧道类型必须是：{', '.join(NATFRP_TYPES)}")
    return text


def normalize_natfrp_node(value: Any) -> str:
    text = str(value or "").strip()
    if text and not text.isdigit():
        raise ValidationError("natfrp 节点 ID 应为数字")
    return text


def normalize_natfrp_tunnel_type(value: Any) -> str:
    """Return the natfrp tunnel type used for automatically grouped tunnels."""
    text = str(value or "https").strip().lower()
    if text not in ("http", "https"):
        raise ValidationError("natfrp 自动隧道类型仅支持 HTTP 或 HTTPS")
    return text


def normalize_natfrp_remote(value: Any) -> str:
    """Normalize a natfrp remote value (port or one to three bound domains)."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return str(parse_port(text, "natfrp 远端端口"))
    parts = [part.strip() for part in text.split(",")]
    if any(not part for part in parts):
        raise ValidationError("natfrp 远端端口/绑定域名格式不正确")
    domains: list[str] = []
    for part in parts:
        if part.startswith("*."):
            raise ValidationError("natfrp 绑定域名不支持泛域名")
        if ":" in part or "/" in part or any(char.isspace() for char in part):
            raise ValidationError("natfrp 远端端口/绑定域名格式不正确")
        try:
            domain = normalize_domain(part)
        except ValidationError:
            raise ValidationError("natfrp 远端端口/绑定域名格式不正确") from None
        if domain not in domains:
            domains.append(domain)
    if len(domains) > 3:
        raise ValidationError("natfrp 每条隧道最多绑定 3 个域名")
    return ",".join(domains)


def validate_natfrp_name(value: str) -> str:
    if not NATFRP_NAME_RE.match(value):
        raise ValidationError("natfrp 隧道名称需为 3-20 位字母、数字或下划线")
    return value


def generate_natfrp_name(mapping_id: int) -> str:
    return validate_natfrp_name(f"lf_{mapping_id}")


def build_proxy_target(local_ip: str, local_port: int) -> str:
    host = f"[{local_ip}]" if ":" in local_ip else local_ip
    return f"http://{host}:{local_port}"


def normalize_lucky_target(value: Any) -> str:
    """Normalize an imported raw Lucky upstream target.

    Imported routes can use hostnames, scheme overrides, template variables or
    URL templates that cannot be represented by ``local_ip``/``local_port``.
    Keep their upstream verbatim while rejecting whitespace and control
    characters.
    """
    text = str(value or "").strip()
    if len(text) > 500:
        raise ValidationError("Lucky 上游目标不能超过 500 个字符")
    if any(char.isspace() or ord(char) < 32 for char in text):
        raise ValidationError("Lucky 上游目标不能包含空白或控制字符")
    return text


def normalize_mapping_payload(
    payload: dict[str, Any], existing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Validate and normalize a mapping payload.

    Returns a dict ready for the database (bools converted to ints and
    ``domains`` stored newline-delimited).
    """
    if not isinstance(payload, dict):
        raise ValidationError("请求体必须是 JSON 对象")
    base = existing or {}

    def pick(key: str, default: Any = None) -> Any:
        if key in payload:
            return payload[key]
        if key in base:
            value = base[key]
            if key == "domains" and isinstance(value, list):
                return "\n".join(value)
            return value
        return default

    domains = normalize_domains(pick("domains", ""))
    name = str(pick("name", "") or "").strip()
    if not name:
        name = domains[0] if len(domains[0]) <= 80 else f"{domains[0][:77]}..."
    if len(name) > 80:
        raise ValidationError("映射名称不能超过 80 个字符")

    local_ip = normalize_ip(pick("local_ip", "127.0.0.1"))
    local_port = parse_port(pick("local_port", None))

    if "lucky_target" in payload:
        lucky_target = normalize_lucky_target(payload.get("lucky_target"))
    else:
        lucky_target = ""
        existing_target = str(base.get("lucky_target") or "").strip()
        if existing_target:
            try:
                same_address = (
                    normalize_ip(base.get("local_ip", "127.0.0.1")) == local_ip
                    and parse_port(base.get("local_port")) == local_port
                )
            except ValidationError:
                same_address = False
            if same_address:
                lucky_target = normalize_lucky_target(existing_target)

    enabled = parse_bool(pick("enabled", True), "enabled", default=True)
    lucky_enabled = parse_bool(pick("lucky_enabled", True), "lucky_enabled", default=True)
    natfrp_enabled = parse_bool(pick("natfrp_enabled", True), "natfrp_enabled", default=True)

    # Legacy per-mapping natfrp fields are kept in the schema for backwards
    # compatibility, but tunnel grouping is now managed globally.  natfrp
    # HTTP/HTTPS tunnels cannot bind wildcard domains, so reject them early.
    natfrp_type = normalize_natfrp_type(pick("natfrp_type", "tcp"))
    natfrp_node = normalize_natfrp_node(pick("natfrp_node", ""))
    natfrp_remote = normalize_natfrp_remote(pick("natfrp_remote", ""))

    raw_natfrp_name = str(pick("natfrp_name", "") or "").strip()
    if raw_natfrp_name:
        natfrp_name = validate_natfrp_name(raw_natfrp_name)
    else:
        natfrp_name = str(base.get("natfrp_name", "") or "")

    if natfrp_enabled and any(domain.startswith("*.") for domain in domains):
        raise ValidationError("启用 natfrp 的域名不能使用泛域名（*）")

    return {
        "name": name,
        "domains": "\n".join(domains),
        "local_ip": local_ip,
        "local_port": local_port,
        "lucky_target": lucky_target,
        "enabled": int(enabled),
        "lucky_enabled": int(lucky_enabled),
        "natfrp_enabled": int(natfrp_enabled),
        "natfrp_name": natfrp_name,
        "natfrp_node": natfrp_node,
        "natfrp_type": natfrp_type,
        "natfrp_remote": natfrp_remote,
    }


def normalize_base_url(value: Any, field: str, default: str) -> str:
    text = str(value if value is not None else default).strip() or default
    if "://" not in text:
        text = "https://" + text
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValidationError(f"{field} 必须是合法的 http(s) 地址")
    return text.rstrip("/")


def normalize_listen_port(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return str(parse_port(text, "Lucky 优先监听端口"))


# ------------------------------------------------- natfrp launcher config sync
def normalize_service_container(value: Any) -> str:
    text = str(value or "").strip() or "natfrp-service"
    if not SERVICE_CONTAINER_RE.match(text):
        raise ValidationError("Docker 容器名格式不正确")
    return text


def normalize_service_config_path(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValidationError("config.json 路径不能为空")
    if any(ord(ch) < 32 for ch in text):
        raise ValidationError("config.json 路径包含非法字符")
    if not (
        PurePosixPath(text).is_absolute() or PureWindowsPath(text).is_absolute()
    ):
        raise ValidationError("config.json 必须填写绝对路径")
    if len(text) > 1000:
        raise ValidationError("config.json 路径过长")
    return text


def validate_natfrp_service_settings(settings: dict[str, str]) -> None:
    """Validate the launcher container name and mounted config.json path."""
    normalize_service_container(
        settings.get("natfrp_service_container", "natfrp-service")
    )
    normalize_service_config_path(
        settings.get("natfrp_service_config_path", "/config/natfrp/config.json")
    )
