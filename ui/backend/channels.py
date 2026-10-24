"""Phase 15: Create / connect YouTube channels.

The public YouTube Data API has NO channel-creation method, so YouTubeFactory never tries to create a channel. It orchestrates the steps
around the one required human step (creating the channel on YouTube's own website):

  draft -> (create mode) open the official YouTube page in the user's browser -> user creates the channel ->
  DETECT: a normal Google consent flow on this PC (the user picks the new channel in Google's account/channel chooser), then
          YouTube Data API channels.list(mine=true) -> channels not yet known to the factory ->
  CONNECT: the user selects one of the API-returned channels (IDs come ONLY from the API) -> its token is stored in its OWN file and
           registered as its own credentials profile (never the existing 'default' token) ->
  CONFIGURE: one domain profile's publishing block is bound to that channel (a domain already bound to another channel is refused)
  -> optional analytics (Phase 14, per-channel token) -> optional automation (disabled until the user enables it) -> ready.

Nothing here publishes, uploads, deletes a YouTube channel, enables automation, or sends token contents to the browser. Branding images
stay local; profile pictures/banners must be applied in YouTube Studio (the factory's tokens are upload + read-only).
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

YOUTUBE_CREATE_URL = "https://www.youtube.com/channel_switcher"   # official "Your channels" page with "Create a channel"
YOUTUBE_STUDIO_URL = "https://studio.youtube.com/channel/{channel_id}/editing/profile"
UPLOAD_SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]  # same as the uploader
DRAFT_STATUSES = ("draft", "waiting_for_youtube", "authorizing", "detected", "connected", "configured", "ready")
AUDIENCES = ("not_made_for_kids", "made_for_kids")
CATEGORIES = {"2": "Autos & Vehicles", "22": "People & Blogs", "24": "Entertainment", "25": "News & Politics", "26": "Howto & Style",
              "27": "Education", "28": "Science & Technology"}
TOPIC_STRATEGIES = {"MANUAL_QUEUE": "Manual (my topic list)", "AUTO_DISCOVERY": "Discovery", "MIXED": "Mixed"}
CONTENT_STYLES = ("Troubleshooting", "How-To", "Explainers", "News/Trends", "Educational")
HANDLE_RE = re.compile(r"^@?[A-Za-z0-9._-]{3,30}$")
MAX_IMAGE_BYTES = 6 * 1024 * 1024

router = APIRouter(prefix="/api/channel-setup")
_LOCK = threading.RLock()

# Test hooks (no real Google calls in tests): flow_factory(client_secrets_path, scopes) -> object with run_local_server(**kw) -> creds;
# channel_lister(creds) -> list of channel dicts from the Data API.
FLOW_FACTORY: Callable[..., Any] | None = None
CHANNEL_LISTER: Callable[[Any], list[dict[str, Any]]] | None = None
IMAGE_PROVIDER_FACTORY: Callable[..., Any] | None = None


def B():
    from . import app as backend

    return backend


def _root() -> Path:
    return Path(B().ROOT)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return s[:40] or "channel"


# ---------------------------------------------------------------- paths

def drafts_path() -> Path:
    return _root() / "ui" / "backend" / "data" / "channel_setup_drafts.json"


def draft_dir(draft_id: str) -> Path:
    return _root() / "ui" / "backend" / "data" / "channel_setup" / draft_id


def pending_token_path(draft_id: str) -> Path:
    return _root() / "secrets" / "pending" / f"youtube_setup_{draft_id}.json"


def registry_path() -> Path:
    return _root() / "data" / "publishing" / "channel_registry.json"


def credentials_path() -> Path:
    from scripts.youtube_factory.core.publishing import CREDENTIALS_FILE

    return _root() / CREDENTIALS_FILE


# ---------------------------------------------------------------- registry (local metadata; never secrets)

def registry() -> dict[str, dict[str, Any]]:
    data = _read(registry_path(), {}) or {}
    return dict(data.get("channels") or {})


def _save_registry(channels: dict[str, dict[str, Any]]) -> None:
    _write(registry_path(), {"note": "Channels connected through YouTubeFactory. Local metadata only: no tokens or secrets.", "channels": channels})


def known_channel_ids() -> set[str]:
    """Every channel the factory already knows: profile publishing blocks, credentials registry, channel registry."""
    from scripts.youtube_factory.core.publishing import credentials_registry

    from .analytics import configured_channels

    ids = {c["channelId"] for c in configured_channels(_root())}
    ids |= {str(c.get("authenticated_channel_id")) for c in credentials_registry(_root()).values() if c.get("authenticated_channel_id")}
    ids |= set(registry())
    return {i for i in ids if i}


# ---------------------------------------------------------------- drafts

def _drafts() -> list[dict[str, Any]]:
    rows = _read(drafts_path(), [])
    return rows if isinstance(rows, list) else []


def _save_drafts(rows: list[dict[str, Any]]) -> None:
    _write(drafts_path(), rows)


def get_draft(draft_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{12}", draft_id or ""):
        raise HTTPException(status_code=400, detail="Invalid setup id.")
    d = next((x for x in _drafts() if x["id"] == draft_id), None)
    if not d:
        raise HTTPException(status_code=404, detail="That channel setup no longer exists.")
    return d


def save_draft(d: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        rows = [x for x in _drafts() if x["id"] != d["id"]]
        d["updatedAt"] = _now()
        rows.append(d)
        _save_drafts(rows)
    return d


def public_draft(d: dict[str, Any]) -> dict[str, Any]:
    """What the browser may see: no token paths, no credentials, no OAuth values."""
    out = json.loads(json.dumps(d))
    det = out.get("detection") or {}
    det.pop("pendingToken", None)
    out["detection"] = det
    out["handoff"] = {"url": YOUTUBE_CREATE_URL, "studioUrl": YOUTUBE_STUDIO_URL.format(channel_id=(out.get("connected") or {}).get("channelId") or "")}
    br = out.get("branding") or {}
    for kind in ("profileImage", "banner"):
        if br.get(kind):
            br[kind] = {k: v for k, v in br[kind].items() if k != "path"} | {"url": f"/api/channel-setup/drafts/{d['id']}/branding/{'profile' if kind == 'profileImage' else 'banner'}"}
    return out


class DraftIn(BaseModel):
    mode: str = Field(default="create", max_length=10)


@router.get("/drafts")
def list_drafts() -> list[dict[str, Any]]:
    return [public_draft(d) for d in sorted(_drafts(), key=lambda x: x.get("createdAt") or "", reverse=True)]


@router.post("/drafts", status_code=201)
def create_draft(body: DraftIn) -> dict[str, Any]:
    if body.mode not in ("create", "connect"):
        raise HTTPException(status_code=422, detail="mode must be create or connect")
    d = {"id": uuid.uuid4().hex[:12], "mode": body.mode, "status": "draft", "step": 0, "createdAt": _now(),
         "idea": {"name": "", "niche": "", "description": ""},
         "identity": {"name": "", "handle": "", "fallbackHandles": [], "country": "US", "language": "en", "audience": "not_made_for_kids",
                      "handleStatus": "Will be confirmed by YouTube during channel creation."},
         "strategy": {"domain": "", "topicStrategy": "MANUAL_QUEUE", "videoLength": "6–10 minutes", "videosPerWeek": 2, "contentStyle": "Troubleshooting"},
         "branding": {"description": "", "keywords": [], "colors": [], "theme": "", "profileImage": None, "banner": None},
         "detection": {"status": "idle", "candidates": [], "known": [], "message": ""},
         "connected": None, "config": None, "analyticsChoice": None, "history": [{"at": _now(), "status": "draft"}]}
    return public_draft(save_draft(d))


@router.get("/drafts/{draft_id}")
def read_draft(draft_id: str) -> dict[str, Any]:
    return public_draft(get_draft(draft_id))


class DraftPatch(BaseModel):
    step: int | None = Field(default=None, ge=0, le=10)
    idea: dict[str, Any] | None = None
    identity: dict[str, Any] | None = None
    strategy: dict[str, Any] | None = None
    branding: dict[str, Any] | None = None


def _clean_handle(h: str) -> str:
    h = str(h or "").strip()
    if not h:
        return ""
    if not HANDLE_RE.fullmatch(h):
        raise HTTPException(status_code=422, detail="Handles are 3–30 letters, numbers, periods, underscores or hyphens.")
    return "@" + h.lstrip("@")


@router.patch("/drafts/{draft_id}")
def update_draft(draft_id: str, body: DraftPatch) -> dict[str, Any]:
    d = get_draft(draft_id)
    if body.idea is not None:
        d["idea"].update({k: str(body.idea.get(k) or "")[:limit] for k, limit in (("name", 100), ("niche", 200), ("description", 1000)) if k in body.idea})
    if body.identity is not None:
        i = body.identity
        ident = d["identity"]
        if "name" in i:
            ident["name"] = str(i["name"] or "")[:100]
        if "handle" in i:
            ident["handle"] = _clean_handle(i["handle"])
        if "fallbackHandles" in i:
            ident["fallbackHandles"] = [_clean_handle(h) for h in (i["fallbackHandles"] or [])[:3] if str(h or "").strip()]
        if "country" in i:
            ident["country"] = str(i["country"] or "")[:2].upper()
        if "language" in i:
            ident["language"] = str(i["language"] or "")[:10]
        if "audience" in i:
            if i["audience"] not in AUDIENCES:
                raise HTTPException(status_code=422, detail="Choose whether the channel is made for kids.")
            ident["audience"] = i["audience"]
    if body.strategy is not None:
        s = body.strategy
        st = d["strategy"]
        if "domain" in s:
            available = {p.stem for p in (_root() / "profiles").glob("*.json")}
            if s["domain"] and s["domain"] not in available:
                raise HTTPException(status_code=422, detail="Choose a configured domain profile.")
            st["domain"] = s["domain"]
        if "topicStrategy" in s:
            if s["topicStrategy"] not in TOPIC_STRATEGIES:
                raise HTTPException(status_code=422, detail="Unknown topic strategy.")
            st["topicStrategy"] = s["topicStrategy"]
        if "videoLength" in s:
            st["videoLength"] = str(s["videoLength"] or "")[:40]
        if "videosPerWeek" in s:
            st["videosPerWeek"] = max(0, min(14, int(s["videosPerWeek"] or 0)))
        if "contentStyle" in s:
            st["contentStyle"] = str(s["contentStyle"] or "")[:40]
    if body.branding is not None:
        br = d["branding"]
        b = body.branding
        if "description" in b:
            br["description"] = str(b["description"] or "")[:1000]
        if "keywords" in b:
            br["keywords"] = [str(k).strip()[:40] for k in (b["keywords"] or []) if str(k).strip()][:20]
        if "colors" in b:
            br["colors"] = [c for c in (b["colors"] or []) if re.fullmatch(r"#[0-9a-fA-F]{6}", str(c))][:4]
        if "theme" in b:
            themes = {p.stem for p in (_root() / "themes").glob("*.json")}
            if b["theme"] and b["theme"] not in themes:
                raise HTTPException(status_code=422, detail="Unknown visual theme.")
            br["theme"] = b["theme"] or ""
    if body.step is not None:
        d["step"] = body.step
    return public_draft(save_draft(d))


@router.delete("/drafts/{draft_id}")
def delete_draft(draft_id: str) -> dict[str, Any]:
    """Cancel Setup / Delete Draft: removes ONLY YouTubeFactory's local unfinished setup (draft record, its local branding files and
    any pending, unconnected authorization). It never touches a YouTube channel or an already-connected channel's token."""
    d = get_draft(draft_id)
    if d.get("status") in ("configured", "ready"):
        raise HTTPException(status_code=409, detail="This channel is already set up. Only its finished setup record remains; nothing to cancel.")
    pending_token_path(draft_id).unlink(missing_ok=True)
    shutil.rmtree(draft_dir(draft_id), ignore_errors=True)
    with _LOCK:
        _save_drafts([x for x in _drafts() if x["id"] != draft_id])
    return {"deleted": True, "youtubeChannelDeleted": False,
            "message": "The local setup was removed. Nothing on YouTube was changed."}


