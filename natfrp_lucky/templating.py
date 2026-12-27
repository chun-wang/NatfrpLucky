"""Template-field handling for mappings and settings.

Resolved values are stored in their normal columns/keys; the raw template is
kept separately so the UI can keep showing ``{{variable}}`` expressions and
variable updates can re-render all dependent configuration.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from .validation import ValidationError, normalize_mapping_payload
from .variables import has_template_syntax, render_template

MAPPING_TEMPLATE_FIELDS = ("name", "domains", "local_ip", "local_port", "lucky_target")
MAPPING_FIELD_LABELS = {
    "name": "映射名称",
    "domains": "域名",
    "local_ip": "内网 IP",
    "local_port": "内网端口",
    "lucky_target": "Lucky 上游目标",
}

SETTINGS_TEMPLATE_FIELDS = (
    "lucky_base_url",
    "lucky_account",
    "lucky_rule_key",
    "lucky_listen_port",
    "lucky_ddns_task_key",
    "natfrp_base_url",
    "natfrp_tunnel_node",
    "natfrp_tunnel_type",
    "natfrp_service_container",
    "natfrp_service_config_path",
)
SETTINGS_FIELD_LABELS = {
    "lucky_base_url": "Lucky 服务地址",
    "lucky_account": "Lucky 管理员账号",
    "lucky_rule_key": "Lucky 目标监听器",
    "lucky_listen_port": "Lucky 优先监听端口",
    "lucky_ddns_task_key": "Lucky 动态域名任务",
    "natfrp_base_url": "natfrp API 地址",
    "natfrp_tunnel_node": "natfrp 自动隧道节点",
    "natfrp_tunnel_type": "natfrp 自动隧道类型",
    "natfrp_service_container": "Docker 容器名",
    "natfrp_service_config_path": "config.json 路径",
}


def encode_templates(templates: Mapping[str, Any]) -> str:
    return json.dumps(
        {str(key): str(value) for key, value in templates.items()},
        ensure_ascii=False,
    )


def parse_settings_templates(settings: Mapping[str, str]) -> dict[str, str]:
    raw = settings.get("variable_templates")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in data.items()
        if key in SETTINGS_TEMPLATE_FIELDS and isinstance(value, str)
    }


def _mapping_raw_text(field: str, value: Any) -> str:
    if field == "domains" and isinstance(value, (list, tuple, set)):
        return "\n".join(str(item) for item in value)
    if value is None:
        return ""
    return str(value)


def _render_mapping_field(
    field: str, raw: str, variables: Mapping[str, str], mapping_name: str = ""
) -> str:
    label = MAPPING_FIELD_LABELS.get(field, field)
    prefix = f"映射「{mapping_name}」的" if mapping_name else ""
    try:
        return render_template(raw, variables)
    except ValidationError as exc:
        raise ValidationError(f"{prefix}{label}模板解析失败：{exc}") from None


def _existing_mapping_templates(existing: Mapping[str, Any] | None) -> dict[str, str]:
    if not existing:
        return {}
    raw = existing.get("templates")
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in raw.items()
        if key in MAPPING_TEMPLATE_FIELDS
    }


def resolve_mapping_payload(
    payload: Mapping[str, Any],
    existing: Mapping[str, Any] | None,
    variables: Mapping[str, str],
) -> dict[str, Any]:
    """Resolve variables in mapping input and return normalized DB values."""
    if not isinstance(payload, Mapping):
        raise ValidationError("请求体必须是 JSON 对象")
    templates = _existing_mapping_templates(existing)
    resolved_payload: dict[str, Any] = dict(payload)
    mapping_name = str(payload.get("name") or (existing or {}).get("name") or "")
    for field in MAPPING_TEMPLATE_FIELDS:
        if field in payload:
            raw_text = _mapping_raw_text(field, payload[field])
            if has_template_syntax(raw_text):
                resolved_payload[field] = _render_mapping_field(
                    field, raw_text, variables, mapping_name
                )
                templates[field] = raw_text
            else:
                templates.pop(field, None)
        elif field in templates:
            resolved_payload[field] = _render_mapping_field(
                field, templates[field], variables, mapping_name
            )
    values = normalize_mapping_payload(resolved_payload, existing=dict(existing) if existing else None)
    values["templates"] = encode_templates(templates)
    return values


def resolve_mapping_record(
    mapping: Mapping[str, Any], variables: Mapping[str, str]
) -> dict[str, Any] | None:
    """Re-render all templated fields of an existing mapping.

    Returns ``None`` when the mapping has no templates.  Raises
    :class:`ValidationError` when a referenced variable is missing or the
    rendered configuration is no longer valid.
    """
    templates = _existing_mapping_templates(mapping)
    if not templates:
        return None
    mapping_name = str(mapping.get("name") or "")
    payload: dict[str, Any] = {}
    for field, raw in templates.items():
        payload[field] = _render_mapping_field(field, raw, variables, mapping_name)
    try:
        values = normalize_mapping_payload(payload, existing=dict(mapping))
    except ValidationError as exc:
        raise ValidationError(
            f"映射「{mapping_name}」的配置在变量更新后不合法：{exc}"
        ) from None
    values["templates"] = encode_templates(templates)
    return values
