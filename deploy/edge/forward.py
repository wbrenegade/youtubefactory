"""Edge TCP forwarder for the LOCAL staging stack.

The application containers live on an internal network (no internet route, so no direct egress). Docker cannot publish ports from
an internal-only network, so this tiny container (on both the edge and the internal network) forwards fixed host ports to fixed
internal targets: TLS passes straight through (web terminates HTTPS itself). It never parses or logs traffic content.

    FORWARDS="18443=web:8443,18025=mailpit:8025,18333=s3:8333"
"""

from __future__ import annotations

import asyncio
import os


async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            w.close()
        except Exception:  # noqa: BLE001
            pass


def handler(target_host: str, target_port: int):
    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(target_host, target_port), timeout=10)
        except Exception:  # noqa: BLE001
            w.close()
            return
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    return handle


async def main() -> None:
    servers = []
    for spec in (os.environ.get("FORWARDS") or "").split(","):
        if not spec.strip():
            continue
        listen, target = spec.split("=")
        host, port = target.rsplit(":", 1)
        servers.append(await asyncio.start_server(handler(host, int(port)), host="0.0.0.0", port=int(listen)))
        print(f"forward :{listen} -> {host}:{port}", flush=True)
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