# ---------------------------------------------------------------- free suggestions (no AI, no network)

@router.post("/drafts/{draft_id}/suggest")
def suggest(draft_id: str) -> dict[str, Any]:
    """Instant, deterministic suggestions from what the user typed. No AI and no paid calls."""
    d = get_draft(draft_id)
    name = (d["identity"].get("name") or d["idea"].get("name") or "").strip()
    niche = (d["idea"].get("niche") or "").strip()
    words = re.findall(r"[A-Za-z0-9]+", name)
    camel = "".join(w[:1].upper() + w[1:] for w in words)
    handles = []
    for h in (camel, camel + "HQ", camel + "Channel", "".join(w[:1] for w in words).upper() + "Fixes" if len(words) > 2 else camel + "TV"):
        h = h[:30]
        if len(h) >= 3 and f"@{h}" not in handles:
            handles.append(f"@{h}")
    keywords = []
    for w in re.findall(r"[a-z]{4,}", f"{niche} {name}".lower()):
        if w not in keywords and w not in ("before", "your", "with", "that", "this", "from"):
            keywords.append(w)
    desc = (f"{name}: {niche[:1].upper() + niche[1:]}." if niche else f"{name}.") + \
           " Clear, evidence-based videos that help you understand a problem before you spend money on it."
    return {"handles": handles[:4], "keywords": keywords[:10], "description": desc.strip(), "ai": False,
            "note": "Instant suggestions from your own words (no AI, no cost). Handle availability is confirmed only by YouTube."}


