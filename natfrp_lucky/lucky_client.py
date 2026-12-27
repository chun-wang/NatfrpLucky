"""Lucky API client.

Lucky 3.x logs in with ``GET /api/login/challenge`` followed by an RSA-encrypted
``POST /api/login``; older Lucky versions (including the plaintext flow in
``lucky_app_api.md``) accept a direct account/password ``POST /api/login``.
Both flows yield a session token sent as the ``Lucky-Admin-Token`` header on
every API request.

Only the endpoints needed for managing reverse-proxy sub-routes are implemented:
``GET /api/webservice/rules``, ``GET/PUT /api/webservice/rule/{key}``.  Lucky 3.x
stores a sub-route's domains in ``Domains`` and its upstreams in ``Locations``;
Lucky 2.x used ``Locations`` for domains and ``ProxyPass`` for the upstream.
"""

from __future__ import annotations

import copy
import secrets
import uuid
from typing import Any, Callable
from urllib.parse import quote

import requests

from .lucky_crypto import encrypt_login_payload
from .validation import ValidationError, normalize_domain

ROUTE_LIST_KEYS = ("ProxyList", "SubRuleList", "SubRules", "Routes", "RouteList")


class LuckyError(Exception):
    """Any failure while talking to Lucky."""


def _get_ci(obj: dict[str, Any], name: str, default: Any = None) -> Any:
    """Case-insensitive dict lookup (Lucky field casing varies by version)."""
    if not isinstance(obj, dict):
        return default
    if name in obj:
        return obj[name]
    lowered = name.lower()
    for key, value in obj.items():
        if str(key).lower() == lowered:
            return value
    return default


def _set_ci(obj: dict[str, Any], name: str, value: Any) -> None:
    """Set a field preserving the existing key casing when present."""
    if not isinstance(obj, dict):
        raise LuckyError("Lucky 返回了非对象数据")
    lowered = name.lower()
    for key in list(obj.keys()):
        if str(key).lower() == lowered:
            obj[key] = value
            return
    obj[name] = value


def _route_list_key(rule: dict[str, Any]) -> str | None:
    for candidate in ROUTE_LIST_KEYS:
        value = _get_ci(rule, candidate)
        if isinstance(value, list):
            # Return the actual key as it appears in the rule.
            for key in rule:
                if str(key).lower() == candidate.lower():
                    return key
    return None


def _route_key_of(route: dict[str, Any]) -> str:
    value = _get_ci(route, "Key")
    if value is None:
        value = _get_ci(route, "RuleKey")
    if value is None:
        value = _get_ci(route, "RouteKey")
    return str(value) if value is not None else ""


def _route_locations(route: dict[str, Any]) -> list[str]:
    locations = _get_ci(route, "Locations")
    if locations is None:
        locations = _get_ci(route, "Location")
    if locations is None:
        return []
    if isinstance(locations, str):
        return [part.strip() for part in locations.replace(",", "\n").splitlines() if part.strip()]
    if isinstance(locations, (list, tuple)):
        return [str(item).strip() for item in locations if str(item).strip()]
    return []


def _rule_key_of(rule: dict[str, Any]) -> str:
    value = _get_ci(rule, "RuleKey")
    if value is None:
        value = _get_ci(rule, "Key")
    return str(value) if value is not None else ""


def _rule_enabled(rule: dict[str, Any]) -> bool:
    value = _get_ci(rule, "Enable", True)
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "off", "no")
    return bool(value)


def _rule_tls(rule: dict[str, Any]) -> bool:
    for field in ("EnableTLS", "TLS", "EnableHttps"):
        value = _get_ci(rule, field)
        if value is not None:
            if isinstance(value, str):
                return value.strip().lower() not in ("false", "0", "off", "no", "")
            return bool(value)
    return False


