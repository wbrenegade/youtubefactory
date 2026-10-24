"""Shared helpers for the local staging drills (host side). Reads secrets from deploy/staging/.env.staging but NEVER prints them."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = "https://localhost:18443"
MAILPIT = "http://localhost:18025"
CA = HERE / "runtime" / "tls" / "cert.pem"
COMPOSE = ["docker", "compose", "-f", str(HERE / "docker-compose.staging.yml"), "--env-file", str(HERE / ".env.staging")]


def env_value(key: str) -> str:
    for line in (HERE / ".env.staging").read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    raise KeyError(key)


def client() -> httpx.Client:
    """Browser-like client: trusts only the staging certificate, keeps cookies, sends the CSRF header after login."""
    c = httpx.Client(base_url=BASE, verify=str(CA), timeout=30, follow_redirects=False, trust_env=False)
    c.headers["Origin"] = BASE
    return c


def csrf(c: httpx.Client) -> None:
    c.headers["X-CSRF-Token"] = c.cookies.get("ytf_csrf") or ""


def compose(*args: str, input_text: str | None = None) -> str:
    out = subprocess.run([*COMPOSE, *args], capture_output=True, text=True, input=input_text, timeout=600)
    if out.returncode != 0:
        raise RuntimeError(f"compose {' '.join(args[:3])} failed: {out.stderr[-400:]}")
    return out.stdout


def reset_rate_limits() -> None:
    """STAGING DRILLS ONLY: clear the DB rate-limit windows so repeated drill runs from one host are not throttled
    (behind the local TCP edge every client shares one IP). Never used against production."""
    compose("exec", "-T", "db", "sh", "-c", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qc "DELETE FROM rate_limit_buckets"')


def cli_invite(note: str) -> str:
    out = compose("exec", "-T", "web", "python", "-m", "saas.tools.admin", "create-invite", "--note", note)
    return json.loads(out.strip().splitlines()[-1])["code"]


def mail_token(to: str, kind: str = "verify-email", timeout: float = 45) -> str:
    """Newest link for `to` from Mailpit (the SANDBOX inbox)."""
    deadline = time.time() + timeout
    with httpx.Client(base_url=MAILPIT, timeout=10, trust_env=False) as m:
        while time.time() < deadline:
            msgs = m.get("/api/v1/search", params={"query": f"to:{to}"}).json().get("messages") or []
            for msg in msgs:
                text = m.get(f"/api/v1/message/{msg['ID']}").json().get("Text") or ""
                hit = re.search(rf"/{kind}\?token=([A-Za-z0-9_-]+)", text)
                if hit:
                    return hit.group(1)
            time.sleep(1.5)
    raise TimeoutError(f"no {kind} email for {to}")


def mail_subjects(to: str) -> list[str]:
    with httpx.Client(base_url=MAILPIT, timeout=10, trust_env=False) as m:
        return [x.get("Subject") for x in m.get("/api/v1/search", params={"query": f"to:{to}"}).json().get("messages") or []]


def signup_verified(email: str, password: str, invite: str, workspace: str) -> httpx.Client:
    c = client()
    r = c.post("/api/auth/signup", json={"email": email, "password": password, "workspaceName": workspace, "inviteCode": invite})
    if r.status_code != 201:
        raise RuntimeError(f"signup {email}: {r.status_code} {r.text[:200]}")
    csrf(c)
    tok = mail_token(email)
    r = c.post("/api/auth/verify-email", json={"token": tok})
    if r.status_code != 200:
        raise RuntimeError(f"verify {email}: {r.status_code}")
    return c


def stripe_event(etype: str, obj: dict[str, Any], *, event_id: str, created: int | None = None) -> tuple[bytes, str]:
    secret = env_value("STRIPE_WEBHOOK_SECRET")
    created = created or int(time.time())
    payload = json.dumps({"id": event_id, "type": etype, "created": created, "livemode": False, "data": {"object": obj}}).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, f"t={ts},v1={sig}"


def send_webhook(etype: str, obj: dict[str, Any], *, event_id: str, created: int | None = None) -> dict[str, Any]:
    payload, sig = stripe_event(etype, obj, event_id=event_id, created=created)
    with httpx.Client(base_url=BASE, verify=str(CA), timeout=30, trust_env=False) as c:
        r = c.post("/api/stripe/webhook", content=payload, headers={"stripe-signature": sig, "content-type": "application/json"})
    return {"status": r.status_code, **(r.json() if r.headers.get("content-type", "").startswith("application/json") else {})}


def wait_for(fn, *, timeout: float = 120, every: float = 2.0, what: str = "condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise TimeoutError(f"timed out waiting for {what}")


class Report:
    def __init__(self, name: str):
        self.name, self.steps = name, []

    def step(self, label: str, ok: bool, detail: Any = "") -> bool:
        self.steps.append({"step": label, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    def save(self) -> dict[str, Any]:
        out = {"name": self.name, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "passed": sum(s["ok"] for s in self.steps),
               "failed": sum(not s["ok"] for s in self.steps), "steps": self.steps}
        (HERE / "results").mkdir(exist_ok=True)
        (HERE / "results" / f"{self.name}.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
        return out
