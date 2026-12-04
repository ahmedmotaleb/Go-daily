"""The office user's real address, vouched for by the admin web (security audit 2, S2-7).

Staff never call the API directly: every request comes from the admin web's
server, so the connection's address is the web server's, the same for the
whole office. The admin web therefore sends the address it saw (from its
reverse proxy) in `X-GoDaily-Client-IP`, signed with a secret only the two
servers share:

    X-GoDaily-Client-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<ip>")>

The API uses that address for login throttling and the audit log only when
BFF_SHARED_SECRET is set, the signature matches and the timestamp is within
MAX_SKEW_SECONDS. Anything else (no secret, a forged, stale or malformed
header, or a header sent by any other client) is ignored and the connection's
own address is used, as before.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import time

from app.core.config import get_settings

IP_HEADER = "x-godaily-client-ip"
SIGNATURE_HEADER = "x-godaily-client-signature"
MAX_SKEW_SECONDS = 120

logger = logging.getLogger(__name__)


def _digest(ip: str, secret: str, at: int) -> str:
    return hmac.new(secret.encode(), f"{at}.{ip}".encode(), hashlib.sha256).hexdigest()


def signature_header(ip: str, secret: str, at: int) -> str:
    """The signature header value for `ip` at unix time `at` (what the admin web sends)."""
    return f"t={at},v1={_digest(ip, secret, at)}"


def _parse(value: str) -> tuple[int, str] | None:
    parts = dict(p.split("=", 1) for p in value.split(",") if "=" in p)
    stamp, digest = parts.get("t", ""), parts.get("v1", "")
    if not stamp.isdigit() or len(digest) != 64:
        return None
    return int(stamp), digest


def verified_client_ip(
    ip: str | None, signature: str | None, *, now: float | None = None
) -> str | None:
    """The signed client address, or None when it cannot be trusted."""
    secret = get_settings().bff_shared_secret
    if secret is None or not ip or not signature:
        return None
    try:
        address = str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        return None
    parsed = _parse(signature)
    if parsed is None:
        return None
    at, digest = parsed
    current = time.time() if now is None else now
    if abs(current - at) > MAX_SKEW_SECONDS:
        return None
    expected = _digest(ip.strip(), secret.get_secret_value(), at)
    if not hmac.compare_digest(expected, digest):
        logger.warning("client_ip_signature_invalid")
        return None
    return address


__all__ = ["IP_HEADER", "SIGNATURE_HEADER", "signature_header", "verified_client_ip"]