def _rule_port(rule: dict[str, Any]) -> int | None:
    value = _get_ci(rule, "ListenPort")
    if value is None:
        value = _get_ci(rule, "Port")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _route_domains(route: dict[str, Any]) -> list[str]:
    """Return the domains a route matches.

    Lucky 3.x keeps them in ``Domains``; the older schema kept them in
    ``Locations`` (where 3.x stores upstream targets instead).
    """
    domains = _get_ci(route, "Domains")
    if domains is not None:
        if isinstance(domains, str):
            return [
                part.strip()
                for part in domains.replace(",", "\n").splitlines()
                if part.strip()
            ]
        if isinstance(domains, (list, tuple)):
            return [str(item).strip() for item in domains if str(item).strip()]
        return []
    return _route_locations(route)


def _route_is_modern(route: dict[str, Any]) -> bool:
    """Whether a route uses Lucky 3.x's ``WebServiceType``/``Domains`` schema."""
    if not isinstance(route, dict):
        return False
    lowered = {str(key).lower() for key in route}
    return "webservicetype" in lowered or "domains" in lowered


def _rule_uses_modern_routes(rule: dict[str, Any], routes: list[Any]) -> bool:
    if any(_route_is_modern(route) for route in routes):
        return True
    return _route_is_modern(_get_ci(rule, "DefaultProxy", {}))


def _route_matches_domain(route: dict[str, Any], domains: list[str]) -> bool:
    wanted = {d.lower().rstrip(".") for d in domains}
    for domain in _route_domains(route):
        try:
            normalized = normalize_domain(domain)
        except ValidationError:
            continue
        if normalized in wanted:
            return True
    return False


def _extract_error(payload: Any) -> str:
    if isinstance(payload, dict):
        for field in ("msg", "message", "error", "retMsg"):
            value = payload.get(field)
            if value:
                return str(value)
    if payload:
        return str(payload)[:300]
    return ""


def _ret_code(payload: Any) -> int | str | None:
    """Return Lucky's ``ret`` as an int when possible."""
    if not isinstance(payload, dict) or "ret" not in payload:
        return None
    value = payload.get("ret")
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            return text
    return value


def _is_success(payload: Any) -> bool:
    code = _ret_code(payload)
    if code is None:
        return True
    return code == 0


def _is_auth_failure(status_code: int, payload: Any) -> bool:
    return status_code == 401 or _ret_code(payload) == -1


def _extract_login_token(payload: Any, response: Any) -> str:
    """Find the login token in the common response shapes used by Lucky."""
    candidates: list[Any] = []
    if isinstance(payload, str):
        candidates.append(payload)
    elif isinstance(payload, dict):
        for key in ("token", "Token", "AdminToken", "LuckyAdminToken"):
            candidates.append(payload.get(key))
        data = payload.get("data")
        if isinstance(data, str):
            candidates.append(data)
        elif isinstance(data, dict):
            for key in ("token", "Token", "AdminToken", "LuckyAdminToken"):
                candidates.append(data.get(key))
    headers = getattr(response, "headers", None) or {}
    for key, value in headers.items():
        if str(key).lower() == "lucky-admin-token":
            candidates.append(value)
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


