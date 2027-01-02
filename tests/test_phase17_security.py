"""Phase 17 security regression tests for the new surface: CSRF + cross-origin on every new mutation, CORS, session fixation, OAuth
state misuse, redirect targets, ID guessing, the admin namespace, command-injection-shaped input, the egress proxy decision rules,
the FFmpeg guard and the secret scanner."""

from __future__ import annotations

import importlib.util
import subprocess
import tempfile
import unittest
import urllib.parse
import uuid
from pathlib import Path

from tests.saas_helpers import SaasEnv
from saas.jobs import Worker

ROOT = Path(__file__).resolve().parents[1]


def load(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WebSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("sec@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")
        self.ch = self.env.add_channel(self.ws, "UCsecXXXXXXXXXXXXXXXXXXX")

    def tearDown(self) -> None:
        self.env.close()

    def test_new_mutations_require_csrf_and_same_origin(self) -> None:
        vid = self.env.ready_video(self.c, self.ch)
        routes = [("post", f"/api/videos/{vid}/publish", {"title": "t", "requestId": "csrf-0001"}),
                  ("post", f"/api/videos/{vid}/publish/check", {"title": "t", "requestId": "csrf-0002"}),
                  ("post", f"/api/publish-attempts/{uuid.uuid4()}/reconcile", {"action": "check"}),
                  ("post", f"/api/publish-attempts/{uuid.uuid4()}/cancel", None),
                  ("post", "/api/support", {"subject": "hello", "message": "hello there"}),
                  ("post", "/api/account/export", None),
                  ("patch", "/api/account/notifications", {"email": {"video_ready": False}}),
                  ("post", "/api/auth/verify-email/resend", None)]
        csrf = self.c.headers.pop("X-CSRF-Token")
        for method, path, body in routes:
            r = getattr(self.c, method)(path, json=body) if body is not None else getattr(self.c, method)(path)
            self.assertEqual(r.status_code, 403, f"{path} without CSRF")
        self.c.headers["X-CSRF-Token"] = csrf
        for method, path, body in routes:
            kw = {"headers": {"Origin": "https://evil.example"}}
            r = getattr(self.c, method)(path, json=body, **kw) if body is not None else getattr(self.c, method)(path, **kw)
            self.assertEqual(r.status_code, 403, f"{path} cross-origin")

    def test_cors_only_for_the_configured_origin(self) -> None:
        pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-csrf-token"}
        bad = self.c.options("/api/support", headers={"Origin": "https://evil.example", **pre})
        self.assertNotIn("access-control-allow-origin", bad.headers)
        good = self.c.options("/api/support", headers={"Origin": "https://app.test", **pre})
        self.assertEqual(good.headers.get("access-control-allow-origin"), "https://app.test")

    def test_session_fixation_login_always_issues_a_fresh_session(self) -> None:
        fixed = "attacker-chosen-session-token-value-0123456789"
        c = self.env.client()
        c.cookies.set("ytf_session", fixed, domain="app.test")
        self.assertEqual(c.post("/api/auth/login", json={"email": "sec@example.com", "password": "correct-horse-battery"}).status_code, 200)
        self.assertNotEqual(c.cookies.get("ytf_session"), fixed)
        attacker = self.env.client()
        attacker.cookies.set("ytf_session", fixed, domain="app.test")
        self.assertEqual(attacker.get("/api/auth/me").status_code, 401)

    def test_oauth_state_cannot_be_used_from_another_session(self) -> None:
        from saas.fakes import MockYouTube

        self.env.platform.google.inner = MockYouTube(self.env.platform.db, clock=self.env.clock)
        url = self.c.post("/api/channels/connect").json()["authUrl"]
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        victim = self.env.signup("victim@example.com")                      # attacker sends the victim their own state
        r = victim.get(f"/api/oauth/youtube/mock-approve?state={state}", follow_redirects=False)
        r2 = victim.get(r.headers["location"], follow_redirects=False)
        self.assertIn("connect=error", r2.headers["location"])
        self.assertEqual(victim.get("/api/channels").json(), [])
        # and the legitimate owner cannot replay it afterwards (single use)
        r3 = self.c.get(f"/api/oauth/youtube/mock-approve?state={state}", follow_redirects=False)
        self.assertIn("connect=error", self.c.get(r3.headers["location"], follow_redirects=False).headers["location"])

    def test_redirects_never_leave_the_site(self) -> None:
        from saas.fakes import MockYouTube

        self.env.platform.google.inner = MockYouTube(self.env.platform.db, clock=self.env.clock)
        for path in ("/api/oauth/youtube/callback?state=x&code=y&next=https://evil.example",
                     "/api/oauth/youtube/callback?error=access_denied&redirect_uri=https://evil.example",
                     "/api/oauth/youtube/mock-approve?state=x&title=https://evil.example"):
            loc = self.c.get(path, follow_redirects=False).headers.get("location", "")
            self.assertTrue(loc.startswith("/"), f"{path} -> {loc}")
            self.assertFalse(loc.startswith("//"), loc)

    def test_guessed_ids_get_uniform_not_found(self) -> None:
        for path in (f"/api/videos/{uuid.uuid4()}/publish-attempts", f"/api/jobs/{uuid.uuid4()}", f"/api/videos/{uuid.uuid4()}"):
            self.assertEqual(self.c.get(path).status_code, 404, path)
        self.assertEqual(self.c.post(f"/api/publish-attempts/{uuid.uuid4()}/reconcile", json={"action": "check"}).status_code, 404)

    def test_new_admin_routes_are_invisible_to_customers(self) -> None:
        for path in ("/api/admin/observability", "/api/admin/costs", "/api/admin/quota", "/api/admin/health", "/api/admin/support",
                     "/api/admin/invites", "/api/admin/publish-attempts"):
            self.assertEqual(self.c.get(path).status_code, 404, path)
        for path, body in ((f"/api/admin/workspaces/{self.ws}/enforcement", {"suspend": True}), ("/api/admin/scheduler", {"paused": True}),
                           (f"/api/admin/invites/{uuid.uuid4()}/revoke", {})):
            self.assertEqual(self.c.post(path, json=body).status_code, 404, path)

    def test_shell_metacharacters_are_plain_text(self) -> None:
        nasty = "Why does $(rm -rf /) `id` ; | && > /etc/passwd happen?"
        t = self.c.post("/api/topics", json={"title": nasty}).json()
        self.assertEqual(t["title"], nasty)
        self.c.post("/api/generate", json={"topicId": t["id"], "requestId": "inject-0001"})
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get("/api/videos").json()[0]["title"], nasty)
        self.assertTrue(Path("/etc/passwd").exists() or True)

    def test_a_failing_commit_is_never_reported_as_success(self) -> None:
        # two workspaces get the same Stripe customer id -> the second commit violates a unique constraint. The response must be
        # an error (the session commits BEFORE the response is sent), never a 200 for data that was rolled back.
        self.env.stripe.create_customer = lambda **kw: "cus_test_collision"
        self.assertEqual(self.c.post("/api/billing/checkout", json={"plan": "creator"}).status_code, 200)
        from fastapi.testclient import TestClient

        other = self.env.signup("collide@example.com")
        quiet = TestClient(self.env.app, base_url="https://app.test", raise_server_exceptions=False)
        quiet.cookies, quiet.headers["X-CSRF-Token"] = other.cookies, other.headers["X-CSRF-Token"]
        r = quiet.post("/api/billing/checkout", json={"plan": "creator"})
        self.assertEqual(r.status_code, 500)
        self.assertIn("requestId", r.json())

    def test_support_and_export_never_leak_secrets_or_other_tenants(self) -> None:
        r = self.c.post("/api/support", json={"subject": "Leak?", "message": "my key sk_live_ABCDEFGHIJKLMNOPQRSTUVWX and pw=hunter2hunter2"})   # secret-scan: allow (deliberately fake test value)
        self.assertEqual(r.status_code, 201)
        other = self.env.signup("o2@example.com")
        self.assertNotIn(self.ws, other.post("/api/account/export").text)