# ---------------------------------------------------------------- official YouTube handoff

@router.post("/drafts/{draft_id}/youtube-handoff")
def youtube_handoff(draft_id: str) -> dict[str, Any]:
    d = get_draft(draft_id)
    if d["mode"] != "create":
        raise HTTPException(status_code=409, detail="Connecting an existing channel does not need the YouTube creation step.")
    if d["status"] in ("draft", "waiting_for_youtube"):
        _set_status(d, "waiting_for_youtube")
    d["handoffAt"] = _now()
    save_draft(d)
    return {"action": "open_browser", "url": YOUTUBE_CREATE_URL, "apiChannelCreation": False,
            "instructions": ["Sign into the Google account you want to manage the channel.", "Choose Create a new channel.",
                             "Enter the channel name and handle.", "Complete any verification YouTube requests.", "Return to YouTubeFactory."]}


def _set_status(d: dict[str, Any], status: str) -> None:
    if d.get("status") != status:
        d["status"] = status
        d.setdefault("history", []).append({"at": _now(), "status": status})


# ---------------------------------------------------------------- detection (Google consent + channels.list mine=true)

def _client_secrets() -> Path:
    from scripts.youtube_factory.core.publishing import credentials_registry

    reg = credentials_registry(_root())
    base = reg.get("default") or next(iter(reg.values()), {})
    path = _root() / (base.get("client_secrets") or "secrets/youtube_oauth_client.json")
    if not path.is_file():
        raise HTTPException(status_code=409, detail="The YouTube OAuth client file is missing, so channels cannot be authorized yet.")
    return path