class LuckyClient:
    def __init__(
        self,
        base_url: str,
        account: str = "",
        password: str = "",
        twofa_code: str = "",
        *,
        token: str = "",
        timeout: float = 15.0,
        on_token: Callable[[str], None] | None = None,
    ):
        self.base_url = (base_url or "http://127.0.0.1:16601").rstrip("/")
        self.account = (account or "").strip()
        self.password = password or ""
        self.twofa_code = (twofa_code or "").strip()
        self.token = (token or "").strip()
        self.timeout = timeout
        self.on_token = on_token

    # ------------------------------------------------------------------ transport
    def _remember_token(self, token: str) -> None:
        self.token = token.strip()
        if self.on_token and self.token:
            self.on_token(self.token)

    @staticmethod
    def _challenge_headers(session_id: str) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Lucky-Login-Session": session_id,
            "User-Agent": "natfrp-lucky-manager/1.0",
        }

    def _login_challenge(self) -> str | None:
        """Log in using Lucky 3.x's challenge + RSA flow.

        Returns ``None`` when the challenge endpoint is absent (Lucky 2.x), so
        the caller can fall back to the plaintext login documented in
        ``lucky_app_api.md``.
        """
        session_id = secrets.token_hex(32)
        headers = self._challenge_headers(session_id)
        challenge_url = self.base_url + "/api/login/challenge"
        try:
            response = requests.request(
                "GET", challenge_url, headers=headers, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise LuckyError(f"无法连接 Lucky（{self.base_url}）：{exc}") from exc
        if response.status_code in (404, 405):
            return None
        try:
            challenge = response.json()
        except ValueError:
            raise LuckyError(
                f"Lucky 登录初始化返回了非 JSON 内容（HTTP {response.status_code}）："
                f"{response.text[:200]}"
            ) from None
        if response.status_code >= 400:
            error = _extract_error(challenge)
            raise LuckyError(
                f"Lucky 登录初始化失败（HTTP {response.status_code}）："
                f"{error or '请求失败'}"
            )
        if not isinstance(challenge, dict) or not _is_success(challenge):
            error = _extract_error(challenge) or "请求失败"
            raise LuckyError(f"Lucky 登录初始化失败：{error}")
        challenge_id = challenge.get("challengeId")
        nonce = challenge.get("nonce")
        public_key = challenge.get("publicKey")
        if not challenge_id or not nonce or not public_key:
            raise LuckyError(
                "Lucky 登录初始化响应缺少 challengeId / nonce / publicKey"
            )
        try:
            cipher_text = encrypt_login_payload(
                {
                    "account": self.account,
                    "password": self.password,
                    "twoFA": self.twofa_code,
                    "challengeId": challenge_id,
                    "nonce": nonce,
                },
                str(public_key),
            )
        except ValueError as exc:
            raise LuckyError(f"Lucky 登录 challenge 数据无效：{exc}") from exc

        try:
            response = requests.request(
                "POST",
                self.base_url + "/api/login",
                headers=headers,
                json={"challengeId": challenge_id, "cipherText": cipher_text},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LuckyError(f"无法连接 Lucky（{self.base_url}）：{exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            raise LuckyError(
                f"Lucky 登录返回了非 JSON 内容（HTTP {response.status_code}）："
                f"{response.text[:200]}"
            ) from None
        if response.status_code >= 400:
            error = _extract_error(payload)
            raise LuckyError(
                f"Lucky 登录失败（HTTP {response.status_code}）：{error or '请求失败'}"
            )
        if isinstance(payload, dict) and not _is_success(payload):
            error = _extract_error(payload) or "账号、密码或验证码不正确"
            raise LuckyError(f"Lucky 登录失败：{error}")
        token = _extract_login_token(payload, response)
        if not token:
            raise LuckyError("Lucky 登录成功但响应中没有找到 Token")
        return token

    def _login_legacy(self) -> str:
        """Log in the way documented in ``lucky_app_api.md`` (Lucky 2.x)."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "natfrp-lucky-manager/1.0",
        }
        body = {
            "Account": self.account,
            "Password": self.password,
            "TwoFACode": self.twofa_code,
        }
        try:
            response = requests.request(
                "POST",
                self.base_url + "/api/login",
                headers=headers,
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LuckyError(f"无法连接 Lucky（{self.base_url}）：{exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            raise LuckyError(
                f"Lucky 登录返回了非 JSON 内容（HTTP {response.status_code}）："
                f"{response.text[:200]}"
            ) from None
        if response.status_code >= 400:
            error = _extract_error(payload)
            raise LuckyError(
                f"Lucky 登录失败（HTTP {response.status_code}）：{error or '请求失败'}"
            )
        if isinstance(payload, dict) and not _is_success(payload):
            error = _extract_error(payload) or "账号、密码或验证码不正确"
            raise LuckyError(f"Lucky 登录失败：{error}")
        token = _extract_login_token(payload, response)
        if not token:
            raise LuckyError("Lucky 登录成功但响应中没有找到 Token")
        return token

    def login(self) -> str:
        """Log in with the administrator credentials and return a session token.

        Lucky 3.x uses a challenge + RSA encrypted login; older Lucky versions
        use the plaintext login in the bundled API document.  The challenge
        endpoint is probed first and the legacy flow is used only when that
        endpoint is unavailable (HTTP 404/405).
        """
        if not self.account or not self.password:
            raise LuckyError("尚未配置 Lucky 管理员账号或密码")
        token = self._login_challenge()
        if token is None:
            token = self._login_legacy()
        self._remember_token(token)
        return token

    def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        _retried: bool = False,
    ) -> Any:
        if not self.token:
            self.login()
        headers = {
            "Lucky-Admin-Token": self.token,
            "Accept": "application/json",
            "User-Agent": "natfrp-lucky-manager/1.0",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = requests.request(
                method,
                self.base_url + path,
                headers=headers,
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LuckyError(f"无法连接 Lucky（{self.base_url}）：{exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            if response.status_code == 401 and not _retried:
                self.token = ""
                self.login()
                return self._request(method, path, body, _retried=True)
            raise LuckyError(
                f"Lucky 返回了非 JSON 内容（HTTP {response.status_code}）："
                f"{response.text[:200]}"
            ) from None
        if _is_auth_failure(response.status_code, payload) and not _retried:
            # Session expired (or Lucky was restarted): log in again once.
            self.token = ""
            self.login()
            return self._request(method, path, body, _retried=True)
        error = _extract_error(payload)
        if response.status_code >= 400:
            raise LuckyError(f"Lucky 返回 HTTP {response.status_code}：{error or '请求失败'}")
        if isinstance(payload, dict) and not _is_success(payload):
            ret = payload.get("ret")
            raise LuckyError(f"Lucky 拒绝请求（ret={ret}）：{error or '请求失败'}")
        return payload

    # -------------------------------------------------------------------- reading
    @staticmethod
    def _find_rule_list(payload: Any) -> list[Any] | None:
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            return None
        candidates: list[Any] = []
        if "data" in payload:
            candidates.append(payload["data"])
        for key in ("ruleList", "RuleList", "rules", "Rules", "list", "items"):
            value = _get_ci(payload, key)
            if value is not None:
                candidates.append(value)
        for candidate in candidates:
            if isinstance(candidate, list):
                return candidate
            if isinstance(candidate, dict):
                for key in (
                    "ruleList",
                    "RuleList",
                    "rules",
                    "Rules",
                    "list",
                    "items",
                ):
                    value = _get_ci(candidate, key)
                    if isinstance(value, list):
                        return value
        return None

    def get_rules(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/api/webservice/rules")
        data = self._find_rule_list(payload)
        if data is None:
            raise LuckyError("Lucky /api/webservice/rules 返回格式无法识别")
        return [rule for rule in data if isinstance(rule, dict)]

    def get_rule(self, rule_key: str) -> dict[str, Any]:
        payload = self._request(
            "GET", f"/api/webservice/rule/{quote(str(rule_key), safe='')}"
        )
        data: Any = payload
        if isinstance(payload, dict):
            for key in ("rule", "data", "result"):
                if key not in payload:
                    continue
                value = payload[key]
                if isinstance(value, dict):
                    data = value
                    break
                if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
                    data = value[0]
                    break
        if isinstance(data, dict):
            nested = data.get("rule")
            if (
                isinstance(nested, dict)
                and _route_list_key(data) is None
                and "RuleKey" not in data
                and "Key" not in data
            ):
                data = nested
        if not isinstance(data, dict):
            raise LuckyError("Lucky 规则详情返回格式无法识别")
        return data

    def list_listeners(self) -> list[dict[str, Any]]:
        rules = self.get_rules()
        listeners = []
        for rule in rules:
            key = _rule_key_of(rule)
            if not key:
                continue
            routes = _get_ci(rule, _route_list_key(rule) or "ProxyList")
            route_count = len(routes) if isinstance(routes, list) else 0
            listeners.append(
                {
                    "rule_key": key,
                    "name": str(_get_ci(rule, "RuleName") or _get_ci(rule, "Name") or ""),
                    "listen_port": _rule_port(rule),
                    "tls": _rule_tls(rule),
                    "enabled": _rule_enabled(rule),
                    "route_count": route_count,
                }
            )
        return listeners

    # --------------------------------------------------------------- DDNS tasks
    def list_ddns_tasks(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/api/ddnstasklist")
        data: Any = payload
        if isinstance(payload, dict):
            for key in ("data", "tasks", "list", "items", "TaskList", "taskList"):
                if key in payload:
                    data = payload[key]
                    break
        if isinstance(data, dict):
            for key in ("data", "tasks", "list", "items", "TaskList", "taskList"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if not isinstance(data, list):
            raise LuckyError("Lucky /api/ddnstasklist 返回格式无法识别")
        return [task for task in data if isinstance(task, dict)]

    def get_ddns_task(self, task_key: str) -> dict[str, Any]:
        payload = self._request(
            "GET", f"/api/ddns/task/{quote(str(task_key), safe='')}"
        )
        if isinstance(payload, dict):
            for key in ("task", "data", "result"):
                value = payload.get(key)
                if isinstance(value, dict):
                    nested = value.get("task")
                    if isinstance(nested, dict) and "Records" not in value:
                        value = nested
                    return value
        raise LuckyError("Lucky DDNS 任务详情返回格式无法识别")

    def save_ddns_task(self, task_key: str, task: dict[str, Any]) -> Any:
        return self._request(
            "PUT",
            f"/api/ddns?key={quote(str(task_key), safe='')}",
            body=task,
        )

    def trigger_ddns_sync(self, task_key: str) -> Any:
        return self._request(
            "GET", f"/api/ddns/manualSync/{quote(str(task_key), safe='')}"
        )

    def list_reverse_proxy_routes(
        self,
        preferred_rule_key: str = "",
        preferred_port: str = "",
        existing_rule_key: str = "",
    ) -> dict[str, Any]:
        """Read the routes of the selected listener without changing Lucky."""
        rules = self.get_rules()
        rule = self._select_listener(
            rules,
            preferred_rule_key=preferred_rule_key,
            preferred_port=preferred_port,
            existing_rule_key=existing_rule_key,
        )
        route_key = _route_list_key(rule)
        raw_routes = (
            _get_ci(rule, route_key) if route_key else _get_ci(rule, "ProxyList")
        )
        routes = (
            [copy.deepcopy(route) for route in raw_routes if isinstance(route, dict)]
            if isinstance(raw_routes, list)
            else []
        )
        return {
            "rule_key": _rule_key_of(rule),
            "listener_name": str(
                _get_ci(rule, "RuleName") or _get_ci(rule, "Name") or ""
            ),
            "listen_port": _rule_port(rule),
            "tls": _rule_tls(rule),
            "routes": routes,
        }

    def test_connection(self) -> dict[str, Any]:
        rules = self.get_rules()
        return {
            "ok": True,
            "message": f"Lucky 连接成功，共发现 {len(rules)} 个 Web 服务规则",
            "rule_count": len(rules),
        }

    # ------------------------------------------------------------------- selection
    def _select_listener(
        self,
        rules: list[dict[str, Any]],
        preferred_rule_key: str = "",
        preferred_port: str = "",
        existing_rule_key: str = "",
    ) -> dict[str, Any]:
        def by_key(key: str, require_enabled: bool = True) -> dict[str, Any] | None:
            for rule in rules:
                if _rule_key_of(rule) == key:
                    if require_enabled and not _rule_enabled(rule):
                        return None
                    return rule
            return None

        if preferred_rule_key:
            rule = by_key(preferred_rule_key)
            if rule is None:
                raise LuckyError(
                    f"未找到已启用的 Lucky 监听器「{preferred_rule_key}」，请检查配置"
                )
            return rule

        if preferred_port:
            try:
                port = int(preferred_port)
            except (TypeError, ValueError):
                port = None
            if port is not None:
                for rule in rules:
                    if _rule_enabled(rule) and _rule_port(rule) == port:
                        return rule
                raise LuckyError(f"未找到监听端口为 {port} 的已启用 Lucky 监听器")

        if existing_rule_key:
            rule = by_key(existing_rule_key)
            if rule is not None:
                return rule

        enabled = [rule for rule in rules if _rule_enabled(rule)]
        if not enabled:
            raise LuckyError(
                "Lucky 中没有可用的 Web 服务监听器，请先在 Lucky 中创建反向代理监听器"
            )
        tls = [rule for rule in enabled if _rule_tls(rule)]
        for rule in tls:
            if _rule_port(rule) == 443:
                return rule
        if tls:
            return tls[0]
        with_routes = [
            rule for rule in enabled if isinstance(_get_ci(rule, _route_list_key(rule) or "ProxyList"), list)
        ]
        return with_routes[0] if with_routes else enabled[0]

    def _select_for_removal(
        self,
        rules: list[dict[str, Any]],
        preferred_rule_key: str,
        preferred_port: str,
        existing_rule_key: str,
    ) -> dict[str, Any] | None:
        if existing_rule_key:
            for rule in rules:
                if _rule_key_of(rule) == existing_rule_key:
                    return rule
        try:
            return self._select_listener(rules, preferred_rule_key, preferred_port)
        except LuckyError:
            if preferred_rule_key:
                raise
            return None

    # ------------------------------------------------------------------- mutations
    @staticmethod
    def _new_legacy_route(
        domains: list[str], proxy_target: str, name: str
    ) -> dict[str, Any]:
        """Route shape used by Lucky 2.x (plaintext login era)."""
        return {
            "Key": uuid.uuid4().hex[:16],
            "Enable": True,
            "Locations": list(domains),
            "ProxyPass": proxy_target,
            "ProxyType": "reverseproxy",
            "Remark": name,
            "EnableAccessLog": True,
            "LogLevel": 4,
            "AccessLogMaxNum": 500,
            "WebListShowLastLogMaxCount": 3,
            "ForwardedByClientIP": True,
            "RemoteIPHeaders": ["X-Forwarded-For", "X-Real-IP"],
            "EnableBasicAuth": False,
        }

    @staticmethod
    def _new_modern_route_defaults(
        domains: list[str], proxy_target: str, name: str
    ) -> dict[str, Any]:
        """Minimal Lucky 3.x reverse-proxy route used when no template exists."""
        return {
            "Key": uuid.uuid4().hex[:16],
            "GroupKey": "",
            "Enable": True,
            "Remark": name,
            "WebServiceType": "reverseproxy",
            "Domains": list(domains),
            "Locations": [proxy_target],
            "LocationInsecureSkipVerify": True,
            "EnableAccessLog": True,
            "DisableStatistics": False,
            "LogLevel": 4,
            "AccessLogMaxNum": 256,
            "WafLogMaxNum": 128,
            "WebListShowLastLogMaxCount": 10,
            "ForwardedByClientIP": False,
            "RemoteIPHeaders": ["X-Forwarded-For", "X-Real-IP"],
            "EnableBasicAuth": False,
            "UseRuleGlobalAuthSettings": False,
            "UseTargetHost": False,
            "ProxyType": "",
            "ProxyAddr": "",
            "ProxyUser": "",
            "ProxyPassword": "",
            "OtherParams": {"WebAuth": False},
        }

    def _new_route(
        self,
        rule: dict[str, Any],
        routes: list[Any],
        domains: list[str],
        proxy_target: str,
        name: str,
    ) -> dict[str, Any]:
        """Create a route using the schema of the rule's existing routes.

        Lucky 3.x routes carry a large set of defaults (log limits, WAF, other
        params, ...).  Cloning the rule's ``DefaultProxy`` template — or an
        existing modern route — keeps that shape automatically and makes new
        sub-routes acceptable to newer Lucky releases.  Identity and auth fields
        are reset so the new mapping does not inherit another route's secrets.
        """
        default_proxy = _get_ci(rule, "DefaultProxy")
        template: dict[str, Any] | None = None
        if isinstance(default_proxy, dict) and _route_is_modern(default_proxy):
            template = copy.deepcopy(default_proxy)
        if template is None:
            template = next(
                (
                    copy.deepcopy(candidate)
                    for candidate in routes
                    if _route_is_modern(candidate)
                ),
                None,
            )

        if template is None:
            if _rule_uses_modern_routes(rule, routes):
                return self._new_modern_route_defaults(domains, proxy_target, name)
            return self._new_legacy_route(domains, proxy_target, name)

        template.pop("ProxyPass", None)
        for field, value in (
            ("Key", uuid.uuid4().hex[:16]),
            ("GroupKey", ""),
            ("Enable", True),
            ("Remark", name),
            ("WebServiceType", "reverseproxy"),
            ("Domains", list(domains)),
            ("Locations", [proxy_target]),
            ("LocationInsecureSkipVerify", True),
            ("EnableAccessLog", True),
            ("EnableBasicAuth", False),
            ("BasicAuthRegConf", ""),
            ("BasicAuthUser", ""),
            ("BasicAuthPasswd", ""),
            ("BasicAuthUserList", ""),
            ("BasicAuthMaxLoginErrorCount", 0),
            ("ProxyUser", ""),
            ("ProxyPassword", ""),
            ("UseRuleGlobalAuthSettings", False),
            ("UseTargetHost", False),
        ):
            _set_ci(template, field, value)
        other = _get_ci(template, "OtherParams")
        if isinstance(other, dict):
            if _get_ci(other, "WebAuth") is not None:
                _set_ci(other, "WebAuth", False)
            for field in (
                "OauthClientSecret",
                "OauthClientKey",
                "HttpClientProxyUser",
                "HttpClientProxyPassword",
            ):
                if _get_ci(other, field) is not None:
                    _set_ci(other, field, "")
        return template

    def _save_rule(self, rule_key: str, rule: dict[str, Any]) -> None:
        self._request(
            "PUT",
            f"/api/webservice/rule/{quote(str(rule_key), safe='')}",
            body=rule,
        )

    def apply_route(
        self,
        *,
        name: str,
        domains: list[str],
        proxy_target: str,
        preferred_rule_key: str = "",
        preferred_port: str = "",
        existing_rule_key: str = "",
        existing_route_key: str = "",
    ) -> dict[str, Any]:
        rules = self.get_rules()
        listener = self._select_listener(
            rules,
            preferred_rule_key=preferred_rule_key,
            preferred_port=preferred_port,
            existing_rule_key=existing_rule_key,
        )
        rule_key = _rule_key_of(listener)
        if not rule_key:
            raise LuckyError("选中的 Lucky 监听器缺少 RuleKey")
        rule = self.get_rule(rule_key)
        route_list_key = _route_list_key(rule)
        if route_list_key is None:
            route_list_key = "ProxyList"
            rule[route_list_key] = []
        routes = rule[route_list_key]
        if not isinstance(routes, list):
            raise LuckyError("Lucky 规则的 ProxyList 格式无法识别")
        modern_rule = _rule_uses_modern_routes(rule, routes)

        route_index = None
        route: dict[str, Any] | None = None
        if existing_route_key:
            for index, candidate in enumerate(routes):
                if isinstance(candidate, dict) and _route_key_of(candidate) == existing_route_key:
                    route_index, route = index, candidate
                    break
        if route is None:
            for index, candidate in enumerate(routes):
                if isinstance(candidate, dict) and _route_matches_domain(candidate, domains):
                    route_index, route = index, candidate
                    break

        action = "updated"
        if route is None:
            route = self._new_route(rule, routes, domains, proxy_target, name)
            routes.append(route)
            route_index = len(routes) - 1
            action = "created"

        _set_ci(route, "Enable", True)
        modern_route = _route_is_modern(route) or modern_rule
        if modern_route:
            _set_ci(route, "WebServiceType", "reverseproxy")
            _set_ci(route, "Domains", list(domains))
            _set_ci(route, "Locations", [proxy_target])
            _set_ci(route, "Remark", name)
            # 2.x-only field; leaving it on a 3.x route has no meaning.
            for stale_key in [key for key in route if str(key).lower() == "proxypass"]:
                route.pop(stale_key, None)
        else:
            _set_ci(route, "Locations", list(domains))
            _set_ci(route, "ProxyPass", proxy_target)
            _set_ci(route, "ProxyType", "reverseproxy")
            _set_ci(route, "Remark", name)
        if not _route_key_of(route):
            _set_ci(route, "Key", uuid.uuid4().hex[:16])
        route_key = _route_key_of(route)

        self._save_rule(rule_key, rule)

        result: dict[str, Any] = {
            "action": action,
            "rule_key": rule_key,
            "route_key": route_key,
            "listener_name": str(_get_ci(listener, "RuleName") or ""),
            "listen_port": _rule_port(listener),
            "message": (
                f"Lucky 路由已{'创建' if action == 'created' else '更新'}：" 
                f"{', '.join(domains)} → {proxy_target}"
            ),
        }

        # If the listener changed, try to clean up the old route.
        if existing_rule_key and existing_rule_key != rule_key:
            try:
                old_rules = self.get_rules()
                old_listener = self._select_for_removal(
                    old_rules, "", "", existing_rule_key
                )
                if old_listener is not None:
                    self._remove_route_from_listener(
                        _rule_key_of(old_listener),
                        existing_route_key,
                        domains,
                    )
                    result["migrated_from"] = existing_rule_key
            except LuckyError as exc:
                result["warning"] = f"旧监听器路由清理失败：{exc}"
        return result

    def _remove_route_from_listener(
        self, rule_key: str, route_key: str, domains: list[str]
    ) -> bool:
        rule = self.get_rule(rule_key)
        route_list_key = _route_list_key(rule)
        if route_list_key is None:
            return False
        routes = rule[route_list_key]
        if not isinstance(routes, list):
            return False
        kept: list[dict[str, Any]] = []
        removed = False
        for route in routes:
            if not isinstance(route, dict):
                kept.append(route)
                continue
            match = False
            if route_key and _route_key_of(route) == route_key:
                match = True
            elif not route_key and _route_matches_domain(route, domains):
                match = True
            if match and not removed:
                removed = True
                continue
            kept.append(route)
        if not removed:
            return False
        rule[route_list_key] = kept
        self._save_rule(rule_key, rule)
        return True

    def remove_route(
        self,
        *,
        domains: list[str],
        preferred_rule_key: str = "",
        preferred_port: str = "",
        existing_rule_key: str = "",
        existing_route_key: str = "",
    ) -> dict[str, Any]:
        rules = self.get_rules()
        listener = self._select_for_removal(
            rules,
            preferred_rule_key=preferred_rule_key,
            preferred_port=preferred_port,
            existing_rule_key=existing_rule_key,
        )
        if listener is None:
            return {
                "action": "noop",
                "rule_key": existing_rule_key,
                "route_key": "",
                "message": "未找到可用的 Lucky 监听器，无需删除路由",
            }
        rule_key = _rule_key_of(listener)
        removed = self._remove_route_from_listener(
            rule_key, existing_route_key, domains
        )
        return {
            "action": "deleted" if removed else "noop",
            "rule_key": rule_key if removed else "",
            "route_key": "",
            "message": (
                f"Lucky 路由已删除：{', '.join(domains)}"
                if removed
                else "Lucky 中未找到对应路由，无需删除"
            ),
        }
