"""Webhook ingress security: IP allowlist and authentication (document 12)."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import time
from typing import Any, Optional

from app.core.logging import get_logger

logger = get_logger("webhook")


def _normalize_ip(addr: str) -> str:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def ip_allowed(allowlist: Optional[list], peer: Any) -> bool:
    if not allowlist:
        return True
    if isinstance(peer, (tuple, list)) and len(peer) >= 1:
        peer = peer[0]
    if not isinstance(peer, str):
        return False
    normalized = _normalize_ip(peer)
    try:
        addr = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    for entry in allowlist:
        try:
            net = ipaddress.ip_network(str(entry), strict=False)
        except ValueError:
            continue
        if addr.version == net.version and addr in net:
            return True
    return False


def _header_value(headers: dict, name: str) -> Optional[str]:
    # case-insensitive match over the lowercased header map
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def evaluate_auth(config_auth: Optional[dict], headers: dict, raw_body: bytes,
                  secret_service: Any) -> bool:
    """Return True if the request passes the configured auth check."""
    if not config_auth:
        return True
    auth_type = config_auth.get("type", "none")
    if auth_type == "none":
        return True
    secret_name = config_auth.get("secret_name")
    if not secret_name:
        return False
    try:
        secret = secret_service.get_value(secret_name)
    except Exception:  # noqa: BLE001
        logger.error("webhook auth secret missing: %s", secret_name)
        return False
    if auth_type == "header":
        header_name = config_auth.get("header")
        if not header_name:
            return False
        provided = _header_value(headers, header_name)
        if provided is None:
            return False
        return _constant_time_equal(provided, secret)
    if auth_type == "hmac_sha256":
        header_name = config_auth.get("header")
        if not header_name:
            return False
        provided = _header_value(headers, header_name)
        if provided is None:
            return False
        prefix = config_auth.get("prefix")
        if prefix and provided.startswith(prefix):
            provided = provided[len(prefix):]
        if not (len(provided) == 64 and all(c in "0123456789abcdefABCDEF" for c in provided)):
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not _constant_time_equal(provided.lower(), expected.lower()):
            return False
        ts_header = config_auth.get("timestamp_header")
        if ts_header:
            ts_raw = _header_value(headers, ts_header)
            if ts_raw is None or not ts_raw.isdigit():
                return False
            tolerance = int(config_auth.get("tolerance_seconds", 300))
            if abs(int(time.time()) - int(ts_raw)) > tolerance:
                return False
        return True
    return False
