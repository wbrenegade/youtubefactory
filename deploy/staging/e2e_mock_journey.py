"""MOCK end-to-end journey against the running LOCAL STAGING stack (HTTPS, real Postgres, SeaweedFS, Mailpit, separate processes).

    python deploy/staging/e2e_mock_journey.py

invite -> verify email (Mailpit) -> subscribe (fake Stripe checkout + signed TEST webhooks) -> billing page / portal / upgrade /
downgrade / failed payment + recovery / duplicate-subscription guard -> connect MOCK channel -> topic -> generate (fake engine:
no paid calls) -> review + signed S3 link -> publish now (mock) -> schedule (mock) -> ambiguous drill + reconcile -> analytics ->
scheduler (discovery + ready-buffer warning) -> export -> support -> cancellation -> deletion.
Never touches YouTube, Stripe, OpenAI or any real mailbox. Writes deploy/staging/results/e2e_mock_journey.json.
"""

from __future__ import annotations

import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from stagingkit import (BASE, CA, Report, reset_rate_limits, cli_invite, client, mail_subjects, send_webhook, signup_verified, wait_for)  # noqa: E402

PW = "staging-" + uuid.uuid4().hex[:16]
RUN = uuid.uuid4().hex[:6]
ADMIN, USER = "staging-admin@staging.test", f"beta.user.{RUN}@staging.test"


