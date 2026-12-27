"""Global variables validation and ``{{variable}}`` template rendering."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .validation import ValidationError

VARIABLE_NAME_RE = re.compile(r"^[^\s{}]+$")
VARIABLE_REF_RE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
MAX_VARIABLES = 200
MAX_NAME_LENGTH = 64
MAX_VALUE_LENGTH = 4096
MAX_REFERENCE_DEPTH = 20


def normalize_variable_name(value: Any) -> str:
    name = str(value if value is not None else "").strip()
    if not name:
        raise ValidationError("变量名不能为空")
    if len(name) > MAX_NAME_LENGTH:
        raise ValidationError("变量名不能超过 64 个字符")
    if any(ord(ch) < 32 for ch in name) or not VARIABLE_NAME_RE.fullmatch(name):
        raise ValidationError("变量名不能包含空白、花括号或控制字符")
    return name


def normalize_variable_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, set)):
        raise ValidationError("变量值必须是字符串")
    text = str(value).strip()
    if len(text) > MAX_VALUE_LENGTH:
        raise ValidationError("变量值不能超过 4096 个字符")
    return text


def normalize_variables(raw: Any) -> dict[str, str]:
    """Validate a global variable mapping.

    Accepts either a ``name -> value`` object or a list of
    ``{"name": ..., "value": ...}`` items.  Order is preserved.
    """
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        entries = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        entries = []
        for index, item in enumerate(raw, start=1):
            if not isinstance(item, Mapping):
                raise ValidationError(f"第 {index} 个变量的格式不正确")
            if "name" not in item:
                raise ValidationError(f"第 {index} 个变量缺少变量名")
            entries.append((item.get("name"), item.get("value")))
    else:
        raise ValidationError("全局变量必须是对象或数组")
    if len(entries) > MAX_VARIABLES:
        raise ValidationError(f"全局变量最多配置 {MAX_VARIABLES} 个")
    result: dict[str, str] = {}
    for name, value in entries:
        normalized_name = normalize_variable_name(name)
        if normalized_name in result:
            raise ValidationError(f"变量名重复：{normalized_name}")
        result[normalized_name] = normalize_variable_value(value)
    return result


def has_template_syntax(text: Any) -> bool:
    value = "" if text is None else str(text)
    return "{{" in value or "}}" in value


def render_template(
    text: Any,
    variables: Mapping[str, str],
    *,
    stack: tuple[str, ...] = (),
) -> str:
    """Expand ``{{name}}`` references, recursively and with cycle checks."""
    value = "" if text is None else str(text)
    if "{{" not in value and "}}" not in value:
        return value
    if len(stack) >= MAX_REFERENCE_DEPTH:
        raise ValidationError("变量引用层级过深（可能存在循环引用）")

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in stack:
            cycle = " → ".join((*stack, name))
            raise ValidationError(f"变量循环引用：{cycle}")
        if name not in variables:
            raise ValidationError(f"未定义的变量：{name}")
        return render_template(variables[name], variables, stack=(*stack, name))

    rendered = VARIABLE_REF_RE.sub(replace, value)
    if "{{" in rendered or "}}" in rendered:
        raise ValidationError("变量引用格式不正确，请使用 {{变量名}}")
    return rendered


def validate_variable_definitions(variables: Mapping[str, str]) -> None:
    """Reject variable values that reference missing or cyclic variables."""
    for name, value in variables.items():
        try:
            render_template(value, variables, stack=(name,))
        except ValidationError as exc:
            raise ValidationError(f"变量 {name} 定义无效：{exc}") from None


def dump_variables(variables: Mapping[str, str]) -> str:
    return json.dumps(dict(variables), ensure_ascii=False)


def variables_from_settings(settings: Mapping[str, str]) -> dict[str, str]:
    text = str(settings.get("global_variables") or "{}")
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError("全局变量数据格式损坏") from None
    return normalize_variables(raw)
