"""Flask routes and REST API."""

from __future__ import annotations

from typing import Any

from flask import Flask, jsonify, render_template, request

from .connectivity import collect_domain_statuses
from .db import Database
from .lucky_client import LuckyError
from .natfrp_client import NatfrpError
from .sync import SyncEngine
from .templating import (
    SETTINGS_FIELD_LABELS,
    SETTINGS_TEMPLATE_FIELDS,
    encode_templates,
    parse_settings_templates,
    resolve_mapping_payload,
    resolve_mapping_record,
)
from .validation import (
    ValidationError,
    normalize_base_url,
    normalize_listen_port,
    normalize_natfrp_node,
    normalize_natfrp_tunnel_type,
    normalize_service_config_path,
    normalize_service_container,
    parse_bool,
    validate_natfrp_service_settings,
)
from .variables import (
    dump_variables,
    has_template_syntax,
    normalize_variables,
    render_template as render_variable_template,
    validate_variable_definitions,
    variables_from_settings,
)


def _json_object() -> dict[str, Any]:
    """Return the request JSON body as a dict, rejecting malformed bodies."""
    payload = request.get_json(silent=True)
    if payload is None:
        if request.get_data(cache=True).strip():
            raise ValidationError("请求体不是合法的 JSON")
        return {}
    if not isinstance(payload, dict):
        raise ValidationError("请求体必须是 JSON 对象")
    return payload


def _mask_token(token: str) -> str:
    token = token or ""
    if not token:
        return ""
    if len(token) <= 8:
        return "••••"
    return f"{token[:3]}…{token[-4:]}"


