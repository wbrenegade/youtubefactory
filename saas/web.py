"""SaaS web API (youtube-factory-web). Never runs the generation pipeline inline: it validates, enqueues and returns a job id.

Security defaults: request ids, structured logs without secrets, secure headers, CORS limited to configured origins, request size
limits, cookie sessions + CSRF on every mutation, DB-backed rate limits, tenant scoping via saas/tenancy.py, admin namespace guarded
by platform-admin + CSRF and fully audited.
"""

import json  # no `from __future__ import annotations`: FastAPI must resolve the request models defined inside create_app
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import account as AC
from . import analytics_service as AS
from . import auth as AU
from . import billing as BL
from . import characters as CH
from . import email as EM
from . import jobs as JB
from . import library as LIB
from . import observability as OB
from . import publishing as PB
from . import footage as FT
from . import voices as VO
from . import quota as Q
from . import thumbnails as TH
from . import youtube as YT
from .models import (Asset, AuditEvent, AuthSession, AutomationProfile, AutomationSlot, Channel, Character, GenerationJob, Invite, JobEvent, Notification, PublishAttempt, Subscription,
                     SupportRequest, Topic, UsageLedger, User, Video, WorkerHeartbeat, Workspace, WorkspaceMembership, AnalyticsDaily, AnalyticsConnection,
                     EmailOutbox)
from .platform import Platform, audit
from .security import redact, safe_display_name, sniff_upload, verify_url_params
from .storage import attachment_header, safe_download_name, signed_url, storage_bytes_for, store_bytes
from .tenancy import TenantContext, get_owned, list_owned

log = logging.getLogger("ytf.saas.web")
SESSION_COOKIE, CSRF_COOKIE = "ytf_session", "ytf_csrf"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
FRONTEND_DIST = Path(__file__).resolve().parents[1] / "ui" / "frontend" / "dist"
DEV_TEMPLATE = ('<!doctype html><html lang="en"><head><meta charset="UTF-8" /><title>FaceFree</title></head>'
                '<body><div id="root"></div></body></html>')