def _list_channels(creds: Any) -> list[dict[str, Any]]:
    if CHANNEL_LISTER is not None:
        return CHANNEL_LISTER(creds)
    from googleapiclient.discovery import build

    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    res = yt.channels().list(part="snippet,statistics", mine=True, maxResults=50).execute()
    out = []
    for it in res.get("items") or []:
        sn, st = it.get("snippet") or {}, it.get("statistics") or {}
        out.append({"id": it["id"], "title": sn.get("title"), "handle": sn.get("customUrl"), "description": (sn.get("description") or "")[:300],
                    "thumbnail": ((sn.get("thumbnails") or {}).get("default") or {}).get("url"), "country": sn.get("country"),
                    "subscriberCount": None if st.get("hiddenSubscriberCount") else st.get("subscriberCount"), "videoCount": st.get("videoCount")})
    return out


def _run_detection(draft_id: str) -> None:
    d = get_draft(draft_id)
    try:
        if FLOW_FACTORY is not None:
            flow = FLOW_FACTORY(str(_client_secrets()), UPLOAD_SCOPES)
        else:
            from google_auth_oauthlib.flow import InstalledAppFlow

            flow = InstalledAppFlow.from_client_secrets_file(str(_client_secrets()), UPLOAD_SCOPES)
        creds = flow.run_local_server(host="localhost", port=0, open_browser=True, prompt="select_account consent", access_type="offline",
                                      timeout_seconds=900, authorization_prompt_message="",
                                      success_message="YouTubeFactory received the authorization. You can close this tab and return to the app.")
        channels = _list_channels(creds)
        known = known_channel_ids()
        new = [c for c in channels if c.get("id") and c["id"] not in known]
        old = [c for c in channels if c.get("id") and c["id"] in known]
        if new:
            path = pending_token_path(draft_id)  # pending token: never one of the registered token files
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(creds.to_json(), encoding="utf-8")
            tmp.replace(path)
        d = get_draft(draft_id)
        d["detection"] = {"status": "found" if new else "none", "candidates": new, "known": [{"id": c["id"], "title": c.get("title")} for c in old],
                          "pendingToken": bool(new), "detectedAt": _now(),
                          "message": ("New channel found." if len(new) == 1 else f"{len(new)} new channels found. Choose the right one.") if new else
                          ("Google returned only channels YouTubeFactory already knows." if old else "That Google account returned no YouTube channel.")}
        _set_status(d, "detected" if new else ("waiting_for_youtube" if d["mode"] == "create" else "draft"))
        save_draft(d)
    except Exception as exc:  # noqa: BLE001 - shown to the user; nothing is saved
        d = get_draft(draft_id)
        d["detection"] = {"status": "failed", "candidates": [], "known": [], "message": f"Authorization did not complete: {str(exc)[:300]}"}
        _set_status(d, "waiting_for_youtube" if d["mode"] == "create" else "draft")
        save_draft(d)