def _setting_flag(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def serialize_settings(settings: dict[str, str]) -> dict[str, Any]:
    lucky_account = settings.get("lucky_account", "")
    lucky_password = settings.get("lucky_password", "")
    lucky_twofa = settings.get("lucky_twofa_code", "")
    natfrp_token = settings.get("natfrp_token", "")
    service_enabled = _setting_flag(settings.get("natfrp_service_enabled", "0"))
    service_container = (
        settings.get("natfrp_service_container", "natfrp-service")
        or "natfrp-service"
    )
    service_config_path = settings.get(
        "natfrp_service_config_path", "/config/natfrp/config.json"
    )
    service_configured = bool(
        service_enabled and service_container and service_config_path
    )
    return {
        "lucky_base_url": settings.get("lucky_base_url", ""),
        "lucky_account": lucky_account,
        "lucky_password_set": bool(lucky_password),
        "lucky_password_hint": _mask_token(lucky_password),
        "lucky_twofa_set": bool(lucky_twofa),
        "lucky_configured": bool(lucky_account and lucky_password),
        "lucky_rule_key": settings.get("lucky_rule_key", ""),
        "lucky_listen_port": settings.get("lucky_listen_port", ""),
        "lucky_ddns_task_key": settings.get("lucky_ddns_task_key", ""),
        "natfrp_base_url": settings.get("natfrp_base_url", ""),
        "natfrp_token_set": bool(natfrp_token),
        "natfrp_token_hint": _mask_token(natfrp_token),
        "natfrp_tunnel_node": settings.get("natfrp_tunnel_node", ""),
        "natfrp_tunnel_type": settings.get("natfrp_tunnel_type", "https") or "https",
        "natfrp_service_enabled": service_enabled,
        "natfrp_service_container": service_container,
        "natfrp_service_config_path": service_config_path,
        "natfrp_service_configured": service_configured,
        "templates": parse_settings_templates(settings),
    }


def _resolve_settings_templates(
    payload: dict[str, Any],
    variables: dict[str, str],
    existing_templates: dict[str, str],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Render templated setting fields and keep their raw templates."""
    resolved = dict(payload)
    templates = dict(existing_templates)
    for field in SETTINGS_TEMPLATE_FIELDS:
        if field not in payload:
            continue
        raw = payload.get(field)
        text = "" if raw is None else str(raw)
        if has_template_syntax(text):
            label = SETTINGS_FIELD_LABELS.get(field, field)
            try:
                resolved[field] = render_variable_template(text, variables)
            except ValidationError as exc:
                raise ValidationError(f"{label}模板解析失败：{exc}") from None
            templates[field] = text
        else:
            templates.pop(field, None)
    return resolved, templates


def _build_settings_updates(
    current: dict[str, str], payload: dict[str, Any]
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    credentials_changed = False
    if "lucky_base_url" in payload:
        new_base = normalize_base_url(
            payload.get("lucky_base_url"), "Lucky 地址", current["lucky_base_url"]
        )
        updates["lucky_base_url"] = new_base
        if new_base != current["lucky_base_url"]:
            credentials_changed = True
    if "natfrp_base_url" in payload:
        updates["natfrp_base_url"] = normalize_base_url(
            payload.get("natfrp_base_url"),
            "natfrp 地址",
            current["natfrp_base_url"],
        )
    if "lucky_rule_key" in payload:
        updates["lucky_rule_key"] = str(payload.get("lucky_rule_key") or "").strip()[:120]
    if "lucky_listen_port" in payload:
        updates["lucky_listen_port"] = normalize_listen_port(
            payload.get("lucky_listen_port")
        )
    if "lucky_ddns_task_key" in payload:
        updates["lucky_ddns_task_key"] = (
            str(payload.get("lucky_ddns_task_key") or "").strip()[:120]
        )
    if "natfrp_tunnel_node" in payload:
        updates["natfrp_tunnel_node"] = normalize_natfrp_node(
            payload.get("natfrp_tunnel_node")
        )
    if "natfrp_tunnel_type" in payload:
        updates["natfrp_tunnel_type"] = normalize_natfrp_tunnel_type(
            payload.get("natfrp_tunnel_type")
        )

    service_keys_updated = False
    if "natfrp_service_enabled" in payload:
        updates["natfrp_service_enabled"] = (
            "1"
            if parse_bool(
                payload.get("natfrp_service_enabled"), "natfrp 启动器同步开关"
            )
            else "0"
        )
        service_keys_updated = True
    if "natfrp_service_container" in payload:
        updates["natfrp_service_container"] = normalize_service_container(
            payload.get("natfrp_service_container")
        )
        service_keys_updated = True
    if "natfrp_service_config_path" in payload:
        updates["natfrp_service_config_path"] = normalize_service_config_path(
            payload.get("natfrp_service_config_path")
        )
        service_keys_updated = True
    if payload.get("clear_lucky_credentials"):
        updates.update(
            {
                "lucky_account": "",
                "lucky_password": "",
                "lucky_twofa_code": "",
                "lucky_admin_token": "",
            }
        )
        credentials_changed = True
    else:
        if "lucky_account" in payload:
            account = str(payload.get("lucky_account") or "").strip()[:120]
            updates["lucky_account"] = account
            if account != current["lucky_account"]:
                credentials_changed = True
        if payload.get("clear_lucky_password"):
            updates["lucky_password"] = ""
            credentials_changed = True
        elif (
            isinstance(payload.get("lucky_password"), str)
            and payload["lucky_password"].strip()
        ):
            password = payload["lucky_password"]
            updates["lucky_password"] = password
            if password != current["lucky_password"]:
                credentials_changed = True
        if payload.get("clear_lucky_twofa"):
            updates["lucky_twofa_code"] = ""
            credentials_changed = True
        elif (
            isinstance(payload.get("lucky_twofa_code"), str)
            and payload["lucky_twofa_code"].strip()
        ):
            twofa = payload["lucky_twofa_code"].strip()
            updates["lucky_twofa_code"] = twofa
            if twofa != current["lucky_twofa_code"]:
                credentials_changed = True
    if payload.get("clear_lucky_session"):
        updates["lucky_admin_token"] = ""
    if credentials_changed:
        # Cached session must not survive credential/base URL changes.
        updates["lucky_admin_token"] = ""

    if payload.get("clear_natfrp_token"):
        updates["natfrp_token"] = ""
    elif isinstance(payload.get("natfrp_token"), str) and payload["natfrp_token"].strip():
        updates["natfrp_token"] = payload["natfrp_token"].strip()
    if service_keys_updated:
        validate_natfrp_service_settings({**current, **updates})
    if "natfrp_service_enabled" in payload and updates.get("natfrp_service_enabled") == "0":
        # Do not retry a launcher update after the user explicitly disables it.
        updates["natfrp_service_pending"] = "0"
    return updates


def register_routes(app: Flask, db: Database, engine: SyncEngine) -> None:
    # ---------------------------------------------------------------------- UI
    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    # ------------------------------------------------------------------ health
    @app.get("/api/health")
    def health() -> Any:
        return jsonify({"ok": True, "service": "natfrp-lucky-manager"})

    # ---------------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings() -> Any:
        return jsonify(serialize_settings(db.get_settings()))

    @app.put("/api/settings")
    def put_settings() -> Any:
        payload = _json_object()
        current = db.get_settings()
        variables = variables_from_settings(current)
        resolved, templates = _resolve_settings_templates(
            payload, variables, parse_settings_templates(current)
        )
        updates = _build_settings_updates(current, resolved)
        updates["variable_templates"] = encode_templates(templates)
        settings = db.update_settings(updates)
        return jsonify(serialize_settings(settings))

    @app.get("/api/variables")
    def get_variables() -> Any:
        variables = variables_from_settings(db.get_settings())
        return jsonify(
            {
                "items": [
                    {"name": name, "value": value}
                    for name, value in variables.items()
                ],
                "variables": variables,
            }
        )

    @app.put("/api/variables")
    def put_variables() -> Any:
        payload = _json_object()
        if "items" in payload:
            raw_variables = payload.get("items")
        elif "variables" in payload:
            raw_variables = payload.get("variables")
        else:
            raw_variables = payload
        new_variables = normalize_variables(raw_variables)
        validate_variable_definitions(new_variables)

        current = db.get_settings()
        existing_templates = parse_settings_templates(current)
        settings_updates: dict[str, Any] = {}
        templates = dict(existing_templates)
        if templates:
            resolved, templates = _resolve_settings_templates(
                dict(templates), new_variables, templates
            )
            settings_updates = _build_settings_updates(current, resolved)

        mapping_updates: list[tuple[int, dict[str, Any]]] = []
        for mapping in db.list_mappings():
            values = resolve_mapping_record(mapping, new_variables)
            if values is not None:
                mapping_updates.append((int(mapping["id"]), values))

        settings_updates["global_variables"] = dump_variables(new_variables)
        settings_updates["variable_templates"] = encode_templates(templates)
        settings = db.update_settings(settings_updates)
        for mapping_id, values in mapping_updates:
            db.update_mapping(mapping_id, values)
        return jsonify(
            {
                "items": [
                    {"name": name, "value": value}
                    for name, value in new_variables.items()
                ],
                "variables": new_variables,
                "updated_mapping_count": len(mapping_updates),
                "settings": serialize_settings(settings),
            }
        )

    @app.post("/api/providers/test/<provider>")
    def test_provider(provider: str) -> Any:
        if provider == "lucky":
            return jsonify(engine.test_lucky())
        if provider == "natfrp":
            return jsonify(engine.test_natfrp())
        if provider == "natfrp-service":
            return jsonify(engine.test_natfrp_service())
        return jsonify({"ok": False, "error": "未知的提供方"}), 404

    @app.get("/api/lucky/listeners")
    def lucky_listeners() -> Any:
        return jsonify({"items": engine.list_lucky_listeners()})

    @app.get("/api/natfrp/nodes")
    def natfrp_nodes() -> Any:
        return jsonify({"items": engine.list_natfrp_nodes()})

    @app.get("/api/lucky/ddns-tasks")
    def lucky_ddns_tasks() -> Any:
        return jsonify({"items": engine.list_lucky_ddns_tasks()})

    @app.get("/api/natfrp/groups")
    def natfrp_groups() -> Any:
        return jsonify(engine.natfrp_groups_data())

    @app.get("/api/domains/status")
    def domain_statuses() -> Any:
        return jsonify(collect_domain_statuses(db.list_mappings()))

    # ---------------------------------------------------------------- mappings
    @app.post("/api/mappings/import")
    def import_mappings() -> Any:
        return jsonify(engine.import_existing())

    @app.get("/api/mappings")
    def list_mappings() -> Any:
        return jsonify({"items": db.list_mappings()})

    @app.post("/api/mappings")
    def create_mapping() -> Any:
        payload = _json_object()
        auto_sync = parse_bool(payload.get("auto_sync", True), "auto_sync", default=True)
        variables = variables_from_settings(db.get_settings())
        values = resolve_mapping_payload(payload, None, variables)
        mapping = db.create_mapping(values)
        sync_result = None
        pool: dict[str, Any] = {}
        if auto_sync:
            outcome = engine.sync_mapping(mapping["id"])
            mapping = outcome["mapping"]
            sync_result = outcome["sync"]
            pool = {
                "natfrp": outcome.get("natfrp"),
                "ddns": outcome.get("ddns"),
                "service": outcome.get("service"),
            }
        return jsonify({"mapping": mapping, "sync": sync_result, **pool}), 201

    @app.get("/api/mappings/<int:mapping_id>")
    def get_mapping(mapping_id: int) -> Any:
        mapping = db.get_mapping(mapping_id)
        if mapping is None:
            return jsonify({"error": "映射不存在"}), 404
        return jsonify({"mapping": mapping})

    @app.put("/api/mappings/<int:mapping_id>")
    def update_mapping(mapping_id: int) -> Any:
        existing = db.get_mapping(mapping_id)
        if existing is None:
            return jsonify({"error": "映射不存在"}), 404
        payload = _json_object()
        auto_sync = parse_bool(payload.get("auto_sync", True), "auto_sync", default=True)
        variables = variables_from_settings(db.get_settings())
        values = resolve_mapping_payload(payload, existing, variables)
        updated = db.update_mapping(mapping_id, values)
        if updated is None:
            return jsonify({"error": "映射不存在"}), 404
        sync_result = None
        pool: dict[str, Any] = {}
        if auto_sync:
            outcome = engine.sync_mapping(mapping_id)
            updated = outcome["mapping"]
            sync_result = outcome["sync"]
            pool = {
                "natfrp": outcome.get("natfrp"),
                "ddns": outcome.get("ddns"),
                "service": outcome.get("service"),
            }
        return jsonify({"mapping": updated, "sync": sync_result, **pool})

    @app.delete("/api/mappings/<int:mapping_id>")
    def delete_mapping(mapping_id: int) -> Any:
        mapping = db.get_mapping(mapping_id)
        if mapping is None:
            return jsonify({"error": "映射不存在"}), 404
        # Disabling triggers cleanup of both providers first. If any remote
        # cleanup fails, keep the disabled record so the user can retry.
        db.update_mapping(mapping_id, {"enabled": 0})
        outcome = engine.sync_mapping(mapping_id)
        sync_result = outcome["sync"]
        if sync_result["status"] != "success":
            return (
                jsonify(
                    {
                        "error": "远端配置清理失败，映射未删除，请修正后重试",
                        "mapping": outcome["mapping"],
                        "sync": sync_result,
                        "natfrp": outcome.get("natfrp"),
                        "ddns": outcome.get("ddns"),
                        "service": outcome.get("service"),
                    }
                ),
                409,
            )
        db.delete_mapping(mapping_id)
        return jsonify(
            {
                "deleted": True,
                "sync": sync_result,
                "natfrp": outcome.get("natfrp"),
                "ddns": outcome.get("ddns"),
                "service": outcome.get("service"),
            }
        )

    @app.post("/api/mappings/<int:mapping_id>/sync")
    def sync_mapping(mapping_id: int) -> Any:
        try:
            outcome = engine.sync_mapping(mapping_id)
        except LookupError:
            return jsonify({"error": "映射不存在"}), 404
        return jsonify(
            {
                "mapping": outcome["mapping"],
                "sync": outcome["sync"],
                "natfrp": outcome.get("natfrp"),
                "ddns": outcome.get("ddns"),
                "service": outcome.get("service"),
            }
        )

    @app.post("/api/sync")
    def sync_all() -> Any:
        return jsonify(engine.sync_all())

    @app.get("/api/logs")
    def logs() -> Any:
        try:
            limit = int(request.args.get("limit", "100"))
        except ValueError:
            limit = 100
        return jsonify({"items": db.list_logs(limit)})

    # ------------------------------------------------------------ error handling
    def _wants_json() -> bool:
        return request.path.startswith("/api/")

    @app.errorhandler(ValidationError)
    def handle_validation(exc: ValidationError) -> Any:
        return jsonify({"error": str(exc)}), 400

    @app.errorhandler(LuckyError)
    def handle_lucky(exc: LuckyError) -> Any:
        return jsonify({"error": str(exc)}), 502

    @app.errorhandler(NatfrpError)
    def handle_natfrp(exc: NatfrpError) -> Any:
        return jsonify({"error": str(exc)}), 502

    @app.errorhandler(404)
    def handle_404(exc: Any) -> Any:
        if _wants_json():
            return jsonify({"error": "接口不存在"}), 404
        return exc

    @app.errorhandler(405)
    def handle_405(exc: Any) -> Any:
        if _wants_json():
            return jsonify({"error": "请求方法不支持"}), 405
        return exc

    @app.errorhandler(500)
    def handle_500(exc: Any) -> Any:
        if _wants_json():
            return jsonify({"error": "服务器内部错误，请查看服务端日志"}), 500
        return exc
