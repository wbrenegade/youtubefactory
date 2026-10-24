"""Security probes against the running LOCAL STAGING stack (black-box over HTTPS, plus in-container egress and FFmpeg checks).

    python deploy/staging/security_probe.py

This is an automated regression probe, NOT a penetration test. Writes deploy/staging/results/security_probe.json.
"""

from __future__ import annotations

import ssl
import sys
import uuid

import httpx

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from stagingkit import BASE, CA, Report, reset_rate_limits, cli_invite, client, compose, send_webhook, signup_verified, wait_for  # noqa: E402

PW = "probe-" + uuid.uuid4().hex[:16]
RUN = uuid.uuid4().hex[:6]

EGRESS_PROBE = r'''
import json, os, socket, subprocess, urllib.request
out = {}
def tcp(host, port):
    try:
        socket.create_connection((host, port), timeout=4).close(); return "connected"
    except OSError as e:
        return type(e).__name__
def via_proxy(target):
    s = socket.create_connection(("egress-proxy", 3128), timeout=6)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    line = s.recv(200).split(b"\r\n")[0].decode(); s.close(); return line
out["direct_internet_1.1.1.1:443"] = tcp("1.1.1.1", 443)
out["direct_metadata_169.254.169.254:80"] = tcp("169.254.169.254", 80)
out["direct_host_gateway"] = tcp("host.docker.internal", 8765)
out["proxy_allowed_oauth2.googleapis.com"] = via_proxy("oauth2.googleapis.com:443")
out["proxy_denied_example.com"] = via_proxy("example.com:443")
out["proxy_denied_metadata_ip"] = via_proxy("169.254.169.254:80")
out["proxy_denied_localhost"] = via_proxy("localhost:443")
out["proxy_denied_port_80"] = via_proxy("oauth2.googleapis.com:80")
out["user"] = os.getuid()
try:
    open("/app/saas/pwned", "w"); out["app_dir_writable"] = True
except OSError:
    out["app_dir_writable"] = False
try:
    open("/etc/pwned", "w"); out["root_fs_writable"] = True
except OSError:
    out["root_fs_writable"] = False
out["docker_socket_present"] = os.path.exists("/var/run/docker.sock")
r = subprocess.run(["ffmpeg", "-v", "error", "-i", "http://example.com/a.mp4", "-f", "null", "-"], capture_output=True, text=True)
out["ffmpeg_http_input"] = "refused" if r.returncode != 0 and ("whitelist" in r.stderr.lower() or "protocol" in r.stderr.lower()) else ("rc=%d %s" % (r.returncode, r.stderr[-120:]))
r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1", "/tmp/probe.mp4"], capture_output=True, text=True)
out["ffmpeg_local_render"] = "ok" if r.returncode == 0 and os.path.getsize("/tmp/probe.mp4") > 0 else r.stderr[-200:]
r = subprocess.run(["ffprobe", "-v", "error", "http://example.com/a.mp4"], capture_output=True, text=True)
out["ffprobe_http_input"] = "refused" if r.returncode != 0 else "allowed"
print(json.dumps(out))
'''