@router.post("/drafts/{draft_id}/detect")
def detect(draft_id: str, run_async: bool = True) -> dict[str, Any]:
    d = get_draft(draft_id)
    if d["status"] in ("connected", "configured", "ready"):
        raise HTTPException(status_code=409, detail="A channel is already connected for this setup.")
    if d.get("detection", {}).get("status") == "authorizing":
        raise HTTPException(status_code=409, detail="Waiting for you to finish in the Google window that opened.")
    _client_secrets()
    pending_token_path(draft_id).unlink(missing_ok=True)
    d["detection"] = {"status": "authorizing", "candidates": [], "known": [],
                      "message": "A Google window opened in your browser. Sign in and pick the channel to connect."}
    _set_status(d, "authorizing")
    save_draft(d)
    if run_async:
        threading.Thread(target=_run_detection, args=(draft_id,), daemon=True, name="ytf-channel-detect").start()
    else:
        _run_detection(draft_id)
    return public_draft(get_draft(draft_id))


# ---------------------------------------------------------------- connect (channel ID only from the API result)

class ConnectIn(BaseModel):
    channelId: str = Field(min_length=10, max_length=40)


def _unique_token_path(title: str, channel_id: str) -> Path:
    base = f"youtube_{_slug(title)}-{channel_id[-6:].lower()}"
    path = _root() / "secrets" / f"{base}.json"
    if path.name == "youtube_token.json" or path.exists():
        raise HTTPException(status_code=409, detail="A token file for this channel already exists; it is never overwritten.")
    return path