def main() -> int:
    reset_rate_limits()
    R = Report("e2e_mock_journey")
    anon = client()
    h = anon.get("/health")
    R.step("public health is minimal", h.status_code == 200 and h.json() == {"ok": True})
    banner = anon.get("/api/public/config").json()["banner"]
    R.step("banner says STAGING / MOCK YOUTUBE / SANDBOX email", (banner["environment"], banner["youtube"], banner["email"]) == ("STAGING", "MOCK YOUTUBE", "SANDBOX"), banner)
    R.step("HSTS + CSP headers", "strict-transport-security" in h.headers and "content-security-policy" in h.headers)
    R.step("signup is invite-only", anon.post("/api/auth/signup", json={"email": f"x{RUN}@staging.test", "password": PW, "inviteCode": "nope"}).status_code == 403)

    # ---- admin bootstrap (operator CLI invite; ADMIN_EMAILS + verified email)
    try:
        admin = client()
        r = admin.post("/api/auth/login", json={"email": ADMIN, "password": PW})
        if r.status_code != 200:
            try:
                admin = signup_verified(ADMIN, PW, cli_invite("e2e admin"), "Staging Admin")
            except RuntimeError:   # the admin exists from an earlier run (random password): recover it via the reset email
                from stagingkit import mail_token

                client().post("/api/auth/password-reset/request", json={"email": ADMIN})
                time.sleep(3)
                client().post("/api/auth/password-reset/confirm", json={"token": mail_token(ADMIN, "reset-password"), "password": PW})
                admin = client()
                admin.post("/api/auth/login", json={"email": ADMIN, "password": PW})
                admin.headers["X-CSRF-Token"] = admin.cookies.get("ytf_csrf") or ""
        else:
            admin.headers["X-CSRF-Token"] = admin.cookies.get("ytf_csrf") or ""
        me = admin.get("/api/auth/me").json()
        R.step("admin via operator invite + verified email", me.get("isAdmin") is True)
    except Exception as exc:  # noqa: BLE001
        R.step("admin via operator invite + verified email", False, str(exc)[:200])
        print(R.save())
        return 1
    health = admin.get("/api/admin/health").json()
    R.step("admin health: migration current, storage ok, email sandbox, mock youtube, https redirect",
           health["database"]["current"] and health["storage"]["ok"] and health["email"]["mode"] == "SANDBOX" and health["google"]["youtubeMode"] == "MOCK YOUTUBE"
           and health["google"]["redirectHttps"], {k: health[k] for k in ("database", "storage", "worker", "scheduler")})
    R.step("private beta caps active (max 5 users, invite-only)", health["betaCaps"]["maxUsers"] == 5 and banner["signup"] == "INVITE ONLY",
           health["betaCaps"])

    # ---- beta user: invite -> verify email
    code = admin.post("/api/admin/invites", json={"note": f"e2e {RUN}", "maxUses": 1}).json()["code"]
    u = signup_verified(USER, PW, code, "Beta Workspace")
    R.step("invite -> signup -> verified via Mailpit", u.get("/api/auth/me").json()["emailVerified"] is True)
    R.step("used invite cannot be reused", client().post("/api/auth/signup", json={"email": f"y{RUN}@staging.test", "password": PW, "inviteCode": code}).status_code == 403)
    ws = u.get("/api/auth/me").json()["workspace"]["id"]

    # ---- subscribe (fake Stripe + signed TEST-mode webhooks)
    co = u.post("/api/billing/checkout", json={"plan": "creator"})
    R.step("checkout session created (fake Stripe, TEST)", co.status_code == 200 and "stripe.test" in co.json()["url"], co.json().get("mode"))
    now = int(time.time())
    base_sub = {"id": f"sub_stg_{RUN}", "metadata": {"workspace_id": ws}, "status": "active", "current_period_start": now, "current_period_end": now + 30 * 86400,
                "cancel_at_period_end": False, "items": {"data": [{"price": {"id": "price_staging_fake_creator"}}]}}
    send_webhook("checkout.session.completed", {"client_reference_id": ws, "metadata": {"workspace_id": ws}, "subscription": base_sub["id"]}, event_id=f"evt_{RUN}_1", created=now)
    r = send_webhook("customer.subscription.created", base_sub, event_id=f"evt_{RUN}_2", created=now + 1)
    bill = u.get("/api/billing").json()
    R.step("webhook activates plan + credits", r.get("status") == "processed" and (bill["plan"], bill["status"]) == ("creator", "active"),
           {"plan": bill["plan"], "credits": bill["videoCreditsTotal"]})
    R.step("duplicate webhook is ignored", send_webhook("customer.subscription.created", base_sub, event_id=f"evt_{RUN}_2", created=now + 1).get("status") == "duplicate")
    dup = u.post("/api/billing/checkout", json={"plan": "pro"})
    R.step("second subscription routed to Manage billing", dup.status_code == 409 and dup.json()["detail"]["code"] == "MANAGE_BILLING")
    R.step("billing portal (fake TEST portal)", u.post("/api/billing/portal").status_code == 200)
    up = {**base_sub, "items": {"data": [{"price": {"id": "price_staging_fake_pro"}}]}}
    send_webhook("customer.subscription.updated", up, event_id=f"evt_{RUN}_3", created=now + 2)
    R.step("upgrade (portal -> webhook)", u.get("/api/billing").json()["plan"] == "pro")
    down = {**base_sub, "items": {"data": [{"price": {"id": "price_staging_fake_creator"}}]}}
    send_webhook("customer.subscription.updated", down, event_id=f"evt_{RUN}_4", created=now + 3)
    R.step("downgrade (portal -> webhook)", u.get("/api/billing").json()["plan"] == "creator")
    send_webhook("invoice.payment_failed", {"subscription": base_sub["id"], "metadata": {"workspace_id": ws}}, event_id=f"evt_{RUN}_5", created=now + 4)
    st = u.get("/api/billing").json()
    R.step("failed payment -> past_due (grace) + email", st["status"] == "past_due" and st["access"]["level"] == "grace"
           and wait_for(lambda: "Payment problem" in mail_subjects(USER), timeout=40, what="billing email"), st["access"]["reason"])
    send_webhook("invoice.paid", {"subscription": base_sub["id"], "metadata": {"workspace_id": ws}}, event_id=f"evt_{RUN}_6", created=now + 5)
    R.step("payment recovered -> active", u.get("/api/billing").json()["status"] == "active")
    R.step("stale (out-of-order) event ignored", send_webhook("customer.subscription.updated", {**base_sub, "status": "canceled"}, event_id=f"evt_{RUN}_old", created=now - 100)
           .get("status") == "stale")

    # ---- connect MOCK channel
    auth = u.post("/api/channels/connect").json()["authUrl"]
    page = u.get(auth.replace(BASE, ""))
    R.step("mock consent page (clearly labelled MOCK)", page.status_code == 200 and "MOCK YOUTUBE" in page.text)
    state = httpx.URL(auth).params["state"]
    r1 = u.get("/api/oauth/youtube/mock-approve", params={"state": state, "title": f"Staging Mock {RUN}"})
    r2 = u.get(r1.headers["location"])
    chans = u.get("/api/channels").json()
    R.step("mock channel connected", "connect=ok&added=1" in r2.headers.get("location", "") and len(chans) == 1, chans[0]["youtubeChannelId"] if chans else None)
    ch = chans[0]["id"]
    u.patch(f"/api/channels/{ch}", json={"domainProfile": "science"})

    # ---- topic -> generate -> review
    def make_video(title: str) -> str:
        t = u.post("/api/topics", json={"title": title, "domain": "science"}).json()["id"]
        j = u.post("/api/generate", json={"topicId": t, "channelId": ch, "requestId": f"e2e-{uuid.uuid4().hex[:12]}"}).json()
        done = wait_for(lambda: (lambda x: x if x["state"] in ("READY", "FAILED", "NEEDS_ATTENTION", "CANCELED") else None)(u.get(f"/api/jobs/{j['id']}").json()),
                        timeout=180, what="generation")
        if done["state"] != "READY":
            raise RuntimeError(f"generation ended {done['state']}: {done.get('message')}")
        return j["videoId"]

    vid = make_video(f"Why do stars twinkle at night? ({RUN})")
    v = u.get(f"/api/videos/{vid}").json()
    R.step("generation READY (worker process, fake engine, $0 provider cost)", v["status"] == "ready")
    R.step("video-ready email delivered to sandbox", wait_for(lambda: "Your video is ready" in mail_subjects(USER), timeout=40, what="video email"))
    media = httpx.get(v["videoUrl"], timeout=20, trust_env=False) if v["videoUrl"].startswith("http") else u.get(v["videoUrl"])
    R.step("signed S3 link (presigned via SeaweedFS) serves the private file", media.status_code == 200 and len(media.content) > 0, v["videoUrl"].split("?")[0][-40:])
    raw = httpx.get(v["videoUrl"].split("?")[0], timeout=20, trust_env=False) if v["videoUrl"].startswith("http") else None
    R.step("same object without signature is refused (private bucket)", raw is None or raw.status_code in (401, 403), raw.status_code if raw else "api-streamed")
    R.step("publishing requires approval first", u.post(f"/api/videos/{vid}/publish", json={"title": "x", "requestId": f"e2e-{uuid.uuid4().hex[:10]}"}).status_code == 409)
    u.post(f"/api/videos/{vid}/approve")

    # ---- publish now (mock)
    chk = u.post(f"/api/videos/{vid}/publish/check", json={"title": "Why stars twinkle", "requestId": "e2e-check-0001"}).json()
    R.step("pre-upload checklist passes", chk["ready"], [i["key"] for i in chk["items"] if not i["ok"]])
    p = u.post(f"/api/videos/{vid}/publish", json={"title": "Why stars twinkle", "visibility": "unlisted", "tags": ["astronomy"], "categoryId": "28",
                                                   "requestId": f"e2e-pub-{RUN}-1"}).json()
    att = wait_for(lambda: (lambda a: a if a and a[0]["state"] not in ("QUEUED", "VALIDATING", "UPLOADING") else None)(u.get(f"/api/videos/{vid}/publish-attempts").json()),
                   timeout=90, what="publish")
    R.step("publish now -> PUBLISHED (mock)", att[0]["state"] == "PUBLISHED", att[0]["youtubeVideoId"])
    R.step("duplicate publish blocked", u.post(f"/api/videos/{vid}/publish", json={"title": "again", "requestId": f"e2e-pub-{RUN}-2"}).status_code == 409)
    R.step("same request id returns the same job", u.post(f"/api/videos/{vid}/publish", json={"title": "Why stars twinkle", "requestId": f"e2e-pub-{RUN}-1"}).json().get("id") == p["id"])

    # ---- schedule (mock)
    vid2 = make_video(f"Why is Mars red? ({RUN})")
    u.post(f"/api/videos/{vid2}/approve")
    when = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    R.step("schedule in the past is refused", u.post(f"/api/videos/{vid2}/publish", json={"title": "Mars", "publishAt": "2020-01-01T09:00", "timezone": "UTC",
                                                                                     "requestId": f"e2e-sch-{RUN}-0"}).status_code == 409)
    sch = u.post(f"/api/videos/{vid2}/publish", json={"title": "Why is Mars red", "visibility": "public", "publishAt": when, "timezone": "UTC", "requestId": f"e2e-sch-{RUN}-1"})
    if sch.status_code != 202:
        raise RuntimeError(f"schedule request refused: {sch.status_code} {sch.text[:200]}")
    a2 = wait_for(lambda: (lambda a: a if a and a[0]["state"] not in ("QUEUED", "VALIDATING", "UPLOADING") else None)(u.get(f"/api/videos/{vid2}/publish-attempts").json()),
                  timeout=90, what="schedule")
    R.step("scheduled upload -> SCHEDULED, private until publishAt", a2[0]["state"] == "SCHEDULED" and a2[0]["visibility"] == "private", a2[0]["publishAt"])

    # ---- ambiguous drill + reconcile
    vid3 = make_video(f"Why do cats purr? ({RUN})")
    u.post(f"/api/videos/{vid3}/approve")
    amb = u.post(f"/api/videos/{vid3}/publish", json={"title": f"Cats purr [mock-ambiguous] {RUN}", "requestId": f"e2e-amb-{RUN}-1"})
    if amb.status_code != 202:
        raise RuntimeError(f"publish request refused: {amb.status_code} {amb.text[:200]}")
    a3 = wait_for(lambda: (lambda a: a if a and a[0]["state"] not in ("QUEUED", "VALIDATING", "UPLOADING") else None)(u.get(f"/api/videos/{vid3}/publish-attempts").json()),
                  timeout=90, what="ambiguous")
    R.step("lost confirmation -> AMBIGUOUS, not retried", a3[0]["state"] == "AMBIGUOUS" and u.get(f"/api/videos/{vid3}").json()["status"] == "publish_unknown")
    R.step("needs-attention email delivered", wait_for(lambda: "Needs your attention" in mail_subjects(USER), timeout=40, what="attention email"))
    rec = u.post(f"/api/publish-attempts/{a3[0]['id']}/reconcile", json={"action": "check"}).json()
    R.step("RECONCILE UPLOAD finds and links the video", rec.get("result") == "linked", rec.get("attempt", {}).get("youtubeVideoId"))

    # ---- analytics
    sync = u.post(f"/api/analytics/{ch}/sync")
    an = u.get(f"/api/analytics?channelId={ch}").json()
    R.step("analytics sync + report (views, watch time, avg duration, avg %, subscribers, trends, per video)",
           sync.status_code == 200 and an["last28Days"]["views"] > 0 and "trends" in an and len(an["videos"]) >= 1, {k: an["last28Days"][k] for k in ("views", "subscriberChange")})
    R.step("derived insights stay behind the flag", u.get(f"/api/analytics/insights?channelId={ch}").status_code == 404)

    # ---- scheduler: discovery + ready buffer warning
    prof = u.post("/api/automation", json={"channelId": ch, "name": f"Daily {RUN}", "weekdays": ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"],
                                           "publishTime": (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%H:00"), "timezone": "UTC",
                                           "productionLeadHours": 24, "topicStrategy": "AUTO_DISCOVERY", "readyBuffer": 1}).json()
    warn = u.post(f"/api/automation/{prof['id']}/enabled", json={"enabled": True})
    R.step("ready buffer > 0 needs an explicit acknowledgement", warn.status_code == 409 and warn.json()["detail"]["code"] == "BUFFER_WARNING")
    R.step("enable with acknowledgement", u.post(f"/api/automation/{prof['id']}/enabled", json={"enabled": True, "acknowledgeBufferWarning": True}).status_code == 200)
    auto = wait_for(lambda: [j for j in u.get("/api/jobs").json() if j["source"] == "automation"], timeout=90, what="scheduler job")
    R.step("scheduler process created automation job(s) from discovered topics", bool(auto), len(auto))
    u.post(f"/api/automation/{prof['id']}/enabled", json={"enabled": False})
    for j in auto:
        u.post(f"/api/jobs/{j['id']}/cancel")

    # ---- export + support
    u.post("/api/auth/reauth", json={"password": PW})
    ex = u.post("/api/account/export")
    R.step("export my data (no secrets)", ex.status_code == 200 and "password_hash" not in ex.text and "encrypted_refresh_token" not in ex.text and "mock1." not in ex.text)
    sp = u.post("/api/support", json={"subject": "E2E support check", "message": "Testing the support form from the staging journey."})
    R.step("support ticket created (safe ids only)", sp.status_code == 201 and sp.json()["workspaceId"] == ws)

    # ---- observability (admin)
    ob = admin.get("/api/admin/observability").json()
    R.step("observability: workers + scheduler healthy, quota estimate, emails sent", ob["workers"]["healthy"] >= 1 and ob["scheduler"]["healthy"]
           and ob["youtubeQuota"]["estimatedUnitsUsed"] > 0 and ob["email"]["byStatus"].get("sent", 0) > 0,
           {"quota": ob["youtubeQuota"]["estimatedUnitsUsed"], "emails": ob["email"]["byStatus"], "uploads": ob["uploads"]["byState"]})

    # ---- cancellation
    send_webhook("customer.subscription.deleted", {**base_sub, "status": "canceled", "ended_at": int(time.time())}, event_id=f"evt_{RUN}_9", created=now + 10)
    b2 = u.get("/api/billing").json()
    R.step("cancellation -> read-only, data kept", b2["status"] == "canceled" and b2["access"]["level"] == "read_only" and u.get(f"/api/videos/{vid}").status_code == 200,
           b2["access"]["reason"])

    # ---- deletion (grace 0 in staging; scheduler housekeeping purges)
    u.post("/api/auth/reauth", json={"password": PW})
    d = u.post("/api/workspace/delete")
    R.step("deletion requested", d.status_code == 200)
    gone = wait_for(lambda: u.get("/api/auth/me").status_code == 401, timeout=120, what="purge")
    R.step("workspace purged by the scheduler; account removed", gone and client().post("/api/auth/login", json={"email": USER, "password": PW}).status_code == 401)
    out = R.save()
    print({"passed": out["passed"], "failed": out["failed"]})
    return 0 if out["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