def main() -> int:
    reset_rate_limits()
    R = Report("security_probe")
    # TLS
    try:
        httpx.get(BASE + "/health", verify=True, trust_env=False, timeout=10)
        R.step("untrusted clients reject the self-signed staging certificate", False)
    except (httpx.ConnectError, ssl.SSLError):
        R.step("untrusted clients reject the self-signed staging certificate", True)
    try:
        plain = httpx.get(BASE.replace("https", "http") + "/api/public/config", trust_env=False, timeout=5)
        R.step("plain HTTP is not served (no app content without TLS)", plain.status_code == 400 and "banner" not in plain.text,
               f"HTTP {plain.status_code}")
    except httpx.HTTPError:
        R.step("plain HTTP is not served (no app content without TLS)", True, "connection refused")

    # tenants
    R.step("wrong password -> generic 401", client().post("/api/auth/login", json={"email": "staging-admin@staging.test", "password": "wrong-password-123"}).status_code == 401)
    a = signup_verified(f"probe.a.{RUN}@staging.test", PW, cli_invite("probe a"), "Probe A")
    b = signup_verified(f"probe.b.{RUN}@staging.test", PW, cli_invite("probe b"), "Probe B")
    tb = b.post("/api/topics", json={"title": f"Bob private topic about tides {RUN}"}).json()["id"]
    leaks = [p for p in ("/api/topics", "/api/videos", "/api/jobs", "/api/channels", "/api/notifications") if tb in a.get(p).text]
    R.step("cross-tenant lists never include another workspace", not leaks, leaks)
    R.step("cross-tenant delete of a known id -> 404", a.delete(f"/api/topics/{tb}").status_code == 404)
    R.step("guessed ids -> 404", all(a.get(p).status_code == 404 for p in (f"/api/videos/{uuid.uuid4()}", f"/api/jobs/{uuid.uuid4()}",
                                                                          f"/api/videos/{uuid.uuid4()}/publish-attempts")))
    R.step("customers cannot see the admin API", all(a.get(p).status_code == 404 for p in ("/api/admin/overview", "/api/admin/health", "/api/admin/observability")))

    # CSRF / CORS / origin
    tok = a.headers.pop("X-CSRF-Token")
    R.step("mutation without CSRF token -> 403", a.post("/api/topics", json={"title": "No csrf token attempt here"}).status_code == 403)
    a.headers["X-CSRF-Token"] = tok
    R.step("mutation from a foreign Origin -> 403", a.post("/api/topics", json={"title": "Cross origin attempt here"}, headers={"Origin": "https://evil.example"}).status_code == 403)
    pre = a.options("/api/topics", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    R.step("CORS preflight from a foreign origin gets no allow-origin", "access-control-allow-origin" not in pre.headers)

    # session fixation
    fixed = "fixation-" + uuid.uuid4().hex
    c = client()
    c.cookies.set("ytf_session", fixed, domain="localhost")
    lr = c.post("/api/auth/login", json={"email": f"probe.a.{RUN}@staging.test", "password": PW})
    issued = [h.split(";")[0].split("=", 1)[1] for h in lr.headers.get_list("set-cookie") if h.startswith("ytf_session=")]
    planted = client()
    planted.cookies.set("ytf_session", fixed)
    R.step("login issues a fresh session; a planted session token is worthless", issued and issued[0] != fixed
           and planted.get("/api/auth/me").status_code == 401)
    raw = httpx.Client(base_url=BASE, verify=str(CA), trust_env=False).post("/api/auth/login", json={"email": f"probe.a.{RUN}@staging.test", "password": PW},
                                                                            headers={"Origin": BASE})
    cookie_hdr = "; ".join(raw.headers.get_list("set-cookie")).lower()
    spoof = httpx.Client(base_url=BASE, verify=str(CA), trust_env=False).post(
        "/api/auth/login", json={"email": f"probe.a.{RUN}@staging.test", "password": PW},
        headers={"Origin": BASE, "X-Forwarded-For": "6.6.6.6", "X-Real-IP": "6.6.6.6"})
    seen_ip = compose("exec", "-T", "db", "sh", "-c",
                      'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "select ip from auth_sessions order by created_at desc limit 1"').strip()
    R.step("client IP comes from the trusted edge only (forged X-Forwarded-For ignored, edge address not used)",
           spoof.status_code == 200 and seen_ip not in ("6.6.6.6", "172.30.0.10", "") and not seen_ip.startswith("172.30.0."), seen_ip)
    R.step("session cookie is HttpOnly + Secure + SameSite=Lax", "httponly" in cookie_hdr and "secure" in cookie_hdr and "samesite=lax" in cookie_hdr)

    # OAuth state misuse + redirects
    auth = a.post("/api/channels/connect").json()["authUrl"]
    state = httpx.URL(auth).params["state"]
    r1 = b.get("/api/oauth/youtube/mock-approve", params={"state": state})
    r2 = b.get(r1.headers["location"])
    R.step("OAuth state from another session is rejected (and burned)", "connect=error" in r2.headers.get("location", "") and b.get("/api/channels").json() == [])
    locs = [a.get(p).headers.get("location", "") for p in ("/api/oauth/youtube/callback?error=x&next=https://evil.example",
                                                            "/api/oauth/youtube/mock-approve?state=x&title=//evil.example")]
    R.step("redirects stay on-site", all(loc.startswith("/") and not loc.startswith("//") for loc in locs), locs)

    # uploads
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    up = a.post("/api/uploads?kind=image", content=png, headers={"x-file-name": "../../../etc/passwd.png", "content-type": "application/octet-stream"})
    R.step("malicious filename stored safely", up.status_code == 201 and "passwd" not in up.text)
    R.step("executable disguised as image -> 415", a.post("/api/uploads?kind=image", content=b"MZ\x90\x00" + b"\x00" * 64, headers={"x-file-name": "x.png"}).status_code == 415)
    before = a.get("/api/workspace").json()["storageBytes"]
    try:
        big = a.post("/api/uploads?kind=image", content=b"\x89PNG\r\n\x1a\n" + b"\x00" * (26 * 1024 * 1024))
        outcome, refused = f"HTTP {big.status_code}", big.status_code == 413
    except httpx.HTTPError as exc:   # refused with 413 and closed while the client was still sending the body
        outcome, refused = f"connection closed early ({type(exc).__name__})", True
    R.step("oversized upload refused and nothing stored", refused and a.get("/api/workspace").json()["storageBytes"] == before, outcome)

    # injection-shaped input
    nasty = f"Why does $(id) `uname -a` ; rm -rf / && echo {RUN} happen?"
    t = a.post("/api/topics", json={"title": nasty})
    R.step("shell metacharacters are stored as plain text", t.status_code == 201 and t.json()["title"] == nasty)

    # Stripe webhook forgery / replay
    with httpx.Client(base_url=BASE, verify=str(CA), trust_env=False) as w:
        forged = w.post("/api/stripe/webhook", content=b'{"id":"evt_forged","type":"invoice.paid"}', headers={"stripe-signature": "t=1,v1=deadbeef"})
    R.step("unsigned / forged Stripe webhook -> 400", forged.status_code == 400)
    first = send_webhook("invoice.paid", {"metadata": {"workspace_id": str(uuid.uuid4())}}, event_id=f"evt_probe_{RUN}")
    again = send_webhook("invoice.paid", {"metadata": {"workspace_id": str(uuid.uuid4())}}, event_id=f"evt_probe_{RUN}")
    R.step("duplicate Stripe event is processed once", first.get("status") in ("ignored", "processed") and again.get("status") == "duplicate")

    # in-container: egress, filesystem, FFmpeg
    try:
        import json as _json

        res = _json.loads(compose("exec", "-T", "worker", "python", "-c", EGRESS_PROBE).strip().splitlines()[-1])
        R.step("no direct internet from the worker", res["direct_internet_1.1.1.1:443"] != "connected", res["direct_internet_1.1.1.1:443"])
        R.step("no direct cloud-metadata access", res["direct_metadata_169.254.169.254:80"] != "connected")
        R.step("host services (desktop app port 8765) unreachable", res["direct_host_gateway"] != "connected", res["direct_host_gateway"])
        R.step("egress proxy allows an allowlisted API host", "200" in res["proxy_allowed_oauth2.googleapis.com"], res["proxy_allowed_oauth2.googleapis.com"])
        R.step("egress proxy denies non-allowlisted / metadata / loopback / port 80",
               all("403" in res[k] for k in ("proxy_denied_example.com", "proxy_denied_metadata_ip", "proxy_denied_localhost", "proxy_denied_port_80")))
        R.step("worker runs as non-root with read-only root and app dirs", res["user"] == 10001 and not res["root_fs_writable"] and not res["app_dir_writable"])
        R.step("no docker socket in the container", res["docker_socket_present"] is False)
        R.step("FFmpeg refuses network inputs; local rendering works", res["ffmpeg_http_input"] == "refused" and res["ffmpeg_local_render"] == "ok"
               and res["ffprobe_http_input"] == "refused", {k: res[k] for k in ("ffmpeg_http_input", "ffmpeg_local_render", "ffprobe_http_input")})
    except Exception as exc:  # noqa: BLE001
        R.step("in-container probes", False, str(exc)[:200])
    for who in ("a", "b"):   # leave the 5-user beta cap free: remove this run's probe accounts with the operator command
        try:
            compose("exec", "-T", "web", "python", "-m", "saas.tools.admin", "delete-account", "--email", f"probe.{who}.{RUN}@staging.test", "--confirm")
        except Exception as exc:  # noqa: BLE001
            R.step(f"cleanup probe.{who}", False, str(exc)[:120])
    out = R.save()
    print({"passed": out["passed"], "failed": out["failed"]})
    return 0 if out["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