@router.post("/drafts/{draft_id}/connect")
def connect(draft_id: str, body: ConnectIn) -> dict[str, Any]:
    d = get_draft(draft_id)
    det = d.get("detection") or {}
    cand = next((c for c in det.get("candidates") or [] if c.get("id") == body.channelId), None)
    if not cand:
        raise HTTPException(status_code=409, detail="Choose one of the channels YouTube returned. Channel IDs are never typed or guessed.")
    if body.channelId in known_channel_ids():
        raise HTTPException(status_code=409, detail="That channel is already connected to YouTubeFactory.")
    pending = pending_token_path(draft_id)
    if not pending.is_file():
        raise HTTPException(status_code=409, detail="The authorization for this channel expired. Run detection again.")
    with _LOCK:
        from scripts.youtube_factory.core.publishing import credentials_registry

        token = _unique_token_path(cand.get("title") or "channel", body.channelId)
        cred_name = f"ch_{_slug(cand.get('title') or 'channel').replace('-', '_')}_{body.channelId[-6:].lower()}"
        reg = credentials_registry(_root())
        if cred_name in reg or cred_name == "default":
            raise HTTPException(status_code=409, detail="A credentials profile with this name already exists; it is never overwritten.")
        base = reg.get("default") or {}
        token.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(pending), str(token))
        data = _read(credentials_path(), {}) or {}
        data.setdefault("profiles", {})[cred_name] = {
            "client_secrets": base.get("client_secrets") or "secrets/youtube_oauth_client.json",
            "token": token.relative_to(_root()).as_posix(), "authenticated_channel_id": body.channelId,
            "authenticated_channel_title": cand.get("title"), "uploader_args": [], "connected_via": "YouTubeFactory channel setup", "connected_at": _now()}
        _write(credentials_path(), data)
        chans = registry()
        chans[body.channelId] = {"title": cand.get("title"), "handle": cand.get("handle"), "thumbnail": cand.get("thumbnail"),
                                 "country": d["identity"].get("country"), "language": d["identity"].get("language"),
                                 "audience": d["identity"].get("audience"), "credentialsProfile": cred_name, "connectedAt": _now(),
                                 "source": "created_with_wizard" if d["mode"] == "create" else "connected_existing", "draftId": draft_id,
                                 "strategy": d.get("strategy"), "domains": []}
        _save_registry(chans)
    d["connected"] = {"channelId": body.channelId, "title": cand.get("title"), "handle": cand.get("handle"), "thumbnail": cand.get("thumbnail"),
                      "credentialsProfile": cred_name, "connectedAt": _now()}
    d["detection"] = {**det, "pendingToken": False}
    _set_status(d, "connected")
    return public_draft(save_draft(d))


# ---------------------------------------------------------------- configure (bind ONE domain profile to the channel)

class ConfigureIn(BaseModel):
    domain: str = Field(min_length=2, max_length=40)
    categoryId: str = Field(default="27", max_length=4)
    visibility: str = Field(default="private", max_length=10)
    applyBranding: bool = True


def _backup_profile(path: Path) -> Path:
    dest = _root() / "ui" / "backend" / "data" / "profile_backups" / f"{path.stem}.{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    return dest


def bind_profile(*, domain: str, channel_id: str, title: str, cred_name: str, category_id: str, visibility: str, audience: str,
                 apply_branding: bool, theme: str = "") -> dict[str, Any]:
    from scripts.youtube_factory.core.profiles import validate_all

    path = _root() / "profiles" / f"{domain}.json"
    if not path.is_file():
        raise HTTPException(status_code=422, detail="Choose a configured domain profile.")
    profile = _read(path, {})
    pub = dict(profile.get("publishing") or {})
    bound = str(pub.get("youtube_channel_id") or "").strip()
    if bound and bound != channel_id:
        raise HTTPException(status_code=409, detail=f"The {profile.get('label') or domain} profile already publishes to "
                            f"“{pub.get('youtube_channel_title') or bound}”. Each domain profile publishes to exactly one channel; choose another profile.")
    if category_id not in CATEGORIES:
        raise HTTPException(status_code=422, detail="Choose a YouTube category.")
    if visibility not in ("private", "unlisted", "public"):
        raise HTTPException(status_code=422, detail="Choose Private, Unlisted or Public.")
    backup = _backup_profile(path)
    pub.update({"production_ready": True, "youtube_channel_id": channel_id, "youtube_channel_title": title, "youtube_category_id": category_id,
                "youtube_credentials_profile": cred_name, "publish_default_privacy": visibility, "made_for_kids": audience == "made_for_kids",
                "contains_synthetic_media": bool(pub.get("contains_synthetic_media", False)), "notify_subscribers": bool(pub.get("notify_subscribers", True)),
                "note": f"Connected through YouTubeFactory channel setup on {_now()[:10]}. Only {domain} projects publish here."})
    profile["publishing"] = pub
    if apply_branding:
        br = dict(profile.get("branding") or {})
        br.update({"channel_name": title, "brand_label": title.upper()[:60], "production_ready": True})
        if theme:
            br["visual_theme"] = theme
            profile["default_theme"] = theme
        profile["branding"] = br
        profile["channel"] = title
    _write(path, profile)
    result = validate_all(_root()).get(domain, {"ok": False, "problems": ["profile missing after write"]})
    if not result["ok"]:
        shutil.copy2(backup, path)  # never leave an invalid profile behind
        raise HTTPException(status_code=422, detail="The profile update did not pass validation and was reverted: " + "; ".join(result["problems"][:4]))
    return {"profile": domain, "backup": backup.name}


