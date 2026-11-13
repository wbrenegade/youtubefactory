"""SaaS YouTube integration: server-side web OAuth, encrypted per-channel credentials, analytics and publishing.

OAuth (authorization code + PKCE, server-side web flow):
  start   -> random state (only its SHA-256 stored) bound to user + workspace + session + purpose, 10-minute expiry, PKCE verifier
             encrypted at rest -> redirect to Google (access_type=offline, prompt=consent select_account)
  callback-> state must exist, be unused, unexpired, and belong to the SAME logged-in session/workspace (no CSRF, no token
             substitution, no wrong-workspace callback) -> exchange code -> channels.list(mine=true) with the new access token ->
             channel ID ONLY from that API response -> refresh token encrypted (Fernet) -> saved for that workspace + channel.
Refresh tokens never reach the browser. LOCAL desktop mode keeps its file-based tokens; this module is SaaS-only.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import urllib.parse
from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Any, Protocol

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import AnalyticsConnection, AnalyticsDaily, Channel, GenerationJob, OAuthState, PublishAttempt, Video, YouTubeCredential
from .platform import Platform, audit, notify
from .quota import QUOTA_ERROR_REASONS, QuotaExhausted
from .security import new_token, token_hash
from .tenancy import TenantContext, get_owned

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


def requested_scopes(s: Session, platform: Platform) -> list[str]:
    """Minimum scopes (Google verification): analytics is asked for only while the analytics feature is on."""
    return SCOPES if platform.flag(s, "analytics") else SCOPES[:2]
STATE_MINUTES = 10


class GoogleClient(Protocol):
    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]: ...
    def refresh(self, *, refresh_token: str) -> dict[str, Any]: ...
    def revoke(self, *, token: str) -> None: ...
    def my_channels(self, *, access_token: str) -> list[dict[str, Any]]: ...
    def analytics_daily(self, *, access_token: str, start: str, end: str) -> dict[str, Any]: ...
    def analytics_by_video(self, *, access_token: str, start: str, end: str) -> dict[str, Any]: ...
    def upload_video(self, *, access_token: str, path: str, metadata: dict[str, Any], progress: Any = None) -> str: ...
    def set_thumbnail(self, *, access_token: str, video_id: str, path: str, content_type: str) -> None: ...
    def video_status(self, *, access_token: str, video_id: str) -> dict[str, Any] | None: ...
    def recent_uploads(self, *, access_token: str, max_results: int = 25) -> list[dict[str, Any]]: ...


class TokenRevoked(Exception):
    pass


class UploadRejected(Exception):
    """Definitive failure BEFORE any video bytes were sent: nothing can exist on YouTube, a new attempt is safe."""


class UploadAmbiguous(Exception):
    """Bytes were (or may have been) sent and no confirmation was received: the outcome is uncertain. Never retried automatically."""


class UploadQuotaExceeded(UploadRejected, QuotaExhausted):
    """Google refused to open the upload session because the project's Video Uploads quota is used up. Nothing was sent, so the
    upload waits for the quota reset instead of failing."""

    def __init__(self, reason: str = "quotaExceeded"):
        QuotaExhausted.__init__(self, "video_uploads", reason)


def _quota_reason(resp: Any) -> str | None:
    """The project-quota reason in a Google error response (403 quotaExceeded / dailyLimitExceeded), else None. Auth, network and
    other API errors (including uploadLimitExceeded, the channel's own upload limit) are NOT quota exhaustion."""
    if resp is None or resp.status_code != 403:
        return None
    reasons = set(_google_reason(resp).split(","))
    hit = reasons & QUOTA_ERROR_REASONS
    return sorted(hit)[0] if hit else None


def _check(resp: Any, bucket: str = "general") -> None:
    reason = _quota_reason(resp)
    if reason:
        raise QuotaExhausted(bucket, reason)
    resp.raise_for_status()


API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
CHUNK_BYTES = 8 * 1024 * 1024           # multiple of 256 KiB, as the resumable protocol requires
MAX_RESUMES = 5


def video_resource(meta: dict[str, Any]) -> dict[str, Any]:
    """videos.insert body. Same safety semantics as the local publisher (publish_youtube.py build_status): a scheduled upload is
    PRIVATE until publishAt; selfDeclaredMadeForKids and containsSyntheticMedia are always sent explicitly."""
    status: dict[str, Any] = {"privacyStatus": meta.get("visibility") or "private",
                              "selfDeclaredMadeForKids": bool(meta.get("madeForKids", False)),
                              "containsSyntheticMedia": bool(meta.get("containsSyntheticMedia", True))}
    if meta.get("publishAt"):
        status["privacyStatus"] = "private"
        status["publishAt"] = meta["publishAt"]
    snippet = {"title": str(meta.get("title") or "")[:100], "description": str(meta.get("description") or "")[:5000],
               "categoryId": str(meta.get("categoryId") or "27")}
    if meta.get("tags"):
        snippet["tags"] = list(meta["tags"])
    return {"snippet": snippet, "status": status}


class HttpGoogleClient:
    """Real Google endpoints via httpx (OAuth 2.0, YouTube Data API v3, YouTube Analytics API v2).
    Used only when YOUTUBE_MODE=real_test (or in production). Tests inject an httpx.MockTransport; the suite never calls the real
    network. In staging, outbound traffic goes through the egress proxy (HTTPS_PROXY is honored)."""

    def __init__(self, client_id: str, client_secret: str, *, transport: Any = None, sleep: Any = None):
        import time

        self.client_id, self.client_secret = client_id, client_secret
        self._transport = transport
        self._sleep = sleep or time.sleep

    def _http(self, timeout: float = 30):
        import httpx

        return httpx.Client(timeout=httpx.Timeout(timeout, connect=15), transport=self._transport, follow_redirects=False)

    @staticmethod
    def _auth(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
        with self._http() as c:
            r = c.post("https://oauth2.googleapis.com/token", data={"code": code, "client_id": self.client_id, "client_secret": self.client_secret,
                                                                     "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": code_verifier})
        if r.status_code != 200:
            raise HTTPException(status_code=400, detail="Google did not accept the authorization. Try connecting again.")
        return r.json()

    def refresh(self, *, refresh_token: str) -> dict[str, Any]:
        with self._http() as c:
            r = c.post("https://oauth2.googleapis.com/token", data={"refresh_token": refresh_token, "client_id": self.client_id,
                                                                     "client_secret": self.client_secret, "grant_type": "refresh_token"})
        if r.status_code == 400 and "invalid_grant" in r.text:
            raise TokenRevoked()
        r.raise_for_status()
        return r.json()

    def revoke(self, *, token: str) -> None:
        with self._http() as c:
            c.post("https://oauth2.googleapis.com/revoke", data={"token": token})

    def my_channels(self, *, access_token: str) -> list[dict[str, Any]]:
        with self._http() as c:
            r = c.get(f"{API}/channels", params={"part": "snippet", "mine": "true", "maxResults": 50}, headers=self._auth(access_token))
        _check(r)
        return [{"id": it["id"], "title": it["snippet"].get("title"), "handle": it["snippet"].get("customUrl"),
                 "thumbnail": ((it["snippet"].get("thumbnails") or {}).get("default") or {}).get("url")} for it in r.json().get("items") or []]

    def _report(self, access_token: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._http() as c:
            r = c.get("https://youtubeanalytics.googleapis.com/v2/reports", headers=self._auth(access_token), params={"ids": "channel==MINE", **params})
        r.raise_for_status()
        return r.json()

    def analytics_daily(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        return self._report(access_token, {"startDate": start, "endDate": end, "dimensions": "day", "sort": "day",
                                           "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,subscribersGained,subscribersLost"})

    def analytics_by_video(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        return self._report(access_token, {"startDate": start, "endDate": end, "dimensions": "video", "sort": "-views", "maxResults": 200,
                                           "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,subscribersLost"})

    # ---- resumable upload (YouTube Data API "resumable upload protocol")
    def upload_video(self, *, access_token: str, path: str, metadata: dict[str, Any], progress: Any = None) -> str:
        import os

        import httpx

        size = os.path.getsize(path)
        if size <= 0:
            raise UploadRejected("empty video file")
        params = {"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "true" if metadata.get("notifySubscribers", True) else "false"}
        headers = {**self._auth(access_token), "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"}
        with self._http(120) as c:
            try:
                r = c.post(f"{UPLOAD_API}/videos", params=params, headers=headers, json=video_resource(metadata))
            except httpx.HTTPError as exc:     # no session and no bytes: nothing can exist on YouTube
                raise UploadRejected(f"upload session could not be created ({type(exc).__name__})") from None
            session = r.headers.get("location") or ""
            if _quota_reason(r):
                raise UploadQuotaExceeded(_quota_reason(r) or "quotaExceeded")
            if r.status_code != 200 or not session.startswith("https://www.googleapis.com/upload/"):
                raise UploadRejected(f"YouTube refused the upload ({r.status_code} {_google_reason(r)})")
            offset, resumes = 0, 0
            with open(path, "rb") as fh:
                while True:
                    fh.seek(offset)
                    chunk = fh.read(CHUNK_BYTES)
                    last = offset + len(chunk) - 1
                    try:
                        resp = c.put(session, content=chunk, headers={**self._auth(access_token), "Content-Range": f"bytes {offset}-{last}/{size}"})
                    except httpx.HTTPError:
                        resp = None
                    if resp is not None and resp.status_code in (200, 201):
                        return _video_id(resp)
                    if resp is not None and resp.status_code == 308:
                        offset, resumes = _next_offset(resp, offset), 0
                        if progress:
                            progress(offset / size)
                        continue
                    if resp is not None and resp.status_code in (400, 401, 403):
                        raise UploadAmbiguous(f"upload stopped after bytes were sent ({resp.status_code} {_google_reason(resp)})")
                    # transient (network error, 5xx, 429): ask the session how much it has, then resume from there
                    resumes += 1
                    if resumes > MAX_RESUMES:
                        raise UploadAmbiguous("upload interrupted repeatedly; result unknown")
                    self._sleep(min(2 ** resumes, 30))
                    try:
                        st = c.put(session, content=b"", headers={**self._auth(access_token), "Content-Range": f"bytes */{size}"})
                    except httpx.HTTPError:
                        continue
                    if st.status_code in (200, 201):
                        return _video_id(st)
                    if st.status_code == 308:
                        offset = _next_offset(st, 0)
                        continue
                    if st.status_code in (404, 410):
                        raise UploadAmbiguous("upload session expired before YouTube confirmed the video")

    def set_thumbnail(self, *, access_token: str, video_id: str, path: str, content_type: str) -> None:
        with open(path, "rb") as fh, self._http(60) as c:
            r = c.post(f"{UPLOAD_API}/thumbnails/set", params={"videoId": video_id, "uploadType": "media"},
                       headers={**self._auth(access_token), "Content-Type": content_type}, content=fh.read())
        if _quota_reason(r):
            raise QuotaExhausted("general", _quota_reason(r) or "quotaExceeded")
        if r.status_code >= 400:
            raise RuntimeError(f"thumbnail not set ({r.status_code} {_google_reason(r)})")

    def video_status(self, *, access_token: str, video_id: str) -> dict[str, Any] | None:
        with self._http() as c:
            r = c.get(f"{API}/videos", params={"part": "snippet,status,processingDetails", "id": video_id}, headers=self._auth(access_token))
        _check(r)
        items = r.json().get("items") or []
        if not items:
            return None
        it = items[0]
        sn, stt = it.get("snippet") or {}, it.get("status") or {}
        return {"id": it.get("id"), "channelId": sn.get("channelId"), "title": sn.get("title"), "publishedAt": sn.get("publishedAt"),
                "privacyStatus": stt.get("privacyStatus"), "publishAt": stt.get("publishAt"), "uploadStatus": stt.get("uploadStatus"),
                "madeForKids": stt.get("selfDeclaredMadeForKids", stt.get("madeForKids")), "containsSyntheticMedia": stt.get("containsSyntheticMedia"),
                "processingStatus": (it.get("processingDetails") or {}).get("processingStatus")}

    def recent_uploads(self, *, access_token: str, max_results: int = 25) -> list[dict[str, Any]]:
        """The authenticated channel's uploads playlist: channels.list + playlistItems.list, 2 general units (no search.list call)."""
        with self._http() as c:
            r = c.get(f"{API}/channels", params={"part": "contentDetails", "mine": "true"}, headers=self._auth(access_token))
            _check(r)
            items = r.json().get("items") or []
            if not items:
                return []
            channel_id = items[0].get("id")
            playlist = ((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
            r = c.get(f"{API}/playlistItems", params={"part": "snippet,status", "playlistId": playlist, "maxResults": min(50, max_results)},
                      headers=self._auth(access_token))
            _check(r)
        out = []
        for it in r.json().get("items") or []:
            sn = it.get("snippet") or {}
            out.append({"videoId": (sn.get("resourceId") or {}).get("videoId"), "title": sn.get("title"), "publishedAt": sn.get("publishedAt"),
                        "channelId": channel_id, "privacyStatus": (it.get("status") or {}).get("privacyStatus")})
        return out


def _video_id(resp: Any) -> str:
    try:
        vid = (resp.json() or {}).get("id")
    except ValueError:
        vid = None
    if not vid:
        raise UploadAmbiguous("YouTube finished the upload but returned no video id")
    return str(vid)


def _next_offset(resp: Any, default: int) -> int:
    rng = resp.headers.get("range") or ""
    if rng.startswith("bytes=") and "-" in rng:
        return int(rng.split("-")[-1]) + 1
    return default


def _google_reason(resp: Any) -> str:
    try:
        err = (resp.json() or {}).get("error") or {}
        reasons = [e.get("reason") for e in err.get("errors") or [] if e.get("reason")]
        return ",".join(reasons)[:120] or str(err.get("status") or "")[:60]
    except ValueError:
        return ""


# ---------------------------------------------------------------- OAuth

def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def start_connect(s: Session, platform: Platform, ctx: TenantContext, *, reconnect_channel_id: str | None = None) -> str:
    ctx.require_role("admin")
    if reconnect_channel_id:
        get_owned(s, Channel, reconnect_channel_id, ctx)
    else:
        BL.can_connect_channel(s, platform, ctx.workspace_id).raise_if_denied()
    mock = is_mock(platform)
    if not mock and (not platform.settings.google_client_id or not platform.settings.google_redirect_uri):
        raise HTTPException(status_code=503, detail="YouTube connection is not configured on this server yet.")
    state = new_token()
    verifier, challenge = _pkce()
    s.add(OAuthState(state_hash=token_hash(state), user_id=ctx.user_id, workspace_id=ctx.workspace_id, session_id=ctx.session_id,
                     purpose="reconnect_channel" if reconnect_channel_id else "connect_channel", target_channel_id=reconnect_channel_id,
                     encrypted_code_verifier=platform.cipher.encrypt(verifier), expires_at=platform.now() + timedelta(minutes=STATE_MINUTES)))
    audit(s, "oauth.started", actor=ctx.user_id, workspace_id=ctx.workspace_id, details={"purpose": "reconnect" if reconnect_channel_id else "connect"})
    q = {"client_id": platform.settings.google_client_id or "mock", "redirect_uri": redirect_uri(platform), "response_type": "code",
         "scope": " ".join(requested_scopes(s, platform)), "access_type": "offline", "include_granted_scopes": "true", "prompt": "consent select_account",
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    base = f"{platform.settings.public_base_url}/api/oauth/youtube/mock-consent" if mock else AUTH_URL
    return f"{base}?{urllib.parse.urlencode(q)}"


def is_mock(platform: Platform) -> bool:
    from .fakes import MockYouTube

    return isinstance(getattr(platform.google, "inner", platform.google), MockYouTube)


def redirect_uri(platform: Platform) -> str:
    return platform.settings.google_redirect_uri or f"{platform.settings.public_base_url}/api/oauth/youtube/callback"


@dataclass
class CallbackResult:
    channels: list[Channel]
    skipped: list[str]


def handle_callback(s: Session, platform: Platform, ctx: TenantContext, *, state: str, code: str) -> CallbackResult:
    row = s.scalar(select(OAuthState).where(OAuthState.state_hash == token_hash(state or "")))
    now = platform.now()
    if row is None:   # unknown / forged state (Phase 17 fix: this used to raise AttributeError -> HTTP 500)
        raise HTTPException(status_code=400, detail="This connection link expired. Start again from Channels.")
    exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if row.used_at is not None or exp < now:
        raise HTTPException(status_code=400, detail="This connection link expired. Start again from Channels.")
    if row.session_id != ctx.session_id or row.workspace_id != ctx.workspace_id or row.user_id != ctx.user_id:
        row.used_at = now   # a state presented by the wrong session is burned: it can never be completed afterwards
        audit(s, "oauth.callback_rejected", actor=ctx.user_id, workspace_id=ctx.workspace_id, details={"reason": "session/workspace mismatch"})
        raise HTTPException(status_code=403, detail="This connection was started from a different session. Start again from Channels.")
    row.used_at = now  # single use, even if the rest fails
    tokens = platform.google.exchange_code(code=code, code_verifier=platform.cipher.decrypt(row.encrypted_code_verifier),
                                           redirect_uri=redirect_uri(platform))
    granted = set((tokens.get("scope") or "").split())
    if not {SCOPES[0], SCOPES[1]} <= granted:
        raise HTTPException(status_code=400, detail="YouTube upload and read permissions are required. Try again and allow access.")
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise HTTPException(status_code=400, detail="Google did not return long-term access. Remove the app from your Google account permissions and connect again.")
    found = platform.google.my_channels(access_token=tokens["access_token"])
    if not found:
        raise HTTPException(status_code=400, detail="That Google account has no YouTube channel.")
    if row.purpose == "reconnect_channel":
        target = get_owned(s, Channel, row.target_channel_id, ctx)
        found = [c for c in found if c["id"] == target.youtube_channel_id]
        if not found:
            raise HTTPException(status_code=409, detail="You signed in with a different channel than the one you are reconnecting. Nothing was changed.")
    out, skipped = [], []
    for c in found:
        if c["id"] in platform.settings.youtube_blocked_channel_ids:
            skipped.append(f"{c.get('title')}: this channel cannot be connected in this environment")
            continue
        if platform.settings.youtube_mode == "real_test" and c["id"] not in platform.settings.youtube_real_test_channel_ids:
            skipped.append(f"{c.get('title')}: REAL TEST YOUTUBE only connects allow-listed test channels")
            continue
        cap = platform.settings.beta_max_total_channels
        if cap and not s.scalar(select(Channel.id).where(Channel.workspace_id == ctx.workspace_id, Channel.youtube_channel_id == c["id"])) and \
                (s.scalar(select(func.count()).select_from(Channel).where(Channel.status == "connected")) or 0) >= cap:
            skipped.append(f"{c.get('title')}: FaceFree's channel limit is reached for now")
            continue
        other = s.scalar(select(Channel).where(Channel.youtube_channel_id == c["id"], Channel.workspace_id != ctx.workspace_id, Channel.status == "connected"))
        if other is not None:
            skipped.append(f"{c.get('title')}: already connected to another workspace")
            continue
        ch = s.scalar(select(Channel).where(Channel.workspace_id == ctx.workspace_id, Channel.youtube_channel_id == c["id"]))
        if ch is None:
            if not BL.can_connect_channel(s, platform, ctx.workspace_id).ok:
                skipped.append(f"{c.get('title')}: plan channel limit reached")
                continue
            ch = Channel(workspace_id=ctx.workspace_id, youtube_channel_id=c["id"], title=c.get("title") or c["id"], connected_by=ctx.user_id)
            s.add(ch)
            s.flush()
        ch.title, ch.handle, ch.thumbnail_url, ch.status, ch.disconnected_at = c.get("title") or ch.title, c.get("handle"), c.get("thumbnail"), "connected", None
        cred = s.scalar(select(YouTubeCredential).where(YouTubeCredential.channel_id == ch.id))
        enc = platform.cipher.encrypt(refresh)
        if cred is None:
            s.add(YouTubeCredential(workspace_id=ctx.workspace_id, channel_id=ch.id, encrypted_refresh_token=enc, scopes=" ".join(sorted(granted)),
                                     created_at=platform.now(), last_refreshed_at=platform.now()))
        else:
            cred.encrypted_refresh_token, cred.scopes, cred.revoked_at, cred.last_refreshed_at = enc, " ".join(sorted(granted)), None, platform.now()
        if SCOPES[2] in granted and s.scalar(select(AnalyticsConnection).where(AnalyticsConnection.channel_id == ch.id)) is None:
            s.add(AnalyticsConnection(workspace_id=ctx.workspace_id, channel_id=ch.id, status="pending"))
        audit(s, "channel.connected", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="channel", target_id=ch.id, details={"youtube_channel_id": c["id"]})
        out.append(ch)
    return CallbackResult(out, skipped)


def _mark_revoked(platform: Platform, channel_id: str, workspace_id: str, title: str) -> None:
    """Access was removed in the customer's Google account. Google API data policy: the stored token and the API-derived analytics
    are deleted now. Committed in its OWN transaction (the caller's request is about to fail and roll back)."""
    with platform.db.session() as s2:
        c2 = s2.get(Channel, channel_id)
        if c2 is None or c2.workspace_id != workspace_id:
            return
        c2.status = "revoked"
        s2.execute(delete(YouTubeCredential).where(YouTubeCredential.channel_id == channel_id))
        s2.execute(delete(AnalyticsDaily).where(AnalyticsDaily.workspace_id == workspace_id, AnalyticsDaily.channel_id == channel_id))
        s2.execute(delete(AnalyticsConnection).where(AnalyticsConnection.channel_id == channel_id))
        if notify(s2, workspace_id, "youtube_disconnected", "YouTube disconnected",
                  f"Access to “{title}” was removed in Google. Reconnect it to keep posting.", link="/app/channels",
                  dedupe_key=f"revoked:{channel_id}:{platform.now().date()}"):
            from . import email as EM

            EM.send_youtube_disconnected(s2, platform, workspace_id, channel=title, link=f"{platform.settings.public_base_url}/app/channels")
        audit(s2, "channel.token_revoked", workspace_id=workspace_id, target_type="channel", target_id=channel_id)


def access_token_for(s: Session, platform: Platform, channel: Channel) -> str:
    cred = s.scalar(select(YouTubeCredential).where(YouTubeCredential.channel_id == channel.id, YouTubeCredential.workspace_id == channel.workspace_id))
    if cred is None or cred.revoked_at is not None or channel.status != "connected":
        raise HTTPException(status_code=409, detail="This channel needs to be reconnected.")
    try:
        tok = platform.google.refresh(refresh_token=platform.cipher.decrypt(cred.encrypted_refresh_token))
    except TokenRevoked:
        _mark_revoked(platform, channel.id, channel.workspace_id, channel.title)
        channel.status = "revoked"
        raise HTTPException(status_code=409, detail="This channel needs to be reconnected.") from None
    cred.last_refreshed_at = platform.now()
    if tok.get("refresh_token"):  # Google may rotate refresh tokens
        cred.encrypted_refresh_token = platform.cipher.encrypt(tok["refresh_token"])
    return tok["access_token"]


CREDENTIAL_CHECK_DAYS = 7


def check_credentials(platform: Platform, *, limit: int = 25) -> int:
    """Scheduler: refresh each stored token at least weekly (no quota cost). A token removed in the customer's Google account is then
    found within a week even when nothing is posted, and is deleted with the channel's analytics. No session is held during the call."""
    cutoff = platform.now() - timedelta(days=CREDENTIAL_CHECK_DAYS)
    with platform.db.session() as s:
        due = [(c.id, c.channel_id) for c in s.scalars(select(YouTubeCredential).where(
            YouTubeCredential.revoked_at.is_(None),
            func.coalesce(YouTubeCredential.last_refreshed_at, YouTubeCredential.created_at) < cutoff).limit(limit))]
    checked = 0
    for cred_id, channel_id in due:
        with platform.db.session() as s:
            cred, ch = s.get(YouTubeCredential, cred_id), s.get(Channel, channel_id)
            if cred is None or ch is None or ch.status != "connected":
                continue
            token, workspace_id, title = platform.cipher.decrypt(cred.encrypted_refresh_token), ch.workspace_id, ch.title
        try:
            tok = platform.google.refresh(refresh_token=token)
        except TokenRevoked:
            _mark_revoked(platform, channel_id, workspace_id, title)
            checked += 1
            continue
        except Exception:  # noqa: BLE001 - a network problem is retried on a later tick
            continue
        with platform.db.session() as s:
            cred = s.get(YouTubeCredential, cred_id)
            if cred is not None:
                cred.last_refreshed_at = platform.now()
                if tok.get("refresh_token"):
                    cred.encrypted_refresh_token = platform.cipher.encrypt(tok["refresh_token"])
        checked += 1
    return checked


def disconnect(s: Session, platform: Platform, ctx: TenantContext, channel_id: str, *, purge_analytics: bool = True) -> Channel:
    """Removes stored credentials (and best-effort revokes them at Google). Never deletes the YouTube channel or its videos."""
    ctx.require_role("admin")
    ch = get_owned(s, Channel, channel_id, ctx)
    cred = s.scalar(select(YouTubeCredential).where(YouTubeCredential.channel_id == ch.id))
    if cred is not None:
        try:
            platform.google.revoke(token=platform.cipher.decrypt(cred.encrypted_refresh_token))
        except Exception:  # noqa: BLE001 - revocation is best effort; local deletion always happens
            pass
        s.delete(cred)
    if purge_analytics:
        s.execute(delete(AnalyticsDaily).where(AnalyticsDaily.workspace_id == ctx.workspace_id, AnalyticsDaily.channel_id == ch.id))
    s.execute(delete(AnalyticsConnection).where(AnalyticsConnection.channel_id == ch.id))
    # uploads that have not started are canceled; videos already uploaded or scheduled ON YouTube are left exactly as they are there
    from .jobs import _finish

    for att in s.scalars(select(PublishAttempt).where(PublishAttempt.workspace_id == ctx.workspace_id, PublishAttempt.channel_id == ch.id,
                                                      PublishAttempt.state == "QUEUED")):
        att.state, att.finished_at, att.diagnostic = "CANCELED", platform.now(), "Channel disconnected before the upload started."
        job = s.get(GenerationJob, att.job_id) if att.job_id else None
        if job is not None and job.state == "QUEUED":
            _finish(s, platform, job, "CANCELED", "Channel disconnected before the upload started.")
        v = s.get(Video, att.video_id)
        if v is not None and v.status == "publishing":
            v.status = "ready"
    ch.status, ch.disconnected_at = "disconnected", platform.now()
    audit(s, "channel.disconnected", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="channel", target_id=ch.id, details={"purged_analytics": purge_analytics})
    return ch


# ---------------------------------------------------------------- analytics (tenant + channel scoped; API-derived, retained per policy)

def sync_channel_analytics(s: Session, platform: Platform, channel: Channel, *, start: str, end: str) -> int:
    from ui.backend.analytics import parse_report

    token = access_token_for(s, platform, channel)
    ids = {c["id"] for c in platform.google.my_channels(access_token=token)}
    if channel.youtube_channel_id not in ids:   # the credential must still belong to THIS channel; never merge another channel's data
        raise HTTPException(status_code=409, detail="The stored authorization no longer matches this channel. Reconnect it.")
    rows = parse_report(platform.google.analytics_daily(access_token=token, start=start, end=end), today=platform.now().date())
    n = 0
    for r in rows:
        existing = s.scalar(select(AnalyticsDaily).where(AnalyticsDaily.workspace_id == channel.workspace_id, AnalyticsDaily.channel_id == channel.id,
                                                         AnalyticsDaily.video_key == "", AnalyticsDaily.day == r["day"]))
        metrics = {k: v for k, v in r.items() if k not in ("day", "provisional")}
        if existing is None:
            s.add(AnalyticsDaily(workspace_id=channel.workspace_id, channel_id=channel.id, video_key="", day=r["day"], metrics=metrics,
                                 provisional=bool(r["provisional"]), fetched_at=platform.now()))
        else:
            existing.metrics, existing.provisional, existing.fetched_at = metrics, bool(r["provisional"]), platform.now()
        n += 1
    conn = s.scalar(select(AnalyticsConnection).where(AnalyticsConnection.channel_id == channel.id))
    if conn is not None:
        conn.status, conn.last_sync_at, conn.last_error, conn.consecutive_failures = "ok", platform.now(), None, 0
    return n


def sync_video_analytics(s: Session, platform: Platform, channel: Channel, *, start: str, end: str) -> int:
    """Per-video totals for the period (dimension=video). Stored as API-derived rows keyed by the YouTube video id, day = period end."""
    token = access_token_for(s, platform, channel)
    if channel.youtube_channel_id not in {c["id"] for c in platform.google.my_channels(access_token=token)}:
        raise HTTPException(status_code=409, detail="The stored authorization no longer matches this channel. Reconnect it.")
    rep = platform.google.analytics_by_video(access_token=token, start=start, end=end)
    names = [h.get("name") for h in rep.get("columnHeaders") or []]
    n = 0
    for row in rep.get("rows") or []:
        rec = dict(zip(names, row))
        vid = str(rec.pop("video", "") or "")[:32]
        if not vid:
            continue
        metrics = {k: v for k, v in rec.items() if isinstance(v, (int, float))}
        metrics["periodStart"], metrics["periodEnd"] = start, end
        existing = s.scalar(select(AnalyticsDaily).where(AnalyticsDaily.workspace_id == channel.workspace_id, AnalyticsDaily.channel_id == channel.id,
                                                         AnalyticsDaily.video_key == vid, AnalyticsDaily.day == end))
        if existing is None:
            s.add(AnalyticsDaily(workspace_id=channel.workspace_id, channel_id=channel.id, video_key=vid, day=end, metrics=metrics, provisional=False,
                                 fetched_at=platform.now()))
        else:
            existing.metrics, existing.fetched_at = metrics, platform.now()
        n += 1
    return n


def apply_retention(s: Session, platform: Platform) -> int:
    """API-derived analytics older than ANALYTICS_RETENTION_DAYS (fetched_at) are deleted; customer-created and factory-derived data are
    not touched here. The retention period itself requires legal/YouTube API policy review before launch."""
    cutoff = platform.now() - timedelta(days=platform.settings.analytics_retention_days)
    res = s.execute(delete(AnalyticsDaily).where(AnalyticsDaily.fetched_at < cutoff))
    return int(res.rowcount or 0)


ANALYTICS_SYNC_HOURS = 24


def sync_due_analytics(platform: Platform, *, limit: int = 10) -> int:
    """Scheduler: refresh each analytics-connected channel's last 28 days about once a day, so the numbers stay current without
    pressing Sync now (and are re-fetched before ANALYTICS_RETENTION_DAYS removes them). Only while the analytics feature is on.
    A failure backs off (6 h per consecutive failure, at most 48 h); a token removed in Google is handled by access_token_for."""
    now = platform.now()
    with platform.db.session() as s:
        if not platform.flag(s, "analytics"):
            return 0
        from . import quota as Q

        if not Q.general_available(s, platform, 2 * limit):   # each channel sync uses 2 channels.list (general); analytics has its own quota
            return 0
        due = [c.channel_id for c in s.scalars(select(AnalyticsConnection).join(Channel, Channel.id == AnalyticsConnection.channel_id).where(
            Channel.status == "connected", (AnalyticsConnection.next_sync_at.is_(None)) | (AnalyticsConnection.next_sync_at <= now))
            .order_by(AnalyticsConnection.next_sync_at.is_not(None), AnalyticsConnection.next_sync_at).limit(limit))]
    synced = 0
    end, start = (now.date() - timedelta(days=1)).isoformat(), (now.date() - timedelta(days=28)).isoformat()
    for channel_id in due:
        try:
            with platform.db.session() as s:
                ch = s.get(Channel, channel_id)
                if ch is None or ch.status != "connected":
                    continue
                sync_channel_analytics(s, platform, ch, start=start, end=end)
                sync_video_analytics(s, platform, ch, start=start, end=end)
                conn = s.scalar(select(AnalyticsConnection).where(AnalyticsConnection.channel_id == channel_id))
                if conn is not None:
                    conn.next_sync_at = platform.now() + timedelta(hours=ANALYTICS_SYNC_HOURS)
            synced += 1
        except Exception as exc:  # noqa: BLE001 - one channel's problem never stops the others; retried after a back-off
            with platform.db.session() as s:
                conn = s.scalar(select(AnalyticsConnection).where(AnalyticsConnection.channel_id == channel_id))
                if conn is not None:
                    conn.consecutive_failures = int(conn.consecutive_failures or 0) + 1
                    conn.status, conn.last_error = "error", str(getattr(exc, "detail", exc))[:500]
                    conn.next_sync_at = platform.now() + timedelta(hours=min(48, 6 * conn.consecutive_failures))
    return synced
