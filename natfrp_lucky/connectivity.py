"""External domain connectivity probes used by the web status indicator."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import requests

DEFAULT_TIMEOUT = 4.0
MAX_WORKERS = 12
_REQUEST_HEADERS = {
    "User-Agent": "natfrp-lucky-manager/domain-status",
    "Accept": "*/*",
}


def _describe_probe_error(exc: Exception) -> str:
    """Turn a transport exception into a short, user-facing reason."""
    detail = str(exc)
    lowered = detail.lower()
    name = type(exc).__name__.lower()
    if isinstance(exc, requests.exceptions.Timeout) or "timed out" in lowered or "timeout" in lowered:
        return "请求超时"
    if (
        isinstance(exc, requests.exceptions.SSLError)
        or "ssl" in lowered
        or "certificate" in lowered
    ):
        return "TLS/证书错误"
    if (
        "nameresolution" in name
        or "nameresolution" in lowered
        or "getaddrinfo" in lowered
        or "name or service not known" in lowered
        or "temporary failure in name resolution" in lowered
        or "nodename nor servname" in lowered
    ):
        return "DNS 解析失败"
    if isinstance(exc, requests.exceptions.ConnectionError) or "connection" in lowered:
        return "连接失败"
    if isinstance(
        exc,
        (
            requests.exceptions.InvalidURL,
            requests.exceptions.MissingSchema,
            requests.exceptions.InvalidSchema,
        ),
    ):
        return "域名格式无效"
    return "请求失败"


def probe_domain(
    domain: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    requester: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Probe a domain over HTTPS, falling back to HTTP when HTTPS cannot connect.

    Any HTTP response means the domain is reachable. A 5xx response is reported
    as ``unhealthy`` because the external name is reachable but the service
    behind it is currently failing.
    """
    if requester is None:
        requester = requests.get
    started = time.monotonic()
    errors: list[str] = []
    for scheme in ("https", "http"):
        url = f"{scheme}://{domain}/"
        try:
            response = requester(
                url,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
                headers=_REQUEST_HEADERS,
            )
            try:
                status = int(response.status_code)
                final_url = str(getattr(response, "url", url) or url)
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
        except Exception as exc:  # noqa: BLE001 - network failures are expected results
            label = _describe_probe_error(exc)
            errors.append(f"{scheme.upper()} {label}")
            continue
        latency_ms = int(round((time.monotonic() - started) * 1000))
        state = "online" if status < 500 else "unhealthy"
        return {
            "domain": domain,
            "state": state,
            "ok": state == "online",
            "http_status": status,
            "url": url,
            "final_url": final_url,
            "scheme": scheme,
            "latency_ms": latency_ms,
            "error": "",
        }

    latency_ms = int(round((time.monotonic() - started) * 1000))
    return {
        "domain": domain,
        "state": "offline",
        "ok": False,
        "http_status": None,
        "url": "",
        "final_url": "",
        "scheme": "",
        "latency_ms": latency_ms,
        "error": "；".join(errors) if errors else "请求失败",
    }


def _offline_entry(domain: str, error: str) -> dict[str, Any]:
    return {
        "domain": domain,
        "state": "offline",
        "ok": False,
        "http_status": None,
        "url": "",
        "final_url": "",
        "scheme": "",
        "latency_ms": None,
        "error": error,
    }


def collect_domain_statuses(
    mappings: Iterable[dict[str, Any]],
    *,
    probe: Callable[..., dict[str, Any]] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_workers: int = MAX_WORKERS,
) -> dict[str, Any]:
    """Collect and probe all domains referenced by local mappings.

    Domains belonging only to disabled mappings are returned as ``disabled``
    and are not contacted. Duplicate domains are deduplicated.
    """
    if probe is None:
        probe = probe_domain
    domain_records: dict[str, dict[str, Any]] = {}
    for mapping in mappings:
        mapping_id = mapping.get("id")
        enabled = bool(mapping.get("enabled"))
        for raw_domain in mapping.get("domains") or []:
            domain = str(raw_domain).strip().lower()
            if not domain:
                continue
            record = domain_records.setdefault(
                domain, {"domain": domain, "enabled": False, "mapping_ids": []}
            )
            if mapping_id is not None and mapping_id not in record["mapping_ids"]:
                record["mapping_ids"].append(mapping_id)
            if enabled:
                record["enabled"] = True

    ordered = [domain_records[domain] for domain in sorted(domain_records)]
    targets = [record["domain"] for record in ordered if record["enabled"]]
    probed: dict[str, dict[str, Any]] = {}
    if targets:
        workers = max(1, min(int(max_workers), len(targets)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="domain-probe") as pool:
            futures = {
                pool.submit(probe, domain, timeout=timeout): domain for domain in targets
            }
            for future in as_completed(futures):
                domain = futures[future]
                try:
                    probed[domain] = future.result()
                except Exception as exc:  # noqa: BLE001 - one probe must not fail the request
                    probed[domain] = _offline_entry(domain, f"检测异常：{exc}")

    summary = {"total": len(ordered), "online": 0, "unhealthy": 0, "offline": 0, "disabled": 0}
    items: list[dict[str, Any]] = []
    for record in ordered:
        domain = record["domain"]
        if record["enabled"]:
            item = dict(probed.get(domain) or _offline_entry(domain, "检测异常"))
            item["domain"] = domain
        else:
            item = {
                "domain": domain,
                "state": "disabled",
                "ok": False,
                "http_status": None,
                "url": "",
                "final_url": "",
                "scheme": "",
                "latency_ms": None,
                "error": "",
            }
        state = item.get("state")
        if state not in ("online", "unhealthy", "offline", "disabled"):
            state = "offline"
            item["state"] = state
        summary[state] += 1
        item["enabled"] = record["enabled"]
        item["mapping_ids"] = record["mapping_ids"]
        items.append(item)

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": summary,
        "domains": items,
    }