def create_app(platform: Platform) -> FastAPI:
    problems = platform.settings.validate()
    if problems and platform.settings.mode == "saas":
        raise RuntimeError("Refusing to start: " + "; ".join(problems))
    app = FastAPI(title="FaceFree SaaS", docs_url=None if platform.settings.is_production else "/api/docs", redoc_url=None, openapi_url=None if platform.settings.is_production else "/api/openapi.json")
    app.state.platform = platform
    # character pictures are presigned object-storage URLs on their own host (files.<domain>): images must be allowed from it
    files_origin = "/".join((platform.settings.s3_public_endpoint or platform.settings.s3_endpoint).split("/")[:3])
    img_files = f" {files_origin}" if files_origin.startswith(("https://", "http://")) else ""

    # ---- middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        rid = "".join(ch for ch in rid if ch.isalnum() or ch in "-_")[:40] or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        limit = platform.settings.max_upload_bytes if request.url.path.startswith("/api/uploads") else platform.settings.max_request_bytes
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > limit:
            return JSONResponse(status_code=413, content={"detail": "Request too large."}, headers={"x-request-id": rid})
        origin = request.headers.get("origin")
        if request.method not in SAFE_METHODS and origin and origin not in platform.settings.cors_origins:
            # cross-site form posts / login CSRF: browsers always send Origin on cross-origin mutations
            return JSONResponse(status_code=403, content={"detail": "Cross-origin request refused."}, headers={"x-request-id": rid})
        started = time.monotonic()
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(self), geolocation=()")
        response.headers.setdefault("Content-Security-Policy", f"default-src 'self'; img-src 'self' data: https://i.ytimg.com https://yt3.ggpht.com{img_files}; media-src 'self' blob: https:; "
                                    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; frame-ancestors 'none'; "
                                    "base-uri 'self'; form-action 'self' https://checkout.stripe.com https://billing.stripe.com https://accounts.google.com")
        if platform.settings.public_base_url.startswith("https://"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        log.info(json.dumps({"event": "request", "request_id": rid, "method": request.method, "path": request.url.path, "status": response.status_code,
                             "duration_ms": round((time.monotonic() - started) * 1000)}))
        return response

    if platform.settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=platform.settings.cors_origins, allow_credentials=True,
                           allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-Id"])

    def _db():
        # Committed BEFORE the response is sent (scope="function" below): a failing commit (constraint violation, lost
        # connection) becomes an error response instead of a "success" for data that was rolled back (Phase 17 fix).
        with platform.db.session() as s:
            yield s

    def after_response():
        yield
        try:   # after the response: record Google quota usage, deliver email queued by this request
            Q.flush(platform)
            EM.dispatch_pending(platform, only_if_queued_here=True)
        except Exception as exc:  # noqa: BLE001 - never fail a finished request over bookkeeping
            OB.capture_exception(exc, where="post-request")

    app.router.dependencies.append(Depends(after_response))
    db = _db

    def rate(bucket: str, subject: str) -> None:
        with platform.db.session() as rs:   # committed on its own: failed requests still count
            AC.check_rate(rs, platform, bucket, subject)

    from .security import client_ip, parse_trusted_proxies

    trusted_proxies = parse_trusted_proxies(platform.settings.trusted_proxy_cidrs)

    def ip(request: Request) -> str:
        # forwarded headers count only when the direct peer is an explicitly trusted proxy (TRUSTED_PROXY_CIDRS)
        return client_ip(request.client.host if request.client else None, request.headers.get("x-forwarded-for"), trusted_proxies)

    def ctx_dep(request: Request, s: Session = Depends(db, scope="function")) -> TenantContext:
        resolved = AU.resolve_session(s, platform, request.cookies.get(SESSION_COOKIE))
        if resolved is None:
            raise HTTPException(status_code=401, detail="Please log in.")
        sess, user, member = resolved
        if request.method not in SAFE_METHODS:
            AU.check_csrf(sess, request.headers.get("x-csrf-token"))
        request.state.session = sess
        request.state.user = user
        return AU.context_for(sess, user, member)

    def admin_dep(ctx: TenantContext = Depends(ctx_dep)) -> TenantContext:
        if not ctx.is_platform_admin:
            raise HTTPException(status_code=404, detail="Not found.")
        return ctx

    def set_session_cookies(resp: Response, new: AU.NewSession) -> None:
        max_age = platform.settings.session_ttl_hours * 3600
        resp.set_cookie(SESSION_COOKIE, new.token, max_age=max_age, httponly=True, secure=platform.settings.secure_cookies, samesite="lax", path="/")
        resp.set_cookie(CSRF_COOKIE, new.csrf, max_age=max_age, httponly=False, secure=platform.settings.secure_cookies, samesite="lax", path="/")

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        rid = getattr(request.state, "request_id", "")
        OB.capture_exception(exc, request_id=rid, path=request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Something went wrong on our side.", "requestId": rid}, headers={"x-request-id": rid})

    r = APIRouter(prefix="/api")

    # ---------------------------------------------------------------- health
    @app.api_route("/health", methods=["GET", "HEAD"])   # HEAD: uptime monitors
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.api_route("/ready", methods=["GET", "HEAD"])
    def ready() -> JSONResponse:
        checks: dict[str, Any] = {}
        try:
            with platform.db.session() as s:
                s.execute(select(1))
                checks["database"] = True
                now = platform.now()
                beats = s.scalars(select(WorkerHeartbeat)).all()
                def fresh(kind: str) -> bool:
                    from datetime import timezone as tz
                    return any(b.kind == kind and ((b.last_seen if b.last_seen.tzinfo else b.last_seen.replace(tzinfo=tz.utc)) > now - __import__("datetime").timedelta(minutes=2)) for b in beats)
                checks["worker"] = fresh("worker")
                checks["scheduler"] = fresh("scheduler")
                checks["queue"] = True   # the queue is the database
        except Exception:  # noqa: BLE001
            checks["database"] = False
        try:
            checks["storage"] = platform.storage.exists("ws/00000000-0000-0000-0000-000000000000/working/00000000-0000-0000-0000-000000000000.json") in (True, False)
        except Exception:  # noqa: BLE001
            checks["storage"] = False
        ok = bool(checks.get("database") and checks.get("storage"))
        return JSONResponse(status_code=200 if ok else 503, content={"ready": ok, "checks": checks})

    # ---------------------------------------------------------------- public config
    @r.get("/public/config")
    def public_config(s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        plans = [{"key": p["key"], "name": p["name"], "tagline": p["tagline"], "purchasable": p["purchasable"], "displayPrice": p.get("display_price"),
                  "limits": p["limits"], "features": p["features"], "checkoutAvailable": bool(platform.settings.stripe_prices.get(p["key"])),
                  "annualDisplayPrice": p.get("annual_display_price"), "annualCheckoutAvailable": bool(platform.settings.stripe_annual_prices.get(p["key"]))}
                 for p in platform.plans.values()]
        m = platform.maintenance(s)
        legal = {"operatorName": platform.settings.operator_name, "supportEmail": platform.settings.support_email}
        addons = [{"key": a["key"], "name": a["name"], "tagline": a.get("tagline", ""), "displayPrice": a.get("display_price"), "limits": a.get("limits", {}),
                   "eligiblePlans": a.get("eligible_plans", []), "checkoutAvailable": bool(platform.settings.stripe_addon_prices.get(a["key"]))}
                  for a in platform.addons.values() if platform.flag(s, a.get("flag") or a["key"])]
        packs = [{"key": k, "name": p["name"], "videos": p["videos"], "displayPrice": p.get("display_price"),
                  "checkoutAvailable": bool(platform.settings.stripe_pack_prices.get(k))} for k, p in platform.packs.items()]
        return {"banner": platform.settings.banner(), "plans": plans, "addons": addons, "packs": packs,
                "referralBonusVideos": int(platform.referral.get("bonus_videos") or 0), "signupMode": platform.signup_mode(s), "flags": platform.flags(s), "legal": legal,
                "maintenance": {"enabled": bool(m.get("enabled")), "message": m.get("message") or ""},
                "youtubePrivateLock": platform.settings.youtube_private_lock}

    # ---------------------------------------------------------------- auth
    class SignupIn(BaseModel):
        email: str = Field(max_length=320)
        password: str = Field(max_length=256)
        workspaceName: str = Field(default="", max_length=120)
        inviteCode: str = Field(default="", max_length=100)
        referralCode: str = Field(default="", max_length=32)

    @r.post("/auth/signup", status_code=201)
    def signup_route(body: SignupIn, request: Request, response: Response, s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("signup", ip(request))
        res = AU.signup(s, platform, email=body.email, password=body.password, workspace_name=body.workspaceName, invite_code=body.inviteCode, referral_code=body.referralCode)
        if res.status == "active":
            new = AU.create_session(s, platform, res.user, res.workspace.id, ip=ip(request), user_agent=request.headers.get("user-agent", ""))
            set_session_cookies(response, new)
        return {"status": res.status, "message": "Account created. Check your email to verify it." if res.status == "active" else "Thanks! Your account is waiting for approval."}

    class LoginIn(BaseModel):
        email: str = Field(max_length=320)
        password: str = Field(max_length=256)

    @r.post("/auth/login")
    def login_route(body: LoginIn, request: Request, response: Response, s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("login", ip(request))
        rate("login", "email:" + body.email.strip().lower()[:200])
        new = AU.login(s, platform, email=body.email, password=body.password, ip=ip(request), user_agent=request.headers.get("user-agent", ""))
        set_session_cookies(response, new)
        return {"ok": True}

    @r.post("/auth/logout")
    def logout_route(request: Request, response: Response, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        sess = s.get(AuthSession, ctx.session_id)
        AU.logout(s, platform, sess)
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(CSRF_COOKIE, path="/")
        return {"ok": True}

    @r.get("/auth/me")
    def me(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        user, ws = s.get(User, ctx.user_id), s.get(Workspace, ctx.workspace_id)
        return {"email": user.email, "emailVerified": user.email_verified_at is not None, "role": ctx.role, "isAdmin": ctx.is_platform_admin,
                "workspace": {"id": ws.id, "name": ws.name, "status": ws.status, "deletionScheduledFor": ws.deletion_scheduled_for,
                              "generationDisabled": ws.generation_disabled, "publishingDisabled": ws.publishing_disabled},
                "onboarded": bool(platform.setting(s, f"onboarded:{ws.id}", False))}

    class TokenIn(BaseModel):
        token: str = Field(max_length=200)

    @r.post("/auth/verify-email")
    def verify_route(body: TokenIn, s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        AU.verify_email(s, platform, body.token)
        return {"ok": True}

    @r.post("/auth/verify-email/resend")
    def verify_resend(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("verify_resend", ctx.user_id)
        AU.resend_verification(s, platform, s.get(User, ctx.user_id))
        return {"ok": True}

    @r.get("/account/notifications")
    def get_prefs(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return {"email": EM.preferences(s.get(User, ctx.user_id)), "alwaysSent": ["verify_email", "reset_password"]}

    class PrefsIn(BaseModel):
        email: dict[str, bool]

    @r.patch("/account/notifications")
    def set_prefs(body: PrefsIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        u = s.get(User, ctx.user_id)
        u.notification_prefs = {**EM.preferences(u), **{k: bool(v) for k, v in body.email.items() if k in EM.DEFAULT_PREFS}}
        audit(s, "account.notification_prefs", actor=ctx.user_id, workspace_id=ctx.workspace_id, details=u.notification_prefs)
        return {"email": EM.preferences(u)}

    @r.post("/account/export")
    def export(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> JSONResponse:
        rate("export", ctx.user_id)
        AU.require_recent_auth(platform, s.get(AuthSession, ctx.session_id))
        data = AC.export_workspace(s, platform, ctx)
        return JSONResponse(content=json.loads(json.dumps(data, default=str)),
                            headers={"Content-Disposition": 'attachment; filename="youtubefactory-export.json"', "Cache-Control": "no-store"})

    class SupportIn(BaseModel):
        subject: str = Field(min_length=3, max_length=200)
        message: str = Field(min_length=5, max_length=5000)
        relatedRequestId: str = Field(default="", max_length=40)

    @r.post("/support", status_code=201)
    def support(body: SupportIn, request: Request, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("support", ctx.user_id)
        rid = "".join(ch for ch in (body.relatedRequestId or request.state.request_id) if ch.isalnum() or ch in "-_")[:40]
        tr = AC.create_support_request(s, platform, ctx, subject=body.subject, message=body.message, request_id=rid)
        return {"id": tr.id, "workspaceId": ctx.workspace_id, "requestId": rid, "message": "Thanks. Our team will reply by email."}

    class EmailIn(BaseModel):
        email: str = Field(max_length=320)

    @r.post("/auth/password-reset/request")
    def reset_request(body: EmailIn, request: Request, s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("password_reset", ip(request))
        return AU.request_password_reset(s, platform, body.email)

    class ResetIn(BaseModel):
        token: str = Field(max_length=200)
        password: str = Field(max_length=256)

    @r.post("/auth/password-reset/confirm")
    def reset_confirm(body: ResetIn, request: Request, s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("password_reset", ip(request))
        AU.reset_password(s, platform, body.token, body.password)
        return {"ok": True}

    class PasswordIn(BaseModel):
        password: str = Field(max_length=256)

    @r.post("/auth/reauth")
    def reauth(body: PasswordIn, request: Request, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("login", "reauth:" + ctx.user_id)
        AU.reauthenticate(s, platform, s.get(AuthSession, ctx.session_id), s.get(User, ctx.user_id), body.password)
        return {"ok": True}

    # ---------------------------------------------------------------- workspace / onboarding / deletion
    @r.get("/workspace")
    def workspace(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        usage = BL.usage_summary(s, platform, ctx.workspace_id)
        return {"usage": usage, "storageBytes": storage_bytes_for(s, ctx.workspace_id), "flags": platform.flags(s), "banner": platform.settings.banner(),
                "maintenance": platform.maintenance(s)}

    @r.post("/onboarding/complete")
    def onboarding_complete(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        platform.set_setting(s, f"onboarded:{ctx.workspace_id}", True, ctx.user_id)
        return {"ok": True}

    @r.post("/workspace/delete")
    def delete_ws(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        AU.require_recent_auth(platform, s.get(AuthSession, ctx.session_id))
        ws = AC.request_deletion(s, platform, ctx)
        return {"status": ws.status, "scheduledFor": ws.deletion_scheduled_for,
                "message": "Deletion is scheduled. You can cancel until then. YouTube channels and videos on YouTube are not deleted."}

    @r.post("/workspace/delete/cancel")
    def cancel_delete(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ws = AC.cancel_deletion(s, platform, ctx)
        return {"status": ws.status}

    # ---------------------------------------------------------------- topics
    class TopicIn(BaseModel):
        title: str = Field(min_length=8, max_length=240)
        domain: str = Field(default="general_education", max_length=40)
        notes: str = Field(default="", max_length=2000)
        characterId: str | None = Field(default=None, max_length=40)
        clipModel: str | None = Field(default=None, max_length=16)
        style: str | None = Field(default=None, max_length=40)
        design: dict[str, Any] | None = None
        voice: str | None = Field(default=None, max_length=60)
        pace: str | None = Field(default=None, max_length=12)
        format: str | None = Field(default=None, max_length=16)
        music: str | None = Field(default=None, max_length=16)
        clipSource: str | None = Field(default=None, max_length=8)

    def topic_json(t: Topic) -> dict[str, Any]:
        from scripts.youtube_factory.core.formats import normalize

        return {"id": t.id, "title": t.title, "domain": t.domain, "notes": t.notes, "status": t.status, "source": t.source, "createdAt": t.created_at,
                "characterId": t.character_id, "clipModel": t.clip_model, "style": t.style, "design": t.design, "voice": t.voice, "pace": t.pace,
                "format": t.format, "detectedFormat": normalize(t.format, t.title), "music": t.music,
                "clipSource": t.clip_source or "auto"}

    def checked_music(music: str | None) -> str | None:
        """None/"" = the workspace default; "auto" (by video type), "none", or one of music.MOODS."""
        from scripts.youtube_factory.music import CHOICES

        if not music:
            return None
        if music not in CHOICES:
            raise HTTPException(status_code=422, detail="Choose one of the listed music options.")
        return music

    def checked_clip_source(s: Session, ctx: TenantContext, source: str | None) -> str | None:
        """None/""/"auto" = FaceFree picks every clip; "both" = the customer's clips plus FaceFree's picks; "mine" = only theirs."""
        if not source or source == "auto":
            return None
        if source not in ("both", "mine"):
            raise HTTPException(status_code=422, detail="Choose one of the listed clip options.")
        BL.can_upload_footage(s, platform, ctx.workspace_id).raise_if_denied()
        return source

    def checked_format(fmt: str | None) -> str | None:
        """None/"" or "auto" = detect from the title; otherwise one of core/formats.FORMATS."""
        from scripts.youtube_factory.core.formats import FORMATS

        if not fmt or fmt == "auto":
            return None
        if fmt not in FORMATS:
            raise HTTPException(status_code=422, detail="Choose one of the listed video types.")
        return fmt

    def video_styles() -> list[dict[str, Any]]:
        """The looks a customer can pick (themes/*.json): id, name, the colours to preview it with and the design the editor starts from."""
        from scripts.youtube_factory.core.design import design_of

        out = []
        for p in sorted((Path(__file__).resolve().parents[1] / "themes").glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            pal = d.get("palette") or {}

            def hexc(k: str) -> str:
                return "#%02x%02x%02x" % tuple(pal.get(k) or (0, 0, 0))
            label = str(d.get("label") or p.stem)
            out.append({"id": d.get("id") or p.stem, "name": label.split(" (")[0],
                        "description": label.split(" (", 1)[1].rstrip(")") if " (" in label else "",
                        "colors": {"background": hexc("BG_TOP"), "background2": hexc("BG_BOTTOM"), "panel": hexc("PANEL"), "accent": hexc("BLUE"), "accent2": hexc("CYAN"), "text": hexc("INK")},
                        "design": design_of(d)})
        return out

    def checked_style(style: str | None) -> str | None:
        """None or "" = FaceFree switches looks automatically; otherwise one of video_styles()."""
        if not style:
            return None
        if style not in {x["id"] for x in video_styles()}:
            raise HTTPException(status_code=422, detail="Choose one of the listed styles.")
        return style

    def checked_design(design: dict[str, Any] | None) -> dict[str, Any] | None:
        """The customer's own colours, fonts and layout, cleaned (core/design.normalize)."""
        from scripts.youtube_factory.core.design import normalize

        try:
            return normalize(design)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @r.get("/styles")
    def styles(ctx: TenantContext = Depends(ctx_dep)) -> dict[str, Any]:
        from scripts.youtube_factory.core.design import BODY_FONTS, FONTS

        return {"styles": video_styles(), "fonts": [{"id": k, "name": f[0], "css": f[1], "body": k in BODY_FONTS} for k, f in FONTS.items()]}

    # ---------------------------------------------------------------- custom designs (scripts/youtube_factory/core/design.py)
    MAX_DESIGNS = 20

    class DesignIn(BaseModel):
        style: str | None = Field(default=None, max_length=40)
        design: dict[str, Any] | None = None

    class SavedDesignIn(DesignIn):
        name: str = Field(min_length=1, max_length=40)
        makeDefault: bool = False

    class DefaultDesignIn(BaseModel):
        id: str | None = Field(default=None, max_length=40)

    def designs_json(ws: Workspace) -> dict[str, Any]:
        d = ws.designs or {}
        return {"saved": d.get("saved") or [], "defaultId": d.get("defaultId"), "max": MAX_DESIGNS}

    @r.post("/designs/preview")
    def preview_design(body: DesignIn, ctx: TenantContext = Depends(ctx_dep)) -> dict[str, Any]:
        """The colours the video will use: picked ones that would be hard to read are adjusted. Stores nothing."""
        from scripts.youtube_factory.core.design import preview_colors
        from scripts.youtube_factory.core.themes import DEFAULT_THEME, load_theme

        theme = load_theme(Path(__file__).resolve().parents[1], checked_style(body.style) or DEFAULT_THEME)
        return {"colors": preview_colors(theme, checked_design(body.design))}

    @r.get("/designs")
    def list_designs(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return designs_json(s.get(Workspace, ctx.workspace_id))

    @r.post("/designs", status_code=201)
    def save_design(body: SavedDesignIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Saves a design under a name; the same name again replaces it."""
        import uuid

        name, design = " ".join(body.name.split()), checked_design(body.design)
        if not name:
            raise HTTPException(status_code=422, detail="Give the design a name.")
        if not design:
            raise HTTPException(status_code=422, detail="Change something in the design first.")
        ws = s.scalar(select(Workspace).where(Workspace.id == ctx.workspace_id).with_for_update())
        d = designs_json(ws)
        old = next((x for x in d["saved"] if x["name"].casefold() == name.casefold()), None)
        if old is None and len(d["saved"]) >= MAX_DESIGNS:
            raise HTTPException(status_code=409, detail=f"You can save up to {MAX_DESIGNS} designs. Delete one first.")
        item = {"id": old["id"] if old else uuid.uuid4().hex[:12], "name": name, "style": checked_style(body.style), "design": design}
        ws.designs = {"saved": [item if x["id"] == item["id"] else x for x in d["saved"]] + ([] if old else [item]),
                      "defaultId": item["id"] if body.makeDefault else d["defaultId"]}
        return {**designs_json(ws), "id": item["id"]}

    @r.put("/designs/default")
    def set_default_design(body: DefaultDesignIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """The design new videos use when nothing is picked for them; null = FaceFree switches looks."""
        ws = s.scalar(select(Workspace).where(Workspace.id == ctx.workspace_id).with_for_update())
        d = designs_json(ws)
        if body.id and body.id not in {x["id"] for x in d["saved"]}:
            raise HTTPException(status_code=404, detail="Not found.")
        ws.designs = {"saved": d["saved"], "defaultId": body.id or None}
        return designs_json(ws)

    @r.delete("/designs/{design_id}")
    def delete_design(design_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Videos and series that use it keep their own copy."""
        ws = s.scalar(select(Workspace).where(Workspace.id == ctx.workspace_id).with_for_update())
        d = designs_json(ws)
        if design_id not in {x["id"] for x in d["saved"]}:
            raise HTTPException(status_code=404, detail="Not found.")
        ws.designs = {"saved": [x for x in d["saved"] if x["id"] != design_id], "defaultId": None if d["defaultId"] == design_id else d["defaultId"]}
        return designs_json(ws)

    def clip_models() -> dict[str, Any]:
        from scripts.youtube_factory.visuals.ai_clips import clip_cfg

        return clip_cfg(json.loads((Path(__file__).resolve().parents[1] / "data" / "visual_policy.json").read_text(encoding="utf-8")))

    def checked_clip_model(s: Session, ctx: TenantContext, model: str | None) -> str | None:
        """None = the default model; "none" turns clips off for the topic; a named model needs a plan with AI clips."""
        if model in (None, "", "none"):
            return model or None
        if model not in (clip_models().get("models") or {}):
            raise HTTPException(status_code=422, detail="Choose a supported clip model.")
        BL.can_use_ai_clips(s, platform, ctx.workspace_id).raise_if_denied()
        return model

    def owned_character_id(s: Session, ctx: TenantContext, character_id: str | None) -> str | None:
        if not character_id:
            return None
        BL.can_use_characters(s, platform, ctx.workspace_id).raise_if_denied()
        c = get_owned(s, Character, character_id, ctx)
        if c.deleted_at is not None:
            raise HTTPException(status_code=404, detail="Not found.")
        return c.id

    @r.get("/topics")
    def topics(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        return [topic_json(t) for t in list_owned(s, Topic, ctx, order_by=Topic.created_at.desc()) if t.series_id is None]   # episodes show under their series

    @r.post("/topics", status_code=201)
    def create_topic(body: TopicIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        domains = {p.stem for p in (Path(__file__).resolve().parents[1] / "profiles").glob("*.json")}
        if body.domain not in domains:
            raise HTTPException(status_code=422, detail="Choose a supported topic profile.")
        title, character_id = " ".join(body.title.split()), owned_character_id(s, ctx, body.characterId)
        clip_model = checked_clip_model(s, ctx, body.clipModel)
        style, design = checked_style(body.style), checked_design(body.design)
        voice, pace = VO.checked_voice(s, platform, ctx.workspace_id, body.voice), VO.checked_pace(body.pace)
        fmt = checked_format(body.format)
        music = checked_music(body.music)
        clip_source = checked_clip_source(s, ctx, body.clipSource)
        same = s.scalar(select(Topic).where(Topic.workspace_id == ctx.workspace_id, Topic.title == title, Topic.domain == body.domain,
                                            Topic.status == "ready").limit(1))
        if same is not None:   # a double-clicked Save (or the same idea typed twice): keep one unused topic
            same.character_id, same.clip_model, same.notes, same.style = character_id, clip_model, body.notes.strip() or same.notes, style
            same.design = design
            same.voice, same.pace, same.format, same.music, same.clip_source = voice, pace, fmt, music, clip_source
            return topic_json(same)
        t = Topic(workspace_id=ctx.workspace_id, title=title, domain=body.domain, notes=body.notes.strip() or None, created_by=ctx.user_id,
                  character_id=character_id, clip_model=clip_model, style=style, design=design, voice=voice, pace=pace, format=fmt, music=music,
                  clip_source=clip_source)
        s.add(t)
        s.flush()
        return topic_json(t)

    class TopicCharacterIn(BaseModel):
        characterId: str | None = Field(default=None, max_length=40)

    @r.put("/topics/{topic_id}/character")
    def set_topic_character(topic_id: str, body: TopicCharacterIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.character_id = owned_character_id(s, ctx, body.characterId)
        return topic_json(t)

    class TopicClipsIn(BaseModel):
        clipModel: str | None = Field(default=None, max_length=16)

    @r.put("/topics/{topic_id}/clips")
    def set_topic_clips(topic_id: str, body: TopicClipsIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.clip_model = checked_clip_model(s, ctx, body.clipModel)
        return topic_json(t)

    class TopicStyleIn(BaseModel):
        style: str | None = Field(default=None, max_length=40)
        design: dict[str, Any] | None = None

    @r.put("/topics/{topic_id}/style")
    def set_topic_style(topic_id: str, body: TopicStyleIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.style, t.design = checked_style(body.style), checked_design(body.design)
        return topic_json(t)

    # ---------------------------------------------------------------- background music (scripts/youtube_factory/music.py)
    class MusicIn(BaseModel):
        music: str | None = Field(default=None, max_length=16)

    @r.get("/music")
    def music_options(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """The beds a customer can pick (each with a short sample at /assets/music/<id>.mp3) and the workspace default."""
        from scripts.youtube_factory.music import DESCRIPTIONS, FORMAT_MOOD, LABELS, MOODS

        ws = s.get(Workspace, ctx.workspace_id)
        return {"moods": [{"id": m, "name": LABELS[m], "description": DESCRIPTIONS[m], "sample": f"/assets/music/{m}.mp3"} for m in MOODS],
                "auto": {f: m for f, m in FORMAT_MOOD.items()}, "default": (ws.music if ws else None) or "auto"}

    @r.put("/music/default")
    def set_default_music(body: MusicIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ws = s.get(Workspace, ctx.workspace_id)
        ws.music = checked_music(body.music)
        if ws.music == "auto":
            ws.music = None
        return {"default": ws.music or "auto"}

    @r.put("/topics/{topic_id}/music")
    def set_topic_music(topic_id: str, body: MusicIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.music = checked_music(body.music)
        return topic_json(t)

    # ---------------------------------------------------------------- voices (saas/voices.py): narrator, pace, the customer's own voice
    class VoiceChoiceIn(BaseModel):
        voice: str | None = Field(default=None, max_length=60)
        pace: str | None = Field(default=None, max_length=12)

    @r.get("/voices")
    def voices(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from scripts.youtube_factory.core.voices import DEFAULT_PACE, DEFAULT_VOICE, PREMIUM_DEFAULT, public_narrators, public_paces, public_premium

        ws = s.get(Workspace, ctx.workspace_id)
        allowed = BL.can_clone_voice(s, platform, ctx.workspace_id)
        premium = BL.can_use_premium_voice(s, platform, ctx.workspace_id)
        default_voice = (ws.voice if ws else None) or (PREMIUM_DEFAULT if premium.ok else DEFAULT_VOICE)
        return {"narrators": public_narrators(), "premium": public_premium(), "paces": public_paces(),
                "canPremium": {"allowed": premium.ok, "reason": premium.reason},
                "own": [VO.public_voice(v) for v in VO.list_voices(s, ctx.workspace_id)],
                "canClone": {"allowed": allowed.ok, "reason": allowed.reason}, "max": VO.MAX_VOICES, "consentText": VO.CONSENT_TEXT,
                "default": {"voice": default_voice, "pace": (ws.pace if ws else None) or DEFAULT_PACE}}

    @r.put("/voices/default")
    def set_default_voice(body: VoiceChoiceIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ws = s.get(Workspace, ctx.workspace_id)
        ws.voice, ws.pace = VO.checked_voice(s, platform, ctx.workspace_id, body.voice), VO.checked_pace(body.pace)
        return {"voice": ws.voice, "pace": ws.pace}

    @r.put("/topics/{topic_id}/voice")
    def set_topic_voice(topic_id: str, body: VoiceChoiceIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.voice, t.pace = VO.checked_voice(s, platform, ctx.workspace_id, body.voice), VO.checked_pace(body.pace)
        return topic_json(t)

    @r.post("/uploads/voice", status_code=201)
    async def upload_voice(request: Request, name: str = "", consent: bool = False, ctx: TenantContext = Depends(ctx_dep),
                           s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """The raw recording is the request body (audio/webm from the browser recorder, or an uploaded MP3/WAV/M4A)."""
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype not in VO.AUDIO_TYPES:
            raise HTTPException(status_code=415, detail="Upload an audio file (MP3, WAV, M4A or WebM).")
        data = await request.body()
        return VO.public_voice(VO.create_voice(s, platform, ctx, name=name, data=data, consent=consent))

    @r.delete("/voices/{voice_id}", status_code=204)
    def delete_voice(voice_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> None:
        VO.delete_voice(s, platform, ctx, voice_id.removeprefix("clone:"))

    # ---------------------------------------------------------------- video type + the customer's own footage (saas/footage.py)
    class FormatIn(BaseModel):
        format: str | None = Field(default=None, max_length=16)

    @r.get("/formats")
    def formats(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from scripts.youtube_factory.core.formats import FORMATS, LABELS

        allowed = BL.can_upload_footage(s, platform, ctx.workspace_id)
        return {"formats": [{"id": f, "name": LABELS[f]} for f in FORMATS], "footage": {"allowed": allowed.ok, "reason": allowed.reason,
                "maxBytes": FT.MAX_BYTES, "maxSeconds": FT.MAX_SECONDS, "maxPerTopic": FT.MAX_PER_TOPIC, "partSize": FT.PART_SIZE, "maxLabel": FT.MAX_LABEL,
                "consentText": FT.CONSENT_TEXT}}

    @r.put("/topics/{topic_id}/format")
    def set_topic_format(topic_id: str, body: FormatIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.format = checked_format(body.format)
        return topic_json(t)

    class ClipSourceIn(BaseModel):
        clipSource: str | None = Field(default=None, max_length=8)

    @r.put("/topics/{topic_id}/clip-source")
    def set_topic_clip_source(topic_id: str, body: ClipSourceIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is already in production.")
        t.clip_source = checked_clip_source(s, ctx, body.clipSource)
        return topic_json(t)

    @r.get("/topics/{topic_id}/footage")
    def topic_footage(topic_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        t = get_owned(s, Topic, topic_id, ctx)
        return [FT.public_footage(f) for f in FT.footage_for_topic(s, ctx.workspace_id, t.id)]

    class FootageStartIn(BaseModel):
        topicId: str = Field(min_length=1, max_length=40)
        name: str = Field(default="footage.mp4", max_length=200)
        sizeBytes: int = Field(gt=0)
        consent: bool = False
        label: str | None = Field(default=None, max_length=200)

    class FootageDoneIn(BaseModel):
        seconds: float = Field(default=0.0, ge=0)
        width: int | None = Field(default=None, ge=0, le=10000)
        height: int | None = Field(default=None, ge=0, le=10000)

    @r.post("/uploads/footage", status_code=201)
    def footage_start(body: FootageStartIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("upload", ctx.workspace_id)
        f = FT.start_upload(s, platform, ctx, topic_id=body.topicId, name=body.name, size_bytes=body.sizeBytes, consent=body.consent,
                           label=body.label)
        return {**FT.public_footage(f), "partSize": FT.PART_SIZE, "parts": FT.part_count(f.size_bytes)}

    @r.put("/uploads/footage/{footage_id}/parts/{n}")
    async def footage_part(footage_id: str, n: int, request: Request, ctx: TenantContext = Depends(ctx_dep)) -> dict[str, Any]:
        chunks, total = [], 0
        async for chunk in request.stream():   # never more than one piece in memory
            total += len(chunk)
            if total > FT.PART_SIZE:
                raise HTTPException(status_code=413, detail="Upload piece too large.")
            chunks.append(chunk)
        with platform.db.session() as s:
            f = FT.put_part(s, platform, ctx, footage_id, n, b"".join(chunks))
            return {"id": f.id, "received": len(f.parts or []), "parts": FT.part_count(f.size_bytes)}

    @r.post("/uploads/footage/{footage_id}/complete")
    def footage_complete(footage_id: str, body: FootageDoneIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return FT.public_footage(FT.complete_upload(s, platform, ctx, footage_id, seconds=body.seconds, width=body.width, height=body.height))

    @r.delete("/footage/{footage_id}", status_code=204)
    def footage_delete(footage_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> None:
        FT.delete_footage(s, platform, ctx, footage_id)

    # ---------------------------------------------------------------- Cartoon Studio add-on (saas/cartoons.py)
    class CartoonShowIn(BaseModel):
        title: str = Field(default="", max_length=100)
        concept: str = Field(default="", max_length=2000)
        notes: str = Field(default="", max_length=1500)
        audience: str = Field(default="family", max_length=20)
        tone: list[str] = Field(default_factory=list, max_length=4)
        locations: list[str] = Field(default_factory=list, max_length=5)
        music: str = Field(default="", max_length=10)
        characters: list[dict[str, Any]] = Field(default_factory=list, max_length=4)

    class CartoonEpisodeIn(BaseModel):
        description: str = Field(min_length=4, max_length=2000)
        title: str = Field(default="", max_length=100)
        scenesText: str = Field(default="", max_length=4000)
        length: str = Field(default="standard", max_length=16)
        channelId: str | None = Field(default=None, max_length=36)
        requestId: str = Field(min_length=1, max_length=80)

    @r.get("/cartoons")
    def cartoons(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Cartoon Studio add-on: whether it can be used or bought, this period's episode allowance, and what a show may contain."""
        from scripts.cartoon_studio.facefree import options

        from . import cartoons as CT

        d = BL.can_use_cartoons(s, platform, ctx.workspace_id)
        return {"allowed": d.ok, "reason": d.reason, "code": d.code, "addon": BL.addon_state(s, platform, ctx.workspace_id, "cartoons"),
                "allowance": BL.cartoon_allowance(s, platform, ctx.workspace_id), "options": options(),
                "shows": [CT.public_show(x) for x in CT.list_shows(s, ctx)]}

    @r.post("/cartoons/shows", status_code=201)
    def cartoon_show_create(body: CartoonShowIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import cartoons as CT

        rate("cartoon_show", ctx.workspace_id)
        return CT.public_show(CT.create_show(s, platform, ctx, body.model_dump()), [])

    @r.get("/cartoons/shows/{show_id}")
    def cartoon_show(show_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import cartoons as CT

        show = CT.owned_show(s, ctx, show_id)
        return CT.public_show(show, CT.show_episodes(s, ctx, show.id))

    @r.put("/cartoons/shows/{show_id}")
    def cartoon_show_update(show_id: str, body: CartoonShowIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import cartoons as CT

        rate("cartoon_show", ctx.workspace_id)
        show = CT.update_show(s, platform, ctx, show_id, body.model_dump())
        return CT.public_show(show, CT.show_episodes(s, ctx, show.id))

    @r.delete("/cartoons/shows/{show_id}")
    def cartoon_show_delete(show_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import cartoons as CT

        CT.delete_show(s, platform, ctx, show_id)
        return {"ok": True}

    @r.post("/cartoons/shows/{show_id}/episodes", status_code=202)
    def cartoon_episode(show_id: str, body: CartoonEpisodeIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import cartoons as CT

        rate("generate", ctx.workspace_id)
        job = CT.enqueue_episode(s, platform, ctx, show_id=show_id, data={"description": body.description, "title": body.title,
                                 "scenesText": body.scenesText, "length": body.length}, idempotency_key=body.requestId, channel_id=body.channelId)
        return job_json(s, ctx, job)

    @r.get("/clips")
    def clips(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """AI video clips (Creator/Pro): the models a topic can choose and this billing period's allowance."""
        cfg, allowed = clip_models(), BL.can_use_ai_clips(s, platform, ctx.workspace_id)
        models = [{"key": k, "label": m.get("label", k), "unitsPerClip": int(m.get("units_per_clip", 1)), "seconds": m.get("duration")}
                  for k, m in (cfg.get("models") or {}).items()]
        return {"allowed": allowed.ok, "reason": allowed.reason, "defaultModel": cfg.get("default_model", "kling"), "models": models,
                "maxClipsPerVideo": 12, "allowance": BL.clip_allowance(s, platform, ctx.workspace_id)}

    # ---------------------------------------------------------------- characters (Pro)
    class CharacterIn(BaseModel):
        name: str = Field(min_length=2, max_length=60)
        description: str = Field(min_length=10, max_length=600)
        style: str = Field(default="illustrated", max_length=32)

    @r.get("/characters")
    def characters(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        allowed = BL.can_use_characters(s, platform, ctx.workspace_id)
        return {"allowed": allowed.ok, "reason": allowed.reason, "styles": list(CH.STYLES), "max": CH.MAX_CHARACTERS,
                "characters": CH.list_characters(s, platform, ctx)}

    @r.post("/characters", status_code=201)
    def create_character(body: CharacterIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("character", ctx.workspace_id)
        return CH.public_character(s, platform, CH.create_character(s, platform, ctx, name=body.name, description=body.description, style=body.style))

    @r.post("/characters/{character_id}/redraw")
    def redraw_character(character_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("character", ctx.workspace_id)
        return CH.public_character(s, platform, CH.redraw_character(s, platform, ctx, character_id))

    @r.delete("/characters/{character_id}")
    def delete_character(character_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        CH.delete_character(s, platform, ctx, character_id)
        return {"deleted": True}

    @r.delete("/topics/{topic_id}")
    def delete_topic(topic_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        t = get_owned(s, Topic, topic_id, ctx)
        if t.status != "ready":
            raise HTTPException(status_code=409, detail="This topic is in use.")
        s.delete(t)
        return {"deleted": True}

    # ---------------------------------------------------------------- generation jobs
    class GenerateIn(BaseModel):
        topicId: str = Field(max_length=40)
        channelId: str | None = Field(default=None, max_length=40)
        requestId: str = Field(min_length=8, max_length=80)

    @r.post("/generate", status_code=202)
    def generate(body: GenerateIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("generate", ctx.workspace_id)
        before = get_owned(s, Topic, body.topicId, ctx).domain
        job = JB.enqueue_generation(s, platform, ctx, topic_id=body.topicId, channel_id=body.channelId, idempotency_key=body.requestId)
        after = get_owned(s, Topic, body.topicId, ctx).domain
        return {**job_json(s, ctx, job), "topicType": after, "topicTypeChanged": before != after and before != "general_education"}

    def topic_titles(s: Session, ctx: TenantContext, jobs_: list[GenerationJob]) -> dict[str, str]:
        """Job id -> the title shown for it: its topic's title, or for a cartoon episode (no topic) its video's title."""
        out: dict[str, str] = {}
        ids = {j.topic_id for j in jobs_ if j.topic_id}
        if ids:
            topics = dict(s.execute(select(Topic.id, Topic.title).where(Topic.workspace_id == ctx.workspace_id, Topic.id.in_(ids))).all())
            out.update({j.id: topics[j.topic_id] for j in jobs_ if j.topic_id in topics})
        vids = {j.video_id for j in jobs_ if j.kind == "cartoon" and j.video_id}
        if vids:
            titles = dict(s.execute(select(Video.id, Video.title).where(Video.workspace_id == ctx.workspace_id, Video.id.in_(vids))).all())
            out.update({j.id: titles[j.video_id] for j in jobs_ if j.kind == "cartoon" and j.video_id in titles})
        return out

    def job_json(s: Session, ctx: TenantContext, j: GenerationJob) -> dict[str, Any]:
        return JB.public_job(j, topic_titles(s, ctx, [j]).get(j.id))

    @r.get("/jobs")
    def jobs(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        js = list(list_owned(s, GenerationJob, ctx, order_by=GenerationJob.queued_at.desc(), limit=100))
        titles = topic_titles(s, ctx, js)
        return [JB.public_job(j, titles.get(j.id)) for j in js]

    @r.get("/jobs/{job_id}")
    def job(job_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        j = get_owned(s, GenerationJob, job_id, ctx)
        ev = s.scalars(select(JobEvent).where(JobEvent.job_id == j.id, JobEvent.workspace_id == ctx.workspace_id).order_by(JobEvent.id)).all()
        return {**job_json(s, ctx, j), "events": [{"at": e.at, "state": e.state, "message": e.message} for e in ev]}

    @r.post("/jobs/{job_id}/cancel")
    def cancel(job_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return job_json(s, ctx, JB.cancel_job(s, platform, ctx, job_id))

    @r.post("/jobs/{job_id}/retry")
    def retry(job_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return job_json(s, ctx, JB.retry_job(s, platform, ctx, job_id))

    @r.post("/jobs/{job_id}/drop")
    def drop(job_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return job_json(s, ctx, JB.drop_job(s, platform, ctx, job_id))

    # ---------------------------------------------------------------- videos + files
    def video_json(s: Session, v: Video) -> dict[str, Any]:
        def url(asset_id: str | None) -> str | None:
            a = s.get(Asset, asset_id) if asset_id else None
            return signed_url(platform.settings, platform.storage, a, now=platform.now().timestamp()) if a is not None and a.workspace_id == v.workspace_id and a.deleted_at is None else None
        return {"id": v.id, "title": v.title, "status": v.status, "topicId": v.topic_id, "channelId": v.channel_id, "durationSeconds": v.duration_seconds,
                "videoUrl": url(v.video_asset_id), "thumbnailUrl": url(v.thumbnail_asset_id), "customThumbnail": TH.is_custom(s, v), "accepted": v.accepted_at is not None,
                "youtubeVideoId": v.youtube_video_id, "publishedAt": v.published_at, "createdAt": v.created_at,
                "archived": v.archived_at is not None, "archivedAt": v.archived_at, "folder": v.folder}

    @r.get("/videos")
    def videos(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        return [video_json(s, v) for v in list_owned(s, Video, ctx, order_by=Video.created_at.desc())]

    @r.get("/videos/{video_id}")
    def video(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return video_json(s, get_owned(s, Video, video_id, ctx))

    class VideoPatchIn(BaseModel):
        archived: bool | None = None
        folder: str | None = Field(default=None, max_length=200)

    @r.patch("/videos/{video_id}")
    def organize_video(video_id: str, body: VideoPatchIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Archive / unarchive and move to a folder (folder null or blank = no folder). Only the fields sent are changed."""
        sent = body.model_fields_set
        v = LIB.update_video(s, platform, ctx, video_id, archived=body.archived if "archived" in sent else None,
                             folder=body.folder, set_folder="folder" in sent)
        return video_json(s, v)

    @r.delete("/videos/{video_id}")
    def delete_video(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return LIB.delete_video(s, platform, ctx, video_id)

    class VideoBulkIn(BaseModel):
        ids: list[str] = Field(min_length=1, max_length=LIB.BULK_MAX)
        action: str = Field(max_length=16)

    @r.post("/videos/bulk")
    def bulk_videos(body: VideoBulkIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Archive, unarchive or delete several videos at once; videos that can't be changed are listed in `failed`."""
        return LIB.bulk(s, platform, ctx, body.ids, body.action)

    @r.get("/video-folders")
    def video_folders(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[str]:
        return LIB.folders(s, ctx)

    UPLOAD_STEPS = ["Open YouTube Studio (studio.youtube.com) on the channel you want and click Create, then Upload videos.",
                    "Choose the downloaded MP4. While it uploads, paste the title and the description below.",
                    "Under Thumbnail, click Upload file and choose the downloaded thumbnail.",
                    "Set the audience and, under Altered content, choose Yes: the narration and some visuals are AI-made.",
                    "Optional: after it uploads, open Subtitles, click Add language, then Upload file, choose With timing and pick the downloaded captions file.",
                    "Pick Private, Unlisted, Public or a scheduled time, then click Save or Publish.",
                    "Shorts: upload each vertical clip the same way. YouTube turns a vertical video under a minute into a Short by itself."]

    KIDS_STEP = ("Under Audience, choose Yes, it's made for kids: this cartoon is for young children, and YouTube requires that. Under Altered "
                 "content, choose Yes: the voices and pictures are AI-made.")

    def package_metadata(s: Session, v: Video) -> dict[str, Any]:
        from .autopost import video_metadata

        return video_metadata(platform, s, v)

    @r.get("/videos/{video_id}/package")
    def video_package(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Everything needed to upload the video by hand: no YouTube connection, quota or Google review involved."""
        v = get_owned(s, Video, video_id, ctx)
        if v.status not in ("ready", "published") or v.accepted_at is None:
            raise HTTPException(status_code=409, detail="Approve the video first: watch it, then click Approve video.")
        meta = package_metadata(s, v)
        titles = [str(t) for t in meta.get("titles") or [] if str(t).strip()]
        pick = (meta.get("selected") or {}).get("title", 0)
        title = (titles[pick] if isinstance(pick, int) and 0 <= pick < len(titles) else titles[0] if titles else v.title or "Untitled")[:100]
        description = str(meta.get("description_full") or meta.get("description") or "")[:5000]
        tags = [str(t)[:60] for t in meta.get("tags") or [] if str(t).strip()][:30]
        name = safe_download_name((v.title or title)[:80])
        thumb = s.get(Asset, v.thumbnail_asset_id) if v.thumbnail_asset_id else None
        thumb_ext = ".jpg" if thumb is not None and thumb.content_type == "image/jpeg" else ".png"
        kids = PB.kids_cartoon(s, v)
        captions = s.scalar(select(Asset).where(Asset.workspace_id == v.workspace_id, Asset.video_id == v.id, Asset.kind == "captions",
                                                Asset.deleted_at.is_(None)).order_by(Asset.created_at.desc()).limit(1))
        shorts = list(s.scalars(select(Asset).where(Asset.workspace_id == v.workspace_id, Asset.video_id == v.id, Asset.kind == "short",
                                                    Asset.deleted_at.is_(None)).order_by(Asset.created_at, Asset.storage_key)))

        def url(asset_id: str | None, ext: str) -> str | None:
            a = s.get(Asset, asset_id) if asset_id else None
            if a is None or a.workspace_id != v.workspace_id or a.deleted_at is not None:
                return None
            return signed_url(platform.settings, platform.storage, a, now=platform.now().timestamp(), download_name=f"{name}{ext}")
        return {"id": v.id, "title": title, "titleOptions": titles[:5], "description": description, "tags": tags,
                "videoDownloadUrl": url(v.video_asset_id, ".mp4"), "thumbnailDownloadUrl": url(v.thumbnail_asset_id, thumb_ext),
                "captionsDownloadUrl": url(captions.id if captions is not None else None, ".srt"),
                "shorts": [{"title": a.original_name or f"Short {n}", "downloadUrl": url(a.id, f"-short-{n}.mp4")} for n, a in enumerate(shorts, 1)],
                "durationSeconds": v.duration_seconds, "containsSyntheticMedia": True, "madeForKids": kids,
                "steps": [KIDS_STEP if kids and st.startswith("Set the audience") else st for st in UPLOAD_STEPS]}

    # ---------------------------------------------------------------- Edit Scene (saas/scene_edit.py)
    class SceneChangeIn(BaseModel):
        id: str = Field(min_length=1, max_length=20, pattern=r"^scene_\d{1,4}$")
        narration: str | None = Field(default=None, max_length=700)
        headline: str | None = Field(default=None, max_length=32)
        card: str | None = Field(default=None, max_length=72)
        picture: str | None = Field(default=None, pattern=r"^(auto|none|mine)$")
        imageUploadId: str | None = Field(default=None, max_length=40)
        removed: bool | None = None
        reset: bool | None = None

    class SceneEditIn(BaseModel):
        changes: list[SceneChangeIn] = Field(min_length=1, max_length=80)
        requestId: str = Field(min_length=8, max_length=80)

    class SceneLoadIn(BaseModel):
        requestId: str = Field(min_length=8, max_length=80)

    @r.get("/videos/{video_id}/scenes")
    def video_scenes(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """The scenes of a finished video for the editor, how many edits are left, and the latest edit job."""
        from . import scene_edit as SED

        return SED.scenes_view(s, platform, ctx, video_id)

    @r.post("/videos/{video_id}/scenes/load", status_code=202)
    def video_scenes_load(video_id: str, body: SceneLoadIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """A video made before Edit Scene: read its scene list from the work files (no render, nothing charged)."""
        from . import scene_edit as SED

        rate("generate", ctx.workspace_id)
        return SED.job_view(SED.request_scenes(s, platform, ctx, video_id, idempotency_key=body.requestId))

    @r.post("/videos/{video_id}/scenes", status_code=202)
    def video_scenes_edit(video_id: str, body: SceneEditIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Save scene changes and render the video again (no video credit used)."""
        from . import scene_edit as SED

        rate("generate", ctx.workspace_id)
        changes = [c.model_dump(exclude_none=True) for c in body.changes]
        return SED.job_view(SED.request_edit(s, platform, ctx, video_id, changes, idempotency_key=body.requestId))

    class ThumbnailIn(BaseModel):
        uploadId: str = Field(min_length=1, max_length=40)

    @r.post("/videos/{video_id}/thumbnail")
    def set_thumbnail(video_id: str, body: ThumbnailIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Use an uploaded image (or a frame grabbed in the player) as the thumbnail: cropped to 1280x720, under YouTube's 2 MB."""
        return video_json(s, TH.set_custom(s, platform, ctx, video_id, body.uploadId))

    @r.delete("/videos/{video_id}/thumbnail")
    def reset_thumbnail(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return video_json(s, TH.reset(s, platform, ctx, video_id))

    @r.post("/videos/{video_id}/approve")
    def approve(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        v = get_owned(s, Video, video_id, ctx)
        if v.status != "ready":
            raise HTTPException(status_code=409, detail="Only a finished video can be approved.")
        from .autopost import after_approval

        first = v.accepted_at is None
        v.accepted_by, v.accepted_at = ctx.user_id, platform.now()
        audit(s, "video.accepted", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id)
        msg = after_approval(s, platform, v) if first and v.channel_id else None
        return {**video_json(s, v), "autopostMessage": msg}

    class PublishIn(BaseModel):
        visibility: str = Field(default="private", max_length=10)
        title: str = Field(min_length=1, max_length=100)
        description: str = Field(default="", max_length=5000)
        tags: list[str] = Field(default_factory=list, max_length=60)
        categoryId: str | None = Field(default=None, max_length=4)
        publishAt: str | None = Field(default=None, max_length=40)      # local date-time ("2026-11-03T09:00") or ISO with offset
        timezone: str | None = Field(default=None, max_length=60)
        containsSyntheticMedia: bool = True
        notifySubscribers: bool = True
        requestId: str = Field(min_length=8, max_length=80)

    def _publish_kwargs(body: PublishIn) -> dict[str, Any]:
        return {"visibility": body.visibility, "title": body.title, "description": body.description, "tags": body.tags, "category_id": body.categoryId,
                "publish_at": PB.parse_schedule(body.publishAt, body.timezone), "timezone_name": body.timezone,
                "contains_synthetic_media": body.containsSyntheticMedia, "notify_subscribers": body.notifySubscribers}

    @r.post("/videos/{video_id}/publish", status_code=202)
    def publish(video_id: str, body: PublishIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("publish", ctx.workspace_id)
        job = PB.enqueue_publish(s, platform, ctx, video_id, idempotency_key=body.requestId, **_publish_kwargs(body))
        att = PB.attempt_for_job(s, job)
        return {**JB.public_job(job), "publishAttempt": PB.attempt_json(att) if att else None,
                "privateLock": platform.settings.youtube_private_lock, "privateLockNote": PB.PRIVATE_LOCK_NOTE if platform.settings.youtube_private_lock else None}

    class VideoChannelIn(BaseModel):
        channelId: str = Field(min_length=1, max_length=40)

    @r.post("/videos/{video_id}/channel")
    def set_video_channel(video_id: str, body: VideoChannelIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Videos made before a channel was connected (download-only) have none; the customer picks one before posting."""
        v = get_owned(s, Video, video_id, ctx)
        if v.status in ("published", "publishing", "publish_unknown") or v.youtube_video_id:
            raise HTTPException(status_code=409, detail="This video has already been sent to YouTube. Its channel can't be changed.")
        ch = get_owned(s, Channel, body.channelId, ctx)
        if ch.status != "connected":
            raise HTTPException(status_code=409, detail="That channel needs to be reconnected first.")
        if v.channel_id != ch.id:
            v.channel_id = ch.id
            audit(s, "video.channel_set", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id, details={"channel": ch.id})
        return video_json(s, v)

    @r.post("/videos/{video_id}/publish/check")
    def publish_check(video_id: str, body: PublishIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        v = get_owned(s, Video, video_id, ctx)
        ch = get_owned(s, Channel, v.channel_id, ctx) if v.channel_id else None
        k = _publish_kwargs(body)
        req = PB.PublishRequest(visibility=k["visibility"], title=k["title"], description=k["description"], tags=k["tags"], category_id=k["category_id"],
                                publish_at=k["publish_at"], timezone=k["timezone_name"], contains_synthetic_media=k["contains_synthetic_media"])
        items = PB.checklist(s, platform, s.get(Workspace, ctx.workspace_id), v, ch, req)
        return {"ready": all(i["ok"] for i in items), "items": items, "youtube": platform.settings.youtube_label, "privateLock": platform.settings.youtube_private_lock,
                "scheduledVisibilityNote": "Scheduled videos are uploaded as Private and go live at the scheduled time."}

    @r.get("/videos/{video_id}/publish-attempts")
    def publish_attempts(video_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        v = get_owned(s, Video, video_id, ctx)
        rows = s.scalars(select(PublishAttempt).where(PublishAttempt.workspace_id == ctx.workspace_id, PublishAttempt.video_id == v.id)
                         .order_by(PublishAttempt.created_at.desc())).all()
        return [PB.attempt_json(a) for a in rows]

    class ReconcileIn(BaseModel):
        action: str = Field(max_length=20)                  # check | link | not_uploaded | refresh
        youtubeVideoId: str | None = Field(default=None, max_length=32)

    @r.post("/publish-attempts/{attempt_id}/reconcile")
    def reconcile(attempt_id: str, body: ReconcileIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("reconcile", ctx.workspace_id)
        return PB.reconcile(s, platform, ctx, attempt_id, action=body.action, youtube_video_id=body.youtubeVideoId)

    @r.post("/publish-attempts/{attempt_id}/cancel")
    def cancel_publish(attempt_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return PB.attempt_json(PB.cancel_attempt(s, platform, ctx, attempt_id))

    @r.get("/files/{asset_id}")
    def file(asset_id: str, ws: str = Query(max_length=40), exp: int = Query(), sig: str = Query(max_length=128), dl: str | None = Query(default=None, max_length=120),
             s: Session = Depends(db, scope="function")):
        if not verify_url_params(platform.settings.signing_secret, asset_id=asset_id, workspace_id=ws, expires=exp, sig=sig, now=platform.now().timestamp()):
            raise HTTPException(status_code=403, detail="This link expired.")
        a = s.get(Asset, asset_id)
        if a is None or a.workspace_id != ws or a.deleted_at is not None:
            raise HTTPException(status_code=404, detail="Not found.")
        fh = platform.storage.open(a.storage_key)

        def chunks():
            try:
                yield from iter(lambda: fh.read(1 << 16), b"")
            finally:
                fh.close()

        return StreamingResponse(chunks(), media_type=a.content_type,
                                 headers={"Cache-Control": "private, max-age=60", "Content-Disposition": attachment_header(dl) if dl else "inline"})

    @r.post("/uploads", status_code=201)
    async def upload(request: Request, kind: str = Query(default="image", max_length=16), ctx: TenantContext = Depends(ctx_dep)) -> dict[str, Any]:
        with platform.db.session() as rs:
            AC.check_rate(rs, platform, "upload", ctx.workspace_id)
        if kind != "image":
            raise HTTPException(status_code=422, detail="Only images can be uploaded.")
        chunks, total = [], 0
        async for chunk in request.stream():   # hard cap even without a Content-Length header (chunked uploads)
            total += len(chunk)
            if total > platform.settings.max_upload_bytes:
                raise HTTPException(status_code=413, detail="Upload too large.")
            chunks.append(chunk)
        data = b"".join(chunks)
        try:
            chk = sniff_upload(data, allowed=("image/png", "image/jpeg", "image/webp"), max_bytes=platform.settings.max_upload_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        with platform.db.session() as s:
            a = store_bytes(s, platform.storage, workspace_id=ctx.workspace_id, kind="upload", data=data, content_type=chk.content_type, ext=chk.extension,
                            original_name=safe_display_name(request.headers.get("x-file-name", "")))
            return {"id": a.id, "contentType": a.content_type, "size": a.size_bytes}

    # ---------------------------------------------------------------- channels + OAuth
    def channel_json(c: Channel) -> dict[str, Any]:
        return {"id": c.id, "youtubeChannelId": c.youtube_channel_id, "title": c.title, "handle": c.handle, "thumbnail": c.thumbnail_url,
                "domainProfile": c.domain_profile, "status": c.status, "defaultVisibility": c.default_visibility, "madeForKids": c.made_for_kids}

    @r.get("/channels")
    def channels(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        return [channel_json(c) for c in list_owned(s, Channel, ctx, order_by=Channel.created_at)]

    def require_youtube_connect(s: Session) -> None:
        if not platform.flag(s, "youtube_connect") or (platform.settings.is_production and YT.is_mock(platform)):
            raise HTTPException(status_code=403, detail="Connecting YouTube is not available yet. Download your videos and upload them in YouTube Studio.")

    @r.post("/channels/connect")
    def connect(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        require_youtube_connect(s)
        rate("oauth_start", ctx.user_id)
        return {"authUrl": YT.start_connect(s, platform, ctx)}

    @r.post("/channels/{channel_id}/reconnect")
    def reconnect(channel_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        require_youtube_connect(s)
        rate("oauth_start", ctx.user_id)
        return {"authUrl": YT.start_connect(s, platform, ctx, reconnect_channel_id=channel_id)}

    @r.get("/oauth/youtube/callback")
    def oauth_callback(request: Request, state: str = Query(default="", max_length=200), code: str = Query(default="", max_length=2000),
                       error: str = Query(default="", max_length=100), s: Session = Depends(db, scope="function")):
        resolved = AU.resolve_session(s, platform, request.cookies.get(SESSION_COOKIE))
        if resolved is None:
            return RedirectResponse("/login?next=/app/channels", status_code=303)
        if error:
            return RedirectResponse("/app/channels?connect=denied", status_code=303)
        ctx = AU.context_for(*resolved)
        try:
            res = YT.handle_callback(s, platform, ctx, state=state, code=code)
        except HTTPException as exc:
            s.commit()  # keep the state marked used / audit
            return RedirectResponse(f"/app/channels?connect=error&reason={exc.status_code}", status_code=303)
        from urllib.parse import urlencode

        q = {"connect": "ok", "added": len(res.channels), "skipped": len(res.skipped)}
        if res.skipped:     # channel titles and plain reasons, so the customer can see which channel was refused and why
            q["why"] = "\n".join(res.skipped)[:600]
        return RedirectResponse(f"/app/channels?{urlencode(q)}", status_code=303)

    @r.get("/oauth/youtube/mock-consent", response_class=HTMLResponse)
    def mock_consent(request: Request, state: str = Query(default="", max_length=200), s: Session = Depends(db, scope="function")):
        if not YT.is_mock(platform) or platform.settings.is_production:
            raise HTTPException(status_code=404, detail="Not found.")
        if AU.resolve_session(s, platform, request.cookies.get(SESSION_COOKIE)) is None:
            return RedirectResponse("/login?next=/app/channels", status_code=303)
        import html as _html

        st = _html.escape(state, quote=True)
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>MOCK YouTube consent</title><body style='font-family:sans-serif;max-width:520px;margin:40px auto'>"
            "<h1>MOCK YOUTUBE (staging)</h1><p>This is <b>not</b> Google. It connects a pretend channel so the product can be tested without "
            "touching YouTube. Nothing is uploaded anywhere.</p><form method=get action='/api/oauth/youtube/mock-approve'>"
            f"<input type=hidden name=state value='{st}'><label>Mock channel name <input name=title value='Mock Channel' maxlength=60></label> "
            "<button type=submit>Allow (mock)</button></form><p><a href='/api/oauth/youtube/callback?error=access_denied'>Cancel</a></p></body>")

    @r.get("/oauth/youtube/mock-approve")
    def mock_approve(request: Request, state: str = Query(default="", max_length=200), title: str = Query(default="Mock Channel", max_length=60),
                     s: Session = Depends(db, scope="function")):
        if not YT.is_mock(platform) or platform.settings.is_production:
            raise HTTPException(status_code=404, detail="Not found.")
        resolved = AU.resolve_session(s, platform, request.cookies.get(SESSION_COOKIE))
        if resolved is None:
            return RedirectResponse("/login?next=/app/channels", status_code=303)
        import hashlib
        import urllib.parse as _up

        from .fakes import MockYouTube

        name = " ".join(title.split())[:60] or "Mock Channel"
        channel_id = "UCmock" + hashlib.sha256(f"{resolved[0].workspace_id}:{name}".encode()).hexdigest()[:18]
        code = MockYouTube.make_code(channel_id, name)
        return RedirectResponse("/api/oauth/youtube/callback?" + _up.urlencode({"state": state, "code": code}), status_code=303)

    class ChannelPatch(BaseModel):
        domainProfile: str | None = Field(default=None, max_length=40)
        defaultVisibility: str | None = Field(default=None, max_length=10)
        madeForKids: bool | None = None

    @r.patch("/channels/{channel_id}")
    def patch_channel(channel_id: str, body: ChannelPatch, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ctx.require_role("admin")
        c = get_owned(s, Channel, channel_id, ctx)
        if body.domainProfile is not None:
            if body.domainProfile not in {p.stem for p in (Path(__file__).resolve().parents[1] / "profiles").glob("*.json")}:
                raise HTTPException(status_code=422, detail="Unknown profile.")
            c.domain_profile = body.domainProfile
        if body.defaultVisibility is not None:
            if body.defaultVisibility not in ("private", "unlisted", "public"):
                raise HTTPException(status_code=422, detail="Choose Private, Unlisted or Public.")
            c.default_visibility = body.defaultVisibility
        if body.madeForKids is not None:
            c.made_for_kids = body.madeForKids
        return channel_json(c)

    @r.post("/channels/{channel_id}/disconnect")
    def disconnect(channel_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return channel_json(YT.disconnect(s, platform, ctx, channel_id))

    # ---------------------------------------------------------------- automation
    class AutomationIn(BaseModel):
        channelId: str = Field(max_length=40)
        name: str = Field(min_length=2, max_length=120)
        weekdays: list[str] = Field(default_factory=lambda: ["MON", "WED", "FRI"])
        publishTime: str = Field(default="09:00", max_length=5)
        timezone: str = Field(default="UTC", max_length=60)
        productionLeadHours: int = Field(default=24, ge=1, le=168)
        topicStrategy: str = Field(default="MANUAL_QUEUE", max_length=20)
        visibility: str = Field(default="private", max_length=10)
        readyBuffer: int = Field(default=0, ge=0, le=3)
        autoPublish: bool = False
        acknowledgeAutoPublish: bool = False

    AUTO_PUBLISH_WARNING = ("Post automatically: each finished video is approved for you and uploaded to YouTube without anyone watching it first. "
                            "Videos only post if they passed FaceFree's quality checks, but you are responsible for what goes on your channel.")

    def automation_json(p: AutomationProfile, s: Session | None = None) -> dict[str, Any]:
        from .autopost import auto_publish_on
        from .scheduler import buffer_warning, upcoming

        out = {"id": p.id, "channelId": p.channel_id, "name": p.name, "enabled": p.enabled, "schedule": p.schedule, "topicStrategy": p.topic_strategy,
               "readyBuffer": p.ready_buffer, "bufferWarning": buffer_warning(p.ready_buffer), "publishing": p.publishing, "statusReason": p.status_reason,
               "autoPublish": auto_publish_on(p), "upcoming": upcoming(p, platform.now()) if p.enabled else []}
        if s is not None:
            slots = s.execute(select(AutomationSlot, Video).outerjoin(GenerationJob, GenerationJob.id == AutomationSlot.job_id)
                              .outerjoin(Video, Video.id == GenerationJob.video_id).where(AutomationSlot.profile_id == p.id)
                              .order_by(AutomationSlot.publish_at.desc()).limit(6)).all()
            out["recent"] = [{"publishAt": PB._aware(sl.publish_at).isoformat(), "status": sl.status, "reason": sl.reason, "videoId": v.id if v else None,
                              "videoTitle": v.title if v else None, "videoStatus": v.status if v else None} for sl, v in slots]
        return out

    @r.get("/automation")
    def automation(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return {"profiles": [automation_json(p, s) for p in list_owned(s, AutomationProfile, ctx) if not p.series], "allowed": BL.can_create_automation(s, platform, ctx.workspace_id).__dict__,
                "autoPublishWarning": AUTO_PUBLISH_WARNING}

    @r.post("/automation", status_code=201)
    def create_automation(body: AutomationIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from ui.backend.automation import validate_timezone

        ctx.require_role("admin")
        BL.can_create_automation(s, platform, ctx.workspace_id).raise_if_denied()
        ch = get_owned(s, Channel, body.channelId, ctx)
        try:
            validate_timezone(body.timezone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unknown timezone.") from exc
        days = [d for d in ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN") if d in [x.upper()[:3] for x in body.weekdays]]
        if not days or not __import__("re").fullmatch(r"([01]\d|2[0-3]):[0-5]\d", body.publishTime):
            raise HTTPException(status_code=422, detail="Choose at least one day and a valid time.")
        if body.topicStrategy not in ("MANUAL_QUEUE", "MIXED", "AUTO_DISCOVERY"):
            raise HTTPException(status_code=422, detail="Choose Manual queue, Mixed or Auto discovery.")
        if body.autoPublish and not body.acknowledgeAutoPublish:
            raise HTTPException(status_code=409, detail={"code": "AUTO_PUBLISH_WARNING", "message": AUTO_PUBLISH_WARNING})
        p = AutomationProfile(workspace_id=ctx.workspace_id, channel_id=ch.id, name=body.name, enabled=False, ready_buffer=body.readyBuffer,
                              schedule={"frequency_type": "weekdays", "weekdays": days, "publish_time": body.publishTime, "timezone": body.timezone,
                                        "production_lead_hours": body.productionLeadHours},
                              topic_strategy=body.topicStrategy, publishing={"visibility": "public", "auto_publish": bool(body.autoPublish)})
        s.add(p)
        s.flush()
        audit(s, "automation.created", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id,
              details={"auto_publish": bool(body.autoPublish)})
        return automation_json(p, s)

    class AutomationPatch(BaseModel):
        readyBuffer: int | None = Field(default=None, ge=0, le=3)
        topicStrategy: str | None = Field(default=None, max_length=20)
        autoPublish: bool | None = None
        acknowledgeAutoPublish: bool = False

    @r.patch("/automation/{profile_id}")
    def patch_automation(profile_id: str, body: AutomationPatch, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ctx.require_role("admin")
        p = get_owned(s, AutomationProfile, profile_id, ctx)
        if body.topicStrategy is not None:
            if body.topicStrategy not in ("MANUAL_QUEUE", "MIXED", "AUTO_DISCOVERY"):
                raise HTTPException(status_code=422, detail="Choose Manual queue, Mixed or Auto discovery.")
            p.topic_strategy = body.topicStrategy
        if body.readyBuffer is not None:
            if p.enabled and body.readyBuffer > p.ready_buffer:
                raise HTTPException(status_code=409, detail="Pause the automation before increasing its ready buffer.")
            p.ready_buffer = body.readyBuffer
        if body.autoPublish is not None:
            if body.autoPublish and not body.acknowledgeAutoPublish:
                raise HTTPException(status_code=409, detail={"code": "AUTO_PUBLISH_WARNING", "message": AUTO_PUBLISH_WARNING})
            p.publishing = {**(p.publishing or {}), "visibility": "public", "auto_publish": bool(body.autoPublish)}
        audit(s, "automation.updated", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id,
              details={"ready_buffer": p.ready_buffer, "strategy": p.topic_strategy, "auto_publish": bool((p.publishing or {}).get("auto_publish"))})
        return automation_json(p, s)

    @r.delete("/automation/{profile_id}")
    def delete_automation(profile_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ctx.require_role("admin")
        p = get_owned(s, AutomationProfile, profile_id, ctx)
        audit(s, "automation.deleted", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id)
        if p.series:   # episodes not made yet go with the series; made ones stay with their videos
            for t in s.scalars(select(Topic).where(Topic.workspace_id == p.workspace_id, Topic.series_id == p.id, Topic.status == "ready")):
                s.delete(t)
        s.delete(p)
        return {"deleted": True}

    class EnableIn(BaseModel):
        enabled: bool
        acknowledgeBufferWarning: bool = False

    @r.post("/automation/{profile_id}/enabled")
    def set_enabled(profile_id: str, body: EnableIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from .scheduler import buffer_warning

        ctx.require_role("admin")
        p = get_owned(s, AutomationProfile, profile_id, ctx)
        if body.enabled:
            BL.can_run_automation(s, platform, ctx.workspace_id).raise_if_denied()
            ch = get_owned(s, Channel, p.channel_id, ctx)
            if ch.status != "connected":
                raise HTTPException(status_code=409, detail="Reconnect the channel before enabling automation.")
            warning = buffer_warning(p.ready_buffer)
            if warning and not body.acknowledgeBufferWarning:
                raise HTTPException(status_code=409, detail={"code": "BUFFER_WARNING", "message": warning})
            if p.series:
                from . import series as SR

                if SR.remaining(s, p) == 0:
                    raise HTTPException(status_code=409, detail="This series already has all its videos. Raise the number of videos, or choose "
                                                                "Keep going, to add more.")
                if not p.enabled:
                    p.series = {**p.series, "startedAt": platform.now().isoformat()}
                    p.status_reason = None
        p.enabled = body.enabled
        audit(s, "automation.enabled" if body.enabled else "automation.disabled", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id)
        return automation_json(p, s)

    # ---------------------------------------------------------------- series (saas/series.py): a run of videos on one theme
    class SeriesSchedule(BaseModel):
        frequency: str = Field(default="daily", max_length=16)
        weekdays: list[str] = Field(default_factory=list, max_length=7)
        everyNDays: int = Field(default=2, ge=1, le=30)
        publishTimes: list[str] = Field(default_factory=lambda: ["09:00"], max_length=4)
        timezone: str = Field(default="UTC", max_length=60)
        productionLeadHours: int | None = Field(default=None, ge=1, le=168)

    class SeriesIn(BaseModel):
        channelId: str = Field(max_length=40)
        name: str = Field(min_length=2, max_length=120)
        theme: str = Field(min_length=3, max_length=500)
        count: int | None = Field(default=10, ge=1, le=1000)      # None: keep going until the customer stops it
        schedule: SeriesSchedule = Field(default_factory=SeriesSchedule)
        autoTitle: bool = True
        titleTemplate: str | None = Field(default=None, max_length=100)
        autoDescription: bool = True
        description: str | None = Field(default=None, max_length=4500)
        autoThumbnail: bool = True
        style: str | None = Field(default=None, max_length=40)
        design: dict[str, Any] | None = None
        coverUploadId: str | None = Field(default=None, max_length=40)
        autoPublish: bool = False
        acknowledgeAutoPublish: bool = False
        start: bool = False

    class SeriesPatch(BaseModel):
        name: str | None = Field(default=None, min_length=2, max_length=120)
        theme: str | None = Field(default=None, min_length=3, max_length=500)
        count: int | None = Field(default=None, ge=1, le=1000)
        keepGoing: bool | None = None
        schedule: SeriesSchedule | None = None
        autoTitle: bool | None = None
        titleTemplate: str | None = Field(default=None, max_length=100)
        autoDescription: bool | None = None
        description: str | None = Field(default=None, max_length=4500)
        autoThumbnail: bool | None = None
        style: str | None = Field(default=None, max_length=40)
        design: dict[str, Any] | None = None
        coverUploadId: str | None = Field(default=None, max_length=40)
        autoPublish: bool | None = None
        acknowledgeAutoPublish: bool = False

    def series_json(p: AutomationProfile, s: Session) -> dict[str, Any]:
        from . import series as SR

        cfg = dict(p.series or {})
        cover = s.get(Asset, cfg.get("coverAssetId")) if cfg.get("coverAssetId") else None
        out = automation_json(p, s)
        rows = s.execute(select(Topic, GenerationJob, Video).outerjoin(GenerationJob, (GenerationJob.topic_id == Topic.id) & (GenerationJob.kind == "generate"))
                         .outerjoin(Video, Video.id == GenerationJob.video_id)
                         .where(Topic.workspace_id == p.workspace_id, Topic.series_id == p.id)
                         .order_by(Topic.episode.desc(), GenerationJob.queued_at.desc()).limit(60)).all()
        seen: set[str] = set()
        episodes = []
        for t, job, v in rows:
            if t.id in seen:
                continue   # a dropped episode made again: show its newest video
            seen.add(t.id)
            episodes.append({"episode": t.episode, "topic": t.title if t.source != SR.PENDING else None, "planned": t.source != SR.PENDING,
                             "videoId": v.id if v else None, "videoTitle": v.title if v else None, "videoStatus": v.status if v else None,
                             "accepted": bool(v and v.accepted_at), "jobState": job.state if job else None})
        out.update({"theme": cfg.get("theme"), "count": cfg.get("targetCount"), "made": SR.episodes_made(s, p), "remaining": SR.remaining(s, p),
                    "autoTitle": cfg.get("autoTitle", True), "titleTemplate": cfg.get("titleTemplate") or SR.DEFAULT_TITLE,
                    "autoDescription": cfg.get("autoDescription", True), "description": cfg.get("description") or "",
                    "autoThumbnail": cfg.get("autoThumbnail", True), "style": cfg.get("style"), "design": cfg.get("design"), "episodes": episodes,
                    "coverUrl": signed_url(platform.settings, platform.storage, cover, now=platform.now().timestamp())
                    if cover is not None and cover.workspace_id == p.workspace_id and cover.deleted_at is None else None})
        return out

    def _series_cover(s: Session, ctx: TenantContext, upload_id: str) -> str:
        from . import series as SR

        try:
            return SR.store_cover(s, platform, ctx.workspace_id, upload_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @r.get("/series")
    def series_list(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import series as SR

        return {"series": [series_json(p, s) for p in list_owned(s, AutomationProfile, ctx) if p.series],
                "allowed": BL.can_create_automation(s, platform, ctx.workspace_id).__dict__, "autoPublishWarning": AUTO_PUBLISH_WARNING,
                "defaultTitleTemplate": SR.DEFAULT_TITLE, "maxTimesPerDay": SR.MAX_TIMES_PER_DAY}

    @r.post("/series", status_code=201)
    def create_series(body: SeriesIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import series as SR

        ctx.require_role("admin")
        BL.can_create_automation(s, platform, ctx.workspace_id).raise_if_denied()
        ch = get_owned(s, Channel, body.channelId, ctx)
        if body.autoPublish and not body.acknowledgeAutoPublish:
            raise HTTPException(status_code=409, detail={"code": "AUTO_PUBLISH_WARNING", "message": AUTO_PUBLISH_WARNING})
        try:
            schedule = SR.normalize_schedule(body.schedule.model_dump(), today=platform.now().date().isoformat())
            cfg = SR.normalize_settings({"theme": body.theme, "count": body.count, "autoTitle": body.autoTitle, "titleTemplate": body.titleTemplate,
                                         "autoDescription": body.autoDescription, "description": body.description, "autoThumbnail": body.autoThumbnail,
                                         "style": checked_style(body.style), "design": body.design})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not cfg["autoThumbnail"]:
            if not body.coverUploadId:
                raise HTTPException(status_code=422, detail="Upload the cover image to use, or let FaceFree make one for each video.")
            cfg["coverAssetId"] = _series_cover(s, ctx, body.coverUploadId)
        p = AutomationProfile(workspace_id=ctx.workspace_id, channel_id=ch.id, name=" ".join(body.name.split()), enabled=False, ready_buffer=0,
                              schedule=schedule, topic_strategy="SERIES", series=cfg,
                              publishing={"visibility": "public", "auto_publish": bool(body.autoPublish)})
        s.add(p)
        s.flush()
        audit(s, "series.created", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id,
              details={"count": cfg.get("targetCount"), "auto_publish": bool(body.autoPublish), "times": schedule["publish_times"]})
        if body.start:
            set_enabled(p.id, EnableIn(enabled=True), ctx, s)
        return series_json(p, s)

    @r.patch("/series/{series_id}")
    def patch_series(series_id: str, body: SeriesPatch, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        from . import series as SR

        ctx.require_role("admin")
        p = get_owned(s, AutomationProfile, series_id, ctx)
        if not p.series:
            raise HTTPException(status_code=404, detail="Not found.")
        changes = body.model_dump(exclude_unset=True)
        upd: dict[str, Any] = {k: changes[k] for k in ("theme", "autoTitle", "titleTemplate", "autoDescription", "description", "autoThumbnail", "design") if k in changes}
        if "style" in changes:
            upd["style"] = checked_style(changes["style"])
        if changes.get("keepGoing"):
            upd["count"] = None
        elif changes.get("count") is not None:
            upd["count"] = changes["count"]
        try:
            cfg = SR.normalize_settings(upd, p.series)
            if body.schedule is not None:
                p.schedule = SR.normalize_schedule(body.schedule.model_dump(), today=platform.now().date().isoformat())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if body.coverUploadId:
            cfg["coverAssetId"] = _series_cover(s, ctx, body.coverUploadId)
        if not cfg.get("autoThumbnail", True) and not cfg.get("coverAssetId"):
            raise HTTPException(status_code=422, detail="Upload the cover image to use, or let FaceFree make one for each video.")
        if body.name:
            p.name = " ".join(body.name.split())
        if body.autoPublish is not None:
            if body.autoPublish and not body.acknowledgeAutoPublish:
                raise HTTPException(status_code=409, detail={"code": "AUTO_PUBLISH_WARNING", "message": AUTO_PUBLISH_WARNING})
            p.publishing = {**(p.publishing or {}), "visibility": "public", "auto_publish": bool(body.autoPublish)}
        p.series = cfg
        if p.status_reason and p.status_reason.startswith("Series finished") and SR.remaining(s, p) != 0:
            p.status_reason = None
        audit(s, "series.updated", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="automation", target_id=p.id,
              details={"fields": sorted(changes)})
        return series_json(p, s)

    # ---------------------------------------------------------------- analytics (workspace + channel scoped)
    @r.get("/analytics")
    def analytics(channelId: str = Query(max_length=40), ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        if not platform.flag(s, "analytics"):
            raise HTTPException(status_code=503, detail="Analytics is temporarily unavailable.")
        ch = get_owned(s, Channel, channelId, ctx)
        rows = s.scalars(select(AnalyticsDaily).where(AnalyticsDaily.workspace_id == ctx.workspace_id, AnalyticsDaily.channel_id == ch.id,
                                                      AnalyticsDaily.video_key == "").order_by(AnalyticsDaily.day)).all()
        conn = s.scalar(select(AnalyticsConnection).where(AnalyticsConnection.channel_id == ch.id, AnalyticsConnection.workspace_id == ctx.workspace_id))
        report = AS.channel_report(s, ctx.workspace_id, ch, today=platform.now().date())
        return {"channelId": ch.id, **report, "connection": {"status": conn.status if conn else "not_connected", "lastSyncAt": conn.last_sync_at if conn else None},
                "derivedInsightsAvailable": platform.settings.youtube_derived_analytics_enabled}

    @r.get("/analytics/insights")
    def analytics_insights(channelId: str = Query(max_length=40), ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        if not platform.settings.youtube_derived_analytics_enabled:
            raise HTTPException(status_code=404, detail="Not available.")
        ch = get_owned(s, Channel, channelId, ctx)
        return AS.derived_insights(s, ctx.workspace_id, ch, AS.channel_report(s, ctx.workspace_id, ch, today=platform.now().date()))

    @r.post("/analytics/{channel_id}/sync")
    def analytics_sync(channel_id: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        rate("analytics_sync", ctx.workspace_id)
        ch = get_owned(s, Channel, channel_id, ctx)
        end = (platform.now().date() - __import__("datetime").timedelta(days=1)).isoformat()
        start = (platform.now().date() - __import__("datetime").timedelta(days=28)).isoformat()
        return {"rows": YT.sync_channel_analytics(s, platform, ch, start=start, end=end), "videos": YT.sync_video_analytics(s, platform, ch, start=start, end=end)}

    # ---------------------------------------------------------------- notifications
    @r.get("/notifications")
    def notifications(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        return [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link, "createdAt": n.created_at, "read": n.read_at is not None}
                for n in list_owned(s, Notification, ctx, Notification.cleared_at.is_(None), order_by=Notification.created_at.desc(), limit=50)]

    @r.post("/notifications/clear")
    def notifications_clear(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Clear the Updates box. The rows stay (hidden) so the same alert is never sent again."""
        now = platform.now()
        rows = list(s.scalars(select(Notification).where(Notification.workspace_id == ctx.workspace_id, Notification.cleared_at.is_(None))))
        for n in rows:
            n.cleared_at = now
            n.read_at = n.read_at or now
        return {"cleared": len(rows)}

    @r.post("/notifications/{nid}/read")
    def notification_read(nid: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        n = get_owned(s, Notification, nid, ctx)
        n.read_at = platform.now()
        return {"ok": True}

    # ---------------------------------------------------------------- billing
    @r.get("/billing")
    def billing(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return BL.usage_summary(s, platform, ctx.workspace_id)

    class CheckoutIn(BaseModel):
        plan: str = Field(max_length=32)
        interval: str = Field(default="month", max_length=8)

    @r.post("/billing/checkout")
    def checkout(body: CheckoutIn, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ctx.require_role("owner")
        return {"url": BL.start_checkout(s, platform, workspace_id=ctx.workspace_id, email=ctx.email, plan_key=body.plan, interval=body.interval), "mode": platform.settings.stripe_mode}

    @r.post("/billing/addons/{addon_key}/checkout")
    def addon_checkout(addon_key: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Buy an add-on (Cartoon Studio) on its own Stripe subscription. Cancel or change it in Manage billing (Stripe portal)."""
        ctx.require_role("owner")
        return {"url": BL.start_addon_checkout(s, platform, workspace_id=ctx.workspace_id, email=ctx.email, addon_key=addon_key[:32]),
                "mode": platform.settings.stripe_mode}

    @r.post("/billing/packs/{pack_key}/checkout")
    def pack_checkout(pack_key: str, ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Buy an extra-video pack (one-time Stripe payment). The videos are added when Stripe confirms the payment."""
        ctx.require_role("owner")
        return {"url": BL.start_pack_checkout(s, platform, workspace_id=ctx.workspace_id, email=ctx.email, pack_key=pack_key[:32]),
                "mode": platform.settings.stripe_mode}

    @r.get("/referral")
    def referral(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return BL.referral_summary(s, platform, ctx.workspace_id)

    @r.post("/billing/portal")
    def portal(ctx: TenantContext = Depends(ctx_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ctx.require_role("owner")
        return {"url": BL.portal_url(s, platform, ctx.workspace_id)}

    @r.post("/stripe/webhook")
    async def stripe_webhook(request: Request) -> dict[str, Any]:
        with platform.db.session() as rs:
            AC.check_rate(rs, platform, "webhook", ip(request))
        payload = await request.body()
        try:
            status = BL.handle_webhook_request(platform, payload, request.headers.get("stripe-signature", ""))
        except BL.WebhookSignatureError:
            raise HTTPException(status_code=400, detail="invalid signature") from None
        return {"received": True, "status": status}

    # ---------------------------------------------------------------- admin (platform admins only; audited; secrets redacted)
    a = APIRouter(prefix="/api/admin")

    @a.get("/overview")
    def admin_overview(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        audit(s, "admin.view_overview", actor=ctx.user_id)
        count = lambda m, *w: s.scalar(select(func.count()).select_from(m).where(*w)) or 0  # noqa: E731
        return {"users": count(User), "workspaces": count(Workspace), "activeSubscriptions": count(Subscription, Subscription.status.in_(("active", "trialing"))),
                "jobs": {st: count(GenerationJob, GenerationJob.state == st) for st in ("QUEUED", "READY", "NEEDS_ATTENTION", "FAILED", "CANCELED")},
                "connectedChannels": count(Channel, Channel.status == "connected"), "platformSpendTodayUsd": BL.platform_spend_today(s, platform),
                "storageBytes": int(s.scalar(select(func.coalesce(func.sum(Asset.size_bytes), 0))) or 0),
                "workers": [{"id": w.worker_id, "kind": w.kind, "host": (w.info or {}).get("host"), "lastSeen": w.last_seen, "job": w.current_job_id} for w in s.scalars(select(WorkerHeartbeat))],
                "maintenance": platform.maintenance(s), "flags": platform.flags(s), "signupMode": platform.signup_mode(s), "banner": platform.settings.banner()}

    @a.get("/business")
    def admin_business(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        audit(s, "admin.view_business", actor=ctx.user_id)
        return BL.business_metrics(s, platform)

    @a.get("/users")
    def admin_users(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_users", actor=ctx.user_id)
        return [{"id": u.id, "email": u.email, "status": u.status, "verified": u.email_verified_at is not None, "admin": u.is_platform_admin,
                 "createdAt": u.created_at, "lastLoginAt": u.last_login_at} for u in s.scalars(select(User).order_by(User.created_at.desc()).limit(500))]

    @a.get("/workspaces")
    def admin_workspaces(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_workspaces", actor=ctx.user_id)
        out = []
        for w in s.scalars(select(Workspace).order_by(Workspace.created_at.desc()).limit(500)):
            sub = s.scalar(select(Subscription).where(Subscription.workspace_id == w.id))
            out.append({"id": w.id, "name": w.name, "status": w.status, "plan": sub.plan_key if sub else None, "subscription": sub.status if sub else None,
                        "channels": s.scalar(select(func.count()).select_from(Channel).where(Channel.workspace_id == w.id)) or 0,
                        "storageBytes": storage_bytes_for(s, w.id)})
        return out

    @a.get("/jobs")
    def admin_jobs(state: str | None = Query(default=None, max_length=20), ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_jobs", actor=ctx.user_id, details={"state": state})
        q = select(GenerationJob).order_by(GenerationJob.queued_at.desc()).limit(300)
        if state:
            q = q.where(GenerationJob.state == state)
        return [{**JB.public_job(j), "workspaceId": j.workspace_id, "attempt": j.attempt, "creditState": j.credit_state,
                 "costEstimate": (j.cost_estimate or {}).get("total_usd"), "paidStageInFlight": j.paid_stage_in_flight} for j in s.scalars(q)]

    @a.get("/jobs/{job_id}")
    def admin_job(job_id: str, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        j = s.get(GenerationJob, job_id)
        if j is None:
            raise HTTPException(status_code=404, detail="Not found.")
        audit(s, "admin.view_job", actor=ctx.user_id, workspace_id=j.workspace_id, target_type="job", target_id=j.id)
        ev = s.scalars(select(JobEvent).where(JobEvent.job_id == j.id).order_by(JobEvent.id)).all()
        return {**JB.public_job(j), "workspaceId": j.workspace_id, "attempt": j.attempt, "creditState": j.credit_state,
                "failure": redact(j.internal_error), "costEstimate": redact(j.cost_estimate), "events": [{"at": e.at, "state": e.state, "message": e.message, "worker": e.worker_id} for e in ev]}

    @a.get("/reports")
    def admin_reports(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        audit(s, "admin.view_reports", actor=ctx.user_id)
        ready_jobs = s.scalars(select(GenerationJob).where(GenerationJob.state == "READY", GenerationJob.kind == "generate")).all()
        known = [ (j.cost_estimate or {}).get("total_usd") for j in ready_jobs]
        known_vals = [c for c in known if c is not None]
        consumed = s.scalar(select(func.count()).select_from(UsageLedger).where(UsageLedger.event_type == "VIDEO_GENERATION_COMMITTED")) or 0
        return {"subscriptionRevenue": "UNKNOWN (requires Stripe live data; not derived from TEST configuration)",
                "videoCreditsConsumed": consumed,
                "estimatedGenerationCostPerVideoUsd": round(sum(known_vals) / len(known_vals), 4) if known_vals else "UNKNOWN",
                "videosWithUnknownCost": len(known) - len(known_vals),
                "estimatedStorageCost": "UNKNOWN (provider pricing not configured)", "estimatedMargin": "UNKNOWN (needs revenue and complete cost data)"}

    class MaintenanceIn(BaseModel):
        enabled: bool
        message: str = Field(default="", max_length=300)

    @a.post("/maintenance")
    def admin_maintenance(body: MaintenanceIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        platform.set_setting(s, "maintenance", {"enabled": body.enabled, "message": body.message}, ctx.user_id)
        audit(s, "admin.maintenance", actor=ctx.user_id, details=body.model_dump())
        return platform.maintenance(s)

    class FlagsIn(BaseModel):
        flags: dict[str, bool]

    @a.post("/flags")
    def admin_flags(body: FlagsIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        cur = dict(platform.setting(s, "flags", {}) or {})
        cur.update({k: bool(v) for k, v in body.flags.items() if k in platform.flags(s)})
        platform.set_setting(s, "flags", cur, ctx.user_id)
        audit(s, "admin.flags", actor=ctx.user_id, details=cur)
        return platform.flags(s)

    @a.post("/users/{user_id}/approve")
    def admin_approve(user_id: str, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        u = s.get(User, user_id)
        if u is None or u.status != "pending_approval":
            raise HTTPException(status_code=409, detail="This user is not waiting for approval.")
        u.status = "active"
        audit(s, "admin.user_approved", actor=ctx.user_id, target_type="user", target_id=u.id)
        EM.send_account_approved(s, platform, u, f"{platform.settings.public_base_url}/login")
        return {"id": u.id, "status": u.status}

    class InviteIn(BaseModel):
        note: str = Field(default="", max_length=200)
        maxUses: int = Field(default=1, ge=1, le=100)

    @a.post("/invites", status_code=201)
    def admin_invite(body: InviteIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        code = AU.create_invite(s, platform, created_by=ctx.user_id, note=body.note, max_uses=body.maxUses)
        audit(s, "admin.invite_created", actor=ctx.user_id, details={"note": body.note, "max_uses": body.maxUses})
        return {"code": code, "note": "Shown once. Only its hash is stored."}

    @a.get("/invites")
    def admin_invites(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_invites", actor=ctx.user_id)
        return [{"id": i.id, "note": i.note, "uses": i.uses, "maxUses": i.max_uses, "expiresAt": i.expires_at, "revokedAt": i.revoked_at, "createdAt": i.created_at}
                for i in s.scalars(select(Invite).order_by(Invite.created_at.desc()).limit(200))]

    @a.post("/invites/{invite_id}/revoke")
    def admin_invite_revoke(invite_id: str, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        inv = AU.revoke_invite(s, platform, invite_id, ctx.user_id)
        return {"id": inv.id, "revokedAt": inv.revoked_at}

    class EnforcementIn(BaseModel):
        suspend: bool | None = None
        generationDisabled: bool | None = None
        publishingDisabled: bool | None = None
        reason: str = Field(default="", max_length=300)

    @a.post("/workspaces/{workspace_id}/enforcement")
    def admin_enforcement(workspace_id: str, body: EnforcementIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        ws = AC.set_enforcement(s, platform, actor=ctx.user_id, workspace_id=workspace_id, suspend=body.suspend, generation_disabled=body.generationDisabled,
                                publishing_disabled=body.publishingDisabled, reason=body.reason)
        return {"id": ws.id, "status": ws.status, "generationDisabled": ws.generation_disabled, "publishingDisabled": ws.publishing_disabled,
                "reason": ws.enforcement_reason}

    @a.get("/observability")
    def admin_observability(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        audit(s, "admin.view_observability", actor=ctx.user_id)
        return OB.metrics(s, platform)

    @a.get("/costs")
    def admin_costs(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        audit(s, "admin.view_costs", actor=ctx.user_id)
        st = platform.settings
        return {**OB.cost_report(s, platform), "guards": {"maxPaidGenerationsPerDay": st.platform_max_paid_generations_per_day,
                                                          "maxAiImageSpendPerDayUsd": st.platform_max_ai_image_spend_per_day_usd,
                                                          "maxCostPerVideoUsd": st.platform_max_cost_per_video_usd,
                                                          "maxDailySpendUsd": st.platform_max_daily_spend_usd,
                                                          "maxTotalSpendUsd": st.platform_max_total_spend_usd or None,
                                                          "blockedReason": BL.paid_work_blocked(s, platform)}}

    @a.get("/quota")
    def admin_quota(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        return Q.summary(s, platform)

    @a.get("/health")
    def admin_health(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        """Detailed readiness WITHOUT secrets: only whether each dependency is configured / reachable."""
        from .config import valid_callback
        from .db import current_revision

        st = platform.settings
        audit(s, "admin.view_health", actor=ctx.user_id)
        try:
            storage_ok = platform.storage.exists("ws/00000000-0000-0000-0000-000000000000/working/00000000-0000-0000-0000-000000000000.json") in (True, False)
        except Exception:  # noqa: BLE001
            storage_ok = False
        try:
            from alembic.script import ScriptDirectory
            from .db import alembic_config

            head = ScriptDirectory.from_config(alembic_config(st.database_url)).get_current_head()
            rev = current_revision(st.database_url)
        except Exception:  # noqa: BLE001
            head = rev = None
        beats = s.scalars(select(WorkerHeartbeat)).all()
        now = platform.now()
        fresh = lambda kind: any(b.kind == kind and OB._aware(b.last_seen) > now - __import__("datetime").timedelta(minutes=2) for b in beats)  # noqa: E731
        return {"environment": st.environment, "banner": st.banner(),
                "database": {"ok": True, "migration": rev, "head": head, "current": rev == head},
                "storage": {"ok": storage_ok, "backend": getattr(platform.storage, "name", "?")},
                "worker": {"ok": fresh("worker")}, "scheduler": {"ok": fresh("scheduler")},
                "email": {"mode": st.email_mode.upper(), "provider": st.email_provider, "providerConfigured": bool(st.email_smtp_host or st.email_provider_key),
                          "failures": int(s.scalar(select(func.count()).select_from(EmailOutbox).where(EmailOutbox.status == "failed")) or 0)},
                "stripe": {"mode": st.stripe_mode, "webhookSecretConfigured": bool(st.stripe_webhook_secret), "pricesConfigured": sorted(st.stripe_prices),
                           "annualPricesConfigured": sorted(st.stripe_annual_prices), "packPricesConfigured": sorted(st.stripe_pack_prices)},
                "google": {"youtubeMode": st.youtube_label, "clientConfigured": bool(st.google_client_id and st.google_client_secret),
                           "redirectUri": YT.redirect_uri(platform), "redirectValid": valid_callback(YT.redirect_uri(platform), st.public_base_url),
                           "redirectHttps": YT.redirect_uri(platform).startswith("https://"), "realTestChannelsAllowlisted": len(st.youtube_real_test_channel_ids),
                           "auditApproved": st.youtube_audit_approved, "privateLock": st.youtube_private_lock},
                "quota": Q.summary(s, platform), "derivedAnalyticsEnabled": st.youtube_derived_analytics_enabled,
                "betaCaps": {"maxUsers": st.beta_max_users, "maxTotalChannels": st.beta_max_total_channels, "maxConcurrentJobs": st.beta_max_concurrent_jobs,
                             "maxDailyGenerations": st.beta_max_daily_generations},
                "errorTracking": "sentry" if st.sentry_dsn else "local structured logging"}

    class SchedulerIn(BaseModel):
        paused: bool

    @a.post("/scheduler")
    def admin_scheduler(body: SchedulerIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        platform.set_setting(s, "scheduler_paused", body.paused, ctx.user_id)
        audit(s, "admin.scheduler_paused" if body.paused else "admin.scheduler_resumed", actor=ctx.user_id)
        return {"paused": body.paused}

    @a.get("/support")
    def admin_support(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_support", actor=ctx.user_id)
        return [{"id": x.id, "workspaceId": x.workspace_id, "subject": x.subject, "message": x.message, "requestId": x.request_id, "status": x.status,
                 "createdAt": x.created_at} for x in s.scalars(select(SupportRequest).order_by(SupportRequest.created_at.desc()).limit(200))]

    @a.get("/publish-attempts")
    def admin_attempts(state: str | None = Query(default=None, max_length=16), ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        audit(s, "admin.view_publish_attempts", actor=ctx.user_id, details={"state": state})
        q = select(PublishAttempt).order_by(PublishAttempt.created_at.desc()).limit(300)
        if state:
            q = q.where(PublishAttempt.state == state)
        return [{**PB.attempt_json(x), "workspaceId": x.workspace_id} for x in s.scalars(q)]

    @a.post("/publish-attempts/{attempt_id}/reconcile")
    def admin_reconcile(attempt_id: str, body: ReconcileIn, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        x = s.get(PublishAttempt, attempt_id)
        if x is None:
            raise HTTPException(status_code=404, detail="Not found.")
        owner_ctx = TenantContext(user_id=ctx.user_id, workspace_id=x.workspace_id, role="owner", session_id="admin", email=ctx.email)
        out = PB.reconcile(s, platform, owner_ctx, attempt_id, action=body.action, youtube_video_id=body.youtubeVideoId)
        audit(s, "admin.publish_reconcile", actor=ctx.user_id, workspace_id=x.workspace_id, target_type="publish_attempt", target_id=x.id,
              details={"action": body.action})
        return out

    @a.post("/jobs/{job_id}/retry")
    def admin_retry(job_id: str, ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> dict[str, Any]:
        j = s.get(GenerationJob, job_id)
        if j is None:
            raise HTTPException(status_code=404, detail="Not found.")
        if j.kind == "publish" or j.state not in ("FAILED", "NEEDS_ATTENTION"):
            raise HTTPException(status_code=409, detail="Only stopped generation jobs can be retried; uploads with uncertain results never are.")
        owner_ctx = TenantContext(user_id=ctx.user_id, workspace_id=j.workspace_id, role="owner", session_id="admin", email=ctx.email)
        JB.retry_job(s, platform, owner_ctx, job_id)
        audit(s, "admin.job_retry", actor=ctx.user_id, workspace_id=j.workspace_id, target_type="job", target_id=j.id)
        return {"ok": True}

    @a.get("/emails")
    def admin_emails(ctx: TenantContext = Depends(admin_dep), s: Session = Depends(db, scope="function")) -> list[dict[str, Any]]:
        """Development outbox viewer (no email is ever sent from development)."""
        if platform.settings.is_production:
            raise HTTPException(status_code=404, detail="Not found.")
        return [{"to": e.to_address, "template": e.template, "subject": e.subject, "status": e.status, "provider": e.provider, "attempts": e.attempts,
                 "error": e.error, "createdAt": e.created_at, "sentAt": e.sent_at} for e in s.scalars(select(EmailOutbox).order_by(EmailOutbox.id.desc()).limit(50))]

    app.include_router(r)
    app.include_router(a)

    # ---------------------------------------------------------------- crawler files (never the SPA page)
    from . import seo as SEO

    def site_base() -> str:
        return platform.settings.public_base_url.rstrip("/")

    @app.api_route("/robots.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse)
    def robots() -> str:
        return f"User-agent: *\nDisallow: /app\nDisallow: /api/\nDisallow: /admin\nAllow: /\nSitemap: {site_base()}/sitemap.xml\n"

    @app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
    def sitemap() -> Response:
        page = FRONTEND_DIST / "saas.html"
        lastmod = time.strftime("%Y-%m-%d", time.gmtime(page.stat().st_mtime)) if page.is_file() else None
        return Response(SEO.sitemap(site_base(), FRONTEND_DIST, lastmod), media_type="application/xml",
                        headers={"cache-control": "public, max-age=3600"})

    @app.api_route("/llms.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse)
    def llms() -> str:
        return SEO.llms_txt(site_base(), list(platform.plans.values()), FRONTEND_DIST)

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"])
    def favicon() -> Response:
        icon = FRONTEND_DIST / "assets" / "brand" / "favicon-32.png"
        if not icon.is_file():
            raise HTTPException(status_code=404, detail="Not found.")
        return Response(icon.read_bytes(), media_type="image/png", headers={"cache-control": "public, max-age=86400"})

    # ---------------------------------------------------------------- SPA (saas.html) for everything else
    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], response_class=HTMLResponse)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found.")
        page = FRONTEND_DIST / "saas.html"
        template = page.read_text(encoding="utf-8") if page.is_file() else DEV_TEMPLATE
        meta = SEO.page_meta(full_path, base=site_base(), plans=list(platform.plans.values()), dist=FRONTEND_DIST)
        return HTMLResponse(SEO.render(template, meta, base=site_base()), status_code=meta.status)

    if (FRONTEND_DIST / "assets").is_dir():
        from fastapi.staticfiles import StaticFiles

        class CachedAssets(StaticFiles):
            """Vite's hashed build files never change under the same name: cache them for a year (page speed is a ranking
            signal). Unhashed files such as the brand images get a day."""
            def file_response(self, full_path, stat_result, scope, status_code=200):
                resp = super().file_response(full_path, stat_result, scope, status_code)
                hashed = Path(full_path).parent == FRONTEND_DIST / "assets"   # Vite output sits at the top; brand/ is copied as-is
                resp.headers["cache-control"] = "public, max-age=31536000, immutable" if hashed else "public, max-age=86400"
                return resp

        app.mount("/assets", CachedAssets(directory=FRONTEND_DIST / "assets"), name="assets")
        app.router.routes.insert(0, app.router.routes.pop())   # assets before the SPA catch-all
    return app
