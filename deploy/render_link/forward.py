"""Plain TCP forwarder for the private link between the main server and a render server (Phase 29).

Both ends run it in a small read-only container:
  * main server:   listens on the WireGuard address only and forwards to the internal `db` (Postgres) and `s3` (SeaweedFS)
                   containers, which have no published ports of their own;
  * render server: sits on the render server's internal network under the names `db` and `s3`, and forwards to the main
                   server's WireGuard address, so the worker uses exactly the same DATABASE_URL / OBJECT_STORAGE_ENDPOINT.

The traffic between the servers runs inside WireGuard (encrypted, only the peer's key can connect). Postgres still needs its
password and S3 its access key. Configuration:
  FORWARDS="5432=db:5432,8333=s3:8333"   listen_port=target_host:target_port, comma separated
  ALLOW_FROM="10.77.0.0/24,172.16.0.0/12" optional: refuse clients outside these networks
Standard library only; one JSON log line per connection (never payloads).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import sys
import time


def parse_forwards(spec: str) -> list[tuple[int, str, int]]:
    out = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        listen, _, target = part.partition("=")
        host, _, port = target.rpartition(":")
        if not (listen.isdigit() and host and port.isdigit()):
            raise ValueError(f"bad FORWARDS entry {part!r} (want listen_port=host:port)")
        out.append((int(listen), host, int(port)))
    if not out:
        raise ValueError("FORWARDS is empty")
    return out


def parse_allow(spec: str) -> list[ipaddress._BaseNetwork]:
    return [ipaddress.ip_network(x.strip(), strict=False) for x in (spec or "").split(",") if x.strip()]


def allowed(peer: str, nets: list[ipaddress._BaseNetwork]) -> bool:
    if not nets:
        return True
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in n for n in nets)


def log(**kw: object) -> None:
    print(json.dumps({"t": round(time.time(), 3), **kw}), flush=True)


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass


def handler(target_host: str, target_port: int, listen: int, nets: list[ipaddress._BaseNetwork]):
    async def handle(cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        peer = (cw.get_extra_info("peername") or ("?",))[0]
        if not allowed(str(peer), nets):
            log(listen=listen, peer=peer, decision="refused", reason="source not allowed")
            cw.close()
            return
        try:
            tr, tw = await asyncio.wait_for(asyncio.open_connection(target_host, target_port), timeout=10)
        except Exception as exc:  # noqa: BLE001
            log(listen=listen, peer=peer, target=f"{target_host}:{target_port}", decision="error", reason=type(exc).__name__)
            cw.close()
            return
        log(listen=listen, peer=peer, target=f"{target_host}:{target_port}", decision="open")
        await asyncio.gather(pipe(cr, tw), pipe(tr, cw))

    return handle


async def main() -> None:
    forwards = parse_forwards(os.environ.get("FORWARDS", ""))
    nets = parse_allow(os.environ.get("ALLOW_FROM", ""))
    servers = [await asyncio.start_server(handler(h, p, lp, nets), "0.0.0.0", lp) for lp, h, p in forwards]
    log(decision="listening", forwards=[f"{lp}->{h}:{p}" for lp, h, p in forwards], allow=[str(n) for n in nets])
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ValueError as exc:
        print(f"forward.py: {exc}", file=sys.stderr)
        raise SystemExit(2)