@router.post("/drafts/{draft_id}/configure")
def configure(draft_id: str, body: ConfigureIn) -> dict[str, Any]:
    d = get_draft(draft_id)
    conn = d.get("connected")
    if not conn:
        raise HTTPException(status_code=409, detail="Connect the channel first.")
    with _LOCK:
        bind_profile(domain=body.domain, channel_id=conn["channelId"], title=conn["title"], cred_name=conn["credentialsProfile"],
                     category_id=body.categoryId, visibility=body.visibility, audience=d["identity"].get("audience") or "not_made_for_kids",
                     apply_branding=body.applyBranding, theme=(d.get("branding") or {}).get("theme") or "")
        chans = registry()
        entry = chans.get(conn["channelId"], {})
        entry["domains"] = sorted(set(entry.get("domains") or []) | {body.domain})
        entry["defaultVisibility"] = body.visibility
        entry["categoryId"] = body.categoryId
        chans[conn["channelId"]] = entry
        _save_registry(chans)
    d["config"] = {"domain": body.domain, "categoryId": body.categoryId, "visibility": body.visibility, "automationEnabled": False,
                   "configuredAt": _now()}
    d["strategy"]["domain"] = body.domain
    _set_status(d, "configured")
    return public_draft(save_draft(d))


class FinishIn(BaseModel):
    analyticsChoice: str = Field(default="later", max_length=10)


@router.post("/drafts/{draft_id}/finish")
def finish(draft_id: str, body: FinishIn) -> dict[str, Any]:
    d = get_draft(draft_id)
    if d["status"] not in ("configured", "ready"):
        raise HTTPException(status_code=409, detail="Configure the channel before finishing.")
    d["analyticsChoice"] = body.analyticsChoice
    _set_status(d, "ready")
    return public_draft(save_draft(d))


# ---------------------------------------------------------------- branding (local only)

class ImageIn(BaseModel):
    kind: str = Field(max_length=10)          # profile | banner
    filename: str = Field(default="image.png", max_length=120)
    dataBase64: str = Field(max_length=int(MAX_IMAGE_BYTES * 1.4))


def _image_key(kind: str) -> str:
    if kind not in ("profile", "banner"):
        raise HTTPException(status_code=422, detail="kind must be profile or banner")
    return "profileImage" if kind == "profile" else "banner"


@router.post("/drafts/{draft_id}/branding/upload")
def upload_branding(draft_id: str, body: ImageIn) -> dict[str, Any]:
    d = get_draft(draft_id)
    key = _image_key(body.kind)
    try:
        raw = base64.b64decode(body.dataBase64.split(",", 1)[-1], validate=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="The image could not be read.") from exc
    if len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Images must be 6 MB or smaller.")
    ext = ".png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if raw[:3] == b"\xff\xd8\xff" else None
    if not ext:
        raise HTTPException(status_code=415, detail="Use a PNG or JPG image.")
    dest = draft_dir(draft_id) / f"{body.kind}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    for old in dest.parent.glob(f"{body.kind}.*"):
        old.unlink(missing_ok=True)
    dest.write_bytes(raw)
    d["branding"][key] = {"path": str(dest), "source": "uploaded", "filename": body.filename[:120], "bytes": len(raw), "at": _now(), "appliedToYouTube": False}
    return public_draft(save_draft(d))


@router.get("/drafts/{draft_id}/branding/{kind}")
def branding_file(draft_id: str, kind: str):
    d = get_draft(draft_id)
    item = (d.get("branding") or {}).get(_image_key(kind))
    path = Path((item or {}).get("path") or "")
    if not item or not path.is_file() or not path.resolve().is_relative_to(draft_dir(draft_id).resolve()):
        raise HTTPException(status_code=404, detail="No image yet.")
    return FileResponse(path)


def _image_provider() -> Any:
    from scripts.youtube_factory.visuals.ai_fallback import AIImageProvider

    policy = _read(_root() / "data" / "visual_policy.json", {}) or {}
    cfg = (policy.get("providers") or {}).get("ai_image") or {}
    settings = B().settings_obj()
    return IMAGE_PROVIDER_FACTORY(cfg, settings) if IMAGE_PROVIDER_FACTORY else AIImageProvider(cfg, settings=settings)


