"""Container health check. web: GET /health on the local port (HTTPS when TLS_CERT_FILE is set; loopback only, so the self-signed
staging certificate is not verified). worker/scheduler: no HTTP server -> healthy while the process runs (liveness of the job loop is
reported by DB heartbeats on /api/admin/health)."""

import os
import ssl
import sys
import urllib.request

role = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("YTF_ROLE", "web"))
if role != "web":
    sys.exit(0)
scheme = "https" if os.environ.get("TLS_CERT_FILE") else "http"
ctx = ssl._create_unverified_context() if scheme == "https" else None   # noqa: S323 - loopback health probe only
try:
    with urllib.request.urlopen(f"{scheme}://127.0.0.1:{os.environ.get('PORT', '18080')}/health", timeout=3, context=ctx) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:  # noqa: BLE001
    sys.exit(1)