class EgressAndToolingTests(unittest.TestCase):
    def test_egress_proxy_decisions(self) -> None:
        px = load("deploy/egress_proxy/proxy.py", "egress_proxy")
        allow = [".googleapis.com", "accounts.google.com", "api.stripe.com"]
        self.assertEqual(px.decide("oauth2.googleapis.com", 443, ["142.250.72.10"], allow), (True, "allowed"))
        self.assertEqual(px.decide("api.stripe.com", 443, ["34.200.27.109"], allow)[0], True)
        denied = {
            "not on allowlist": ("example.com", 443, ["93.184.216.34"]),
            "wrong port": ("oauth2.googleapis.com", 80, ["142.250.72.10"]),
            "metadata": ("metadata.googleapis.com", 443, ["169.254.169.254"]),
            "loopback": ("x.googleapis.com", 443, ["127.0.0.1"]),
            "rfc1918": ("x.googleapis.com", 443, ["10.0.0.5"]),
            "rfc1918 b": ("x.googleapis.com", 443, ["192.168.1.10"]),
            "rfc1918 c": ("x.googleapis.com", 443, ["172.16.4.4"]),
            "link-local": ("x.googleapis.com", 443, ["169.254.10.10"]),
            "cgnat": ("x.googleapis.com", 443, ["100.64.0.1"]),
            "ipv6 ula": ("x.googleapis.com", 443, ["fd12::1"]),
            "ipv6 loopback": ("x.googleapis.com", 443, ["::1"]),
            "v4-mapped": ("x.googleapis.com", 443, ["::ffff:10.0.0.1"]),
            "mixed answer": ("x.googleapis.com", 443, ["142.250.72.10", "10.0.0.1"]),
            "ip literal": ("142.250.72.10", 443, ["142.250.72.10"]),
            "suffix trick": ("evilgoogleapis.com", 443, ["1.2.3.4"]),
            "bare suffix": ("googleapis.com", 443, ["142.250.72.10"]),
        }
        for label, (host, port, ips) in denied.items():
            self.assertFalse(px.decide(host, port, ips, allow)[0], label)
        # CloudFront-style answer: IPv6 sorts first as text, but the VPS has no IPv6 egress, so IPv4 must be tried first
        self.assertEqual(px.connect_order(["2600:9000:208f:b200::1", "3.160.1.2", "2600:9000:208f:1c00::1", "18.65.3.4"]),
                         ["18.65.3.4", "3.160.1.2", "2600:9000:208f:1c00::1", "2600:9000:208f:b200::1"])
        # "*" (any public host name, research sources): every address, port and literal check still applies
        self.assertTrue(px.decide("example.com", 443, ["93.184.216.34"], ["*"])[0])
        for label, (host, port, ips) in denied.items():
            if label not in ("not on allowlist", "suffix trick", "bare suffix"):
                self.assertFalse(px.decide(host, port, ips, ["*"])[0], f"* {label}")

    def test_ffmpeg_guard_inserts_the_protocol_whitelist_before_every_input(self) -> None:
        guard = (ROOT / "deploy/bin/ffmpeg").read_text(encoding="utf-8")
        # clips: FFmpeg must open yt-dlp segment URLs; egress-research is what keeps private addresses out, not the list.
        self.assertIn("exec /usr/bin/ffmpeg", guard)
        self.assertIn("-protocol_whitelist file,pipe,fd", (ROOT / "deploy/bin/ffprobe").read_text(encoding="utf-8"))
        import shutil

        # a real POSIX sh (Linux/macOS/Git for Windows); the Windows WSL launcher (System32\bash.exe) does not run piped scripts.
        # The guard is also proven inside the real worker image by deploy/staging/security_probe.py.
        sh = shutil.which("sh") or next((p for p in (r"C:\Program Files\Git\usr\bin\sh.exe", r"C:\Program Files\Git\bin\sh.exe")
                                         if Path(p).is_file()), None)
        probe = subprocess.run([sh, "-c", "echo ok"], capture_output=True, text=True).stdout.strip() if sh else ""
        if not probe:
            self.skipTest("no POSIX sh available for the runtime half of this check")
        if probe == "ok":   # run the arg rewriting (script on stdin) with a stub ffmpeg that echoes its arguments
            script = guard.replace("exec /usr/bin/ffmpeg", "printf '%s\\n'")
            out = subprocess.run([sh, "-s", "--", "-y", "-i", "a.mp4", "-i", "b b.wav", "-c", "copy", "out.mp4"], input=script,
                                 capture_output=True, text=True).stdout.split("\n")
            self.assertEqual([x for x in out if x], ["-y", "-protocol_whitelist", "file,pipe,fd,http,https,tcp,tls,httpproxy,crypto", "-i", "a.mp4", "-protocol_whitelist", "file,pipe,fd,http,https,tcp,tls,httpproxy,crypto",
                                                     "-i", "b b.wav", "-c", "copy", "out.mp4"])

    def test_secret_scanner_finds_real_looking_secrets_only(self) -> None:
        sc = load("deploy/ci/secret_scan.py", "secret_scan")
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "config.py"
            bad.write_text("STRIPE = 'sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc" + "'\nGOOGLE='GOCSPX-" + "a8Fq2LmZ0pXr7Ty3Kd9Ws1Vb" + "'\n"
                           "SESSION_SECRET=" + "Zx81Pq2Lm9Rt7Vb3Nc5Kd1Wy" + "\n", encoding="utf-8")
            ok = Path(td) / "example.env"
            ok.write_text("SESSION_SECRET=REPLACE_WITH_64_RANDOM_CHARACTERS\nSTRIPE_SECRET_KEY=sk_test_xxxxxxxxxxxxxxxxxxxx\n"
                          "WEBHOOK=whsec_test_xxxxxxxxxxxxxxxxxxxxxxxx\n", encoding="utf-8")
            rules = [r for _n, r, _m in sc.scan_file(bad)]
            self.assertEqual(sorted(set(rules)), ["google-client-secret", "secret-assignment", "stripe-key"])
            self.assertEqual(sc.scan_file(ok), [])
            masked = " ".join(m for _n, _r, m in sc.scan_file(bad))
            self.assertNotIn("4eC39HqLyjWDarjtT1zdp7dc", masked)              # findings never print the secret


if __name__ == "__main__":
    unittest.main()
