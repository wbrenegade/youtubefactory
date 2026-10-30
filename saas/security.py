"""Security primitives built only on mature, standard components (hashlib.scrypt, hmac, secrets, ipaddress, cryptography).
No custom cryptography is implemented here."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

# ---------------------------------------------------------------- passwords (scrypt, RFC 7914, via hashlib)

SCRYPT_LOG_N = int(os.environ.get("YTF_SCRYPT_LOG_N") or 15)   # 2^15 iterations (~32 MiB); tests may lower via env
SCRYPT_R, SCRYPT_P = 8, 1
MIN_PASSWORD_LEN = 10


def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** log_n, r=r, p=p, dklen=64, maxmem=2 ** 27)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = _scrypt(password, salt, SCRYPT_LOG_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_LOG_N}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, log_n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = _scrypt(password, base64.b64decode(salt_b64), int(log_n), int(r), int(p))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


DUMMY_HASH = None


def dummy_verify() -> None:
    """Equalize timing for unknown accounts (no user enumeration by response time)."""
    global DUMMY_HASH
    if DUMMY_HASH is None:
        DUMMY_HASH = hash_password(secrets.token_urlsafe(12))
    verify_password("not-the-password", DUMMY_HASH)


def password_problems(password: str, email: str = "") -> list[str]:
    out = []
    if len(password) < MIN_PASSWORD_LEN:
        out.append(f"Use at least {MIN_PASSWORD_LEN} characters.")
    if len(password) > 256:
        out.append("Use at most 256 characters.")
    if email and password.lower() == email.lower():
        out.append("The password cannot be your email address.")
    return out


# ---------------------------------------------------------------- opaque tokens (stored only as SHA-256)

def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# ---------------------------------------------------------------- signed URLs (HMAC-SHA256, short-lived, bound to workspace)

def sign_url_params(secret: str, *, asset_id: str, workspace_id: str, expires: int) -> str:
    msg = f"{asset_id}:{workspace_id}:{expires}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_url_params(secret: str, *, asset_id: str, workspace_id: str, expires: int, sig: str, now: float | None = None) -> bool:
    if expires < int(now if now is not None else time.time()):
        return False
    return hmac.compare_digest(sign_url_params(secret, asset_id=asset_id, workspace_id=workspace_id, expires=expires), sig or "")


# ---------------------------------------------------------------- SSRF protection for outbound requests

def parse_trusted_proxies(values: list[str]) -> list[ipaddress._BaseNetwork]:
    nets = []
    for v in values:
        v = v.strip()
        if v:
            nets.append(ipaddress.ip_network(v, strict=False))   # invalid entries fail loudly at startup (config validation)
    return nets


def _ip(value: str) -> ipaddress._BaseAddress | None:
    try:
        return ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        return None


def client_ip(peer: str | None, forwarded_for: str | None, trusted: list[ipaddress._BaseNetwork]) -> str:
    """The real client address. X-Forwarded-For is honoured ONLY when the direct peer is a trusted proxy, and is walked from the
    right (nearest hop) to the left, stopping at the first address that is not itself a trusted proxy. Anything a client writes
    into the header (the left-most entries) therefore cannot override what the trusted proxy appended. Invalid entries stop the walk.
    """
    current = (peer or "unknown")[:64]
    cur_ip = _ip(current)
    if cur_ip is None or not any(cur_ip in n for n in trusted) or not forwarded_for:
        return current
    for hop in reversed([h for h in forwarded_for.split(",") if h.strip()][:20]):
        hop_ip = _ip(hop)
        if hop_ip is None:
            break
        current, cur_ip = str(hop_ip), hop_ip
        if not any(hop_ip in n for n in trusted):
            break
    return current


class UnsafeURL(ValueError):
    pass


BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata", "instance-data"}


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified
                or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and not _ip_is_public(ip.ipv4_mapped)))


def validate_outbound_url(url: str, *, resolver: Callable[[str], list[str]] | None = None, allow_http: bool = True,
                          allowed_ports: tuple[int, ...] = (80, 443), via_proxy: bool = False) -> str:
    """Reject URLs that could reach internal infrastructure: non-http(s) schemes (file://, gopher://...), credentials in the URL,
    unusual ports, internal hostnames, and any host resolving to a private/loopback/link-local/metadata/reserved address.
    via_proxy: the request goes through the egress proxy, which resolves the name itself and refuses non-public addresses; the
    containers behind it have no DNS for public names, so the name is not resolved here (IP literals are still checked)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise UnsafeURL("unparseable URL") from exc
    if parts.scheme not in (("http", "https") if allow_http else ("https",)):
        raise UnsafeURL(f"scheme '{parts.scheme}' is not allowed")
    if parts.username or parts.password:
        raise UnsafeURL("credentials in URLs are not allowed")
    host = (parts.hostname or "").strip(".").lower()
    if not host:
        raise UnsafeURL("missing host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in allowed_ports:
        raise UnsafeURL(f"port {port} is not allowed")
    if host in BLOCKED_HOSTS or host.endswith(".internal") or host.endswith(".local") or host.endswith(".localhost"):
        raise UnsafeURL("internal host names are not allowed")
    try:
        literal = ipaddress.ip_address(host)
        addrs = [str(literal)]
    except ValueError:
        if via_proxy:
            return url
        resolve = resolver or (lambda h: sorted({ai[4][0] for ai in socket.getaddrinfo(h, port, proto=socket.IPPROTO_TCP)}))
        try:
            addrs = resolve(host)
        except OSError as exc:
            raise UnsafeURL("host does not resolve") from exc
    if not addrs:
        raise UnsafeURL("host does not resolve")
    for a in addrs:
        if not _ip_is_public(ipaddress.ip_address(a.split("%")[0])):
            raise UnsafeURL("host resolves to a non-public address")
    return url


# ---------------------------------------------------------------- uploads / filenames / paths

SIGNATURES = {"image/png": [b"\x89PNG\r\n\x1a\n"], "image/jpeg": [b"\xff\xd8\xff"], "image/webp": [b"RIFF"],
              "video/mp4": [b"ftyp"], "audio/wav": [b"RIFF"]}
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4", "audio/wav": ".wav"}


@dataclass
class UploadCheck:
    content_type: str
    extension: str


def sniff_upload(data: bytes, *, allowed: tuple[str, ...], max_bytes: int) -> UploadCheck:
    """Type from the file's own signature (never the client's filename or Content-Type)."""
    if not data:
        raise ValueError("empty upload")
    if len(data) > max_bytes:
        raise ValueError(f"upload exceeds {max_bytes} bytes")
    for ctype in allowed:
        for sig in SIGNATURES.get(ctype, []):
            if ctype == "video/mp4" and data[4:8] == sig:
                return UploadCheck(ctype, EXTENSIONS[ctype])
            if ctype == "image/webp" and data[:4] == sig and data[8:12] == b"WEBP":
                return UploadCheck(ctype, EXTENSIONS[ctype])
            if ctype == "audio/wav" and data[:4] == sig and data[8:12] == b"WAVE":
                return UploadCheck(ctype, EXTENSIONS[ctype])
            if ctype not in ("video/mp4", "image/webp", "audio/wav") and data.startswith(sig):
                return UploadCheck(ctype, EXTENSIONS[ctype])
    raise ValueError("file type not allowed")


SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")


def safe_display_name(name: str) -> str:
    """For display only; storage names are always generated internally."""
    base = os.path.basename(str(name or "")).replace("\x00", "")
    return SAFE_NAME.sub("_", base)[:120] or "file"


# ---------------------------------------------------------------- redaction for logs / admin views

SECRET_KEYS = re.compile(r"(token|secret|password|passwd|authorization|cookie|api[_-]?key|refresh|credential|private[_-]?key|code_verifier|session)", re.I)
SECRET_VALUES = [re.compile(p) for p in (r"sk_(live|test)_[A-Za-z0-9]{8,}", r"rk_(live|test)_[A-Za-z0-9]{8,}", r"whsec_[A-Za-z0-9]{8,}",
                                         r"sk-[A-Za-z0-9_-]{12,}", r"ya29\.[A-Za-z0-9._-]{10,}", r"1//[A-Za-z0-9._-]{10,}",
                                         r"Bearer\s+[A-Za-z0-9._~+/-]{10,}=*", r"scrypt\$\d+\$\d+\$\d+\$[^\s\"']+")]


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if SECRET_KEYS.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        out = value
        for pat in SECRET_VALUES:
            out = pat.sub("[REDACTED]", out)
        return out
    return value
