"""Egress proxy for the SaaS containers (infrastructure-level outbound allowlist).

The web / worker / scheduler containers sit on an INTERNAL docker network with no route to the internet. Their only way out is this
proxy (HTTPS_PROXY=http://egress-proxy:3128), which:
  * accepts only CONNECT to port 443 (TLS end to end; the proxy never sees content),
  * allows only host names on EGRESS_ALLOWLIST (exact names or ".suffix" entries; "*" = any public host name, used by the worker
    for research sources; the public-address checks below still apply),
  * resolves the name ITSELF and refuses if ANY address is loopback, private (RFC 1918 / ULA), link-local, cloud metadata
    (169.254.169.254, fd00:ec2::254), CGNAT, multicast, reserved or unspecified,
  * connects to the exact address it validated (no second lookup -> no DNS-rebinding window),
  * logs one JSON line per decision (host, port, decision, reason; never payloads).
Standard library only; runs as a non-root user in a read-only container.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
import sys
import time

METADATA = {ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("100.100.100.200")}
CGNAT = ipaddress.ip_network("100.64.0.0/10")


def ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip in METADATA or (isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT):
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def host_allowed(host: str, allowlist: list[str]) -> bool:
    h = host.strip().lower().rstrip(".")
    if not h or len(h) > 253:
        return False
    try:
        ipaddress.ip_address(h.strip("[]"))
        return False              # raw IP literals are never allowed: names only
    except ValueError:
        pass
    for entry in allowlist:
        e = entry.strip().lower()
        if e == "*":
            return True
        if e.startswith(".") and (h.endswith(e) and len(h) > len(e)):
            return True
        if h == e:
            return True
    return False


def connect_order(addrs: list[str]) -> list[str]:
    """IPv4 first: CDN names (CloudFront, Cloudflare) also answer with IPv6, which many VPS networks cannot reach."""
    return sorted(addrs, key=lambda a: (ipaddress.ip_address(a).version, a))


def decide(host: str, port: int, resolved: list[str], allowlist: list[str], ports: tuple[int, ...] = (443,)) -> tuple[bool, str]:
    if port not in ports:
        return False, f"port {port} not allowed"
    if not host_allowed(host, allowlist):
        return False, "host not on the egress allowlist"
    if not resolved:
        return False, "host did not resolve"
    for a in resolved:
        if not ip_is_public(ipaddress.ip_address(a)):
            return False, "resolves to a non-public address"
    return True, "allowed"


def log(**kw) -> None:
    print(json.dumps({"t": round(time.time(), 3), **kw}), flush=True)


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, allowlist: list[str]) -> None:
    peer = (writer.get_extra_info("peername") or ("?",))[0]
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    except Exception:  # noqa: BLE001
        writer.close()
        return
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) != 3 or parts[0] != "CONNECT" or ":" not in parts[1]:
        log(peer=peer, decision="deny", reason="only CONNECT is supported", request=parts[0] if parts else "")
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    host, _, port_s = parts[1].rpartition(":")
    host = host.strip("[]")
    port = int(port_s) if port_s.isdigit() else -1
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port if port > 0 else 443, type=socket.SOCK_STREAM) if host_allowed(host, allowlist) else []
    except OSError:
        infos = []
    addrs = sorted({i[4][0] for i in infos})
    ok, reason = decide(host, port, addrs, allowlist)
    log(peer=peer, host=host, port=port, decision="allow" if ok else "deny", reason=reason)
    if not ok:
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    up = None
    for addr in connect_order(addrs)[:4]:   # validated addresses only (decide() checked every one), never the name
        try:
            up = await asyncio.wait_for(asyncio.open_connection(addr, port), timeout=8)
            break
        except Exception:  # noqa: BLE001 - e.g. an IPv6 answer on a host without IPv6 egress: try the next address
            continue
    if up is None:
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    up_r, up_w = up
    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await writer.drain()
    await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))


async def main() -> None:
    allowlist = [x for x in (os.environ.get("EGRESS_ALLOWLIST") or "").split(",") if x.strip()]
    port = int(os.environ.get("EGRESS_PORT", "3128"))
    server = await asyncio.start_server(lambda r, w: handle(r, w, allowlist), host="0.0.0.0", port=port)
    log(event="listening", port=port, allowlist=allowlist)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        assert decide("oauth2.googleapis.com", 443, ["142.250.1.1"], [".googleapis.com"])[0]
        assert not decide("metadata.google.internal", 443, ["169.254.169.254"], [".internal"])[0]
        print("selftest ok")
        raise SystemExit(0)
    asyncio.run(main())