@router.get("/drafts/{draft_id}/branding/generate/estimate")
def branding_estimate(draft_id: str) -> dict[str, Any]:
    get_draft(draft_id)
    provider = _image_provider()
    ok, why = provider.available()
    return {"available": ok, "reason": why, "estimatedCostPerImage": provider.reservation() if ok else None,
            "note": "Nothing is generated until you confirm. Each image is charged to your lifetime AI budget."}


class GenerateImageIn(BaseModel):
    kind: str = Field(max_length=10)
    confirmCost: bool = False
    estimatedCost: float | None = None


@router.post("/drafts/{draft_id}/branding/generate")
def branding_generate(draft_id: str, body: GenerateImageIn) -> dict[str, Any]:
    """Optional, explicit, budget-confirmed AI image for channel branding (reuses the existing AI image provider and its lifetime-cap
    checks). Never called automatically. The result stays local."""
    d = get_draft(draft_id)
    key = _image_key(body.kind)
    if not body.confirmCost:
        raise HTTPException(status_code=400, detail="Confirm the estimated cost first.")
    if B().jobs.active:
        raise HTTPException(status_code=409, detail="The factory is busy; try again when the current job finishes.")
    provider = _image_provider()
    ok, why = provider.available()
    if not ok:
        raise HTTPException(status_code=409, detail=f"AI image generation is not available: {why}")
    if body.estimatedCost is None or abs(float(body.estimatedCost) - provider.reservation()) > 1e-6:
        raise HTTPException(status_code=409, detail="The estimated cost changed. Review it and confirm again.")
    name = d["identity"].get("name") or d["idea"].get("name") or "the channel"
    niche = d["idea"].get("niche") or ""
    prompt = (f"Simple, bold YouTube channel profile icon for '{name}' ({niche}). Flat vector style, centered symbol, no text, high contrast."
              if body.kind == "profile" else
              f"Wide YouTube channel banner background for '{name}' ({niche}). Clean, uncluttered, space in the centre for a title, no text.")

    class _P:
        slug = f"channel_setup_{draft_id}"

    dest = draft_dir(draft_id) / f"{body.kind}_ai.png"
    from scripts.youtube_factory.visuals.ai_fallback import AIGenerationRefused, AIGenerationUncertain

    try:
        cand = provider.generate_image(prompt, project=_P(), scene_id=f"branding_{body.kind}", dest=dest, used_images=0, used_cost=0.0,
                                       run_budget=float(provider.reservation()))
    except AIGenerationRefused as exc:
        raise HTTPException(status_code=409, detail=f"Not generated: {exc}") from exc
    except AIGenerationUncertain as exc:
        raise HTTPException(status_code=502, detail=f"The image request did not complete: {exc}") from exc
    d["branding"][key] = {"path": str(dest), "source": "ai_generated", "filename": dest.name, "bytes": dest.stat().st_size, "at": _now(),
                          "costUsd": (cand.raw_metadata or {}).get("cost_usd"), "appliedToYouTube": False}
    return public_draft(save_draft(d))


# ---------------------------------------------------------------- channel settings after setup

class ChannelSettingsIn(BaseModel):
    visibility: str | None = Field(default=None, max_length=10)


@router.post("/channels/{channel_id}/settings")
def channel_settings(channel_id: str, body: ChannelSettingsIn) -> dict[str, Any]:
    from .analytics import configured_channels

    ch = next((c for c in configured_channels(_root()) if c["channelId"] == channel_id), None)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found.")
    if body.visibility is not None:
        if body.visibility not in ("private", "unlisted", "public"):
            raise HTTPException(status_code=422, detail="Choose Private, Unlisted or Public.")
        for dom in ch["domains"]:
            path = _root() / "profiles" / f"{dom}.json"
            _backup_profile(path)
            prof = _read(path, {})
            prof.setdefault("publishing", {})["publish_default_privacy"] = body.visibility
            _write(path, prof)
    return {"channelId": channel_id, "visibility": body.visibility}


def channel_meta(channel_id: str) -> dict[str, Any]:
    return registry().get(channel_id, {})
