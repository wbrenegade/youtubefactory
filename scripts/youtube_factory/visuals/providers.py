"""Asset providers (sections 7, 8, 19-22). Every provider is optional: a missing key, disabled config or network failure marks that
provider unavailable and the run continues. Results are normalized to models.Candidate; rights are judged later by licensing.py
from the provider-supplied metadata (nothing here asserts what a provider's terms are).

Not supported on purpose: general web image search (Google/Bing), or any source without per-asset rights metadata.
YouTube clips are opt-in (YTF_YOUTUBE_CLIPS=1, visuals/youtube_clips.py): Standard-License commentary use, human review advised.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .licensing import license_statuses
from .models import Candidate, now

Transport = Callable[..., tuple[int, dict[str, str], bytes]]
MEDIA_EXT = {".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image", ".mp4": "video", ".webm": "video", ".mov": "video"}


class ProviderUnavailable(RuntimeError):
    pass


class AssetProvider:
    name = "base"
    trust = 0.5

    def __init__(self, cfg: dict[str, Any] | None = None, transport: Transport | None = None) -> None:
        self.cfg = dict(cfg or {})
        self.trust = float(self.cfg.get("trust", self.trust))
        self._transport = transport

    def transport(self) -> Transport:
        if self._transport is None:
            from ..phase3.net import http_request  # TLS verification on; never bypassed

            self._transport = http_request
        return self._transport

    def available(self) -> tuple[bool, str]:
        return bool(self.cfg.get("enabled", True)), "" if self.cfg.get("enabled", True) else "disabled in data/visual_policy.json"

    def search_images(self, query: str, limit: int = 10) -> list[Candidate]:
        return []

    def search_videos(self, query: str, limit: int = 10) -> list[Candidate]:
        return []

    def fetch_metadata(self, c: Candidate) -> Candidate:
        return c

    def download(self, c: Candidate, dest: Path, max_bytes: int) -> Path:
        import time

        wait = float(self.cfg.get("download_interval_seconds") or 0.0) - (time.monotonic() - getattr(self, "_last_dl", 0.0))
        if wait > 0:
            time.sleep(wait)  # politeness pacing between downloads
        self._last_dl = time.monotonic()
        status, headers, body = self.transport()(c.download_url, timeout=60.0, retries=2)
        if status != 200:
            raise ProviderUnavailable(f"HTTP {status} for {c.download_url}")
        ctype = {k.lower(): v for k, v in headers.items()}.get("content-type", "")
        if ctype and not ctype.startswith(("image/", "video/", "application/octet-stream")):
            raise ProviderUnavailable(f"not a media file ({ctype}) at {c.download_url}")
        if len(body) > max_bytes:
            raise ProviderUnavailable(f"{len(body) / 1e6:.1f} MB exceeds the {max_bytes / 1e6:.0f} MB limit")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return dest


# ---------------------------------------------------------------- Wikimedia Commons (per-file license metadata via the MediaWiki API)

def _strip_html(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def wikimedia_contact() -> str:
    """Wikimedia asks automated clients to identify themselves and throttles anonymous ones sooner. YTF_HTTP_CONTACT (set by the
    owner) wins; otherwise the service's own public https site URL, never a personal email."""
    contact = os.environ.get("YTF_HTTP_CONTACT", "").strip()
    if contact:
        return contact
    site = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return site if site.startswith("https://") else ""


class WikimediaCommonsProvider(AssetProvider):
    name = "wikimedia"
    trust = 0.8

    def _query(self, query: str, filetype: str, limit: int) -> list[Candidate]:
        params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": "6", "gsrsearch": f"{query} filetype:{filetype}",
                  "gsrlimit": str(limit), "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata|sha1", "iiurlwidth": str(self.cfg.get("thumb_width", 1920))}
        url = self.cfg.get("api", "https://commons.wikimedia.org/w/api.php") + "?" + urllib.parse.urlencode(params)
        contact = wikimedia_contact()
        if contact:
            status, _h, body = self.transport()(url, headers={"User-Agent": f"FaceFree-Visuals/1.0 ({contact})"}, timeout=30.0, retries=2)
        else:
            status, _h, body = self.transport()(url, timeout=30.0, retries=2)
        if status != 200:
            raise ProviderUnavailable(f"Wikimedia API HTTP {status}")
        return self.parse(json.loads(body.decode("utf-8")), query)

    def parse(self, data: dict[str, Any], query: str = "") -> list[Candidate]:
        out = []
        pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
        for p in pages:
            info = (p.get("imageinfo") or [{}])[0]
            mime = info.get("mime", "")
            media = "video" if mime.startswith("video/") else ("image" if mime.startswith("image/") else "")
            if not media:
                continue
            em = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (info.get("extmetadata") or {}).items()}
            lic = _strip_html(str(em.get("LicenseShortName") or em.get("License") or ""))
            comm, mod, attr = license_statuses(lic, getattr(self, "policy", None) or _policy_stub())
            attr_req = str(em.get("AttributionRequired", "")).strip().lower() == "true" or bool(attr)
            restrictions = [r for r in str(em.get("Restrictions") or "").split("|") if r]
            out.append(Candidate(
                provider=self.name, provider_asset_id=str(p.get("pageid") or p.get("title")), media_type=media,
                source_page_url=info.get("descriptionurl", ""), download_url=info.get("thumburl") if media == "image" and info.get("thumburl") else info.get("url", ""),
                title=str(p.get("title", "")).removeprefix("File:"), description=_strip_html(str(em.get("ImageDescription") or ""))[:500],
                width=int(info.get("thumbwidth") or info.get("width") or 0) if media == "image" else int(info.get("width") or 0),
                height=int(info.get("thumbheight") or info.get("height") or 0) if media == "image" else int(info.get("height") or 0),
                duration=float(info.get("duration") or 0.0), creator=_strip_html(str(em.get("Artist") or ""))[:200], license_name=lic,
                license_url=str(em.get("LicenseUrl") or ""), attribution_required=attr_req, commercial_use_status=comm, modification_status=mod,
                raw_metadata={"mime": mime, "sha1": info.get("sha1"), "original_url": info.get("url"), "usage_terms": em.get("UsageTerms"), "bytes": info.get("size"),
                              "copyrighted": em.get("Copyrighted"), "categories": em.get("Categories")},
                tags=[t for t in str(em.get("Categories") or "").split("|") if t][:12], restrictions=restrictions, query=query))
        return out

    def search_images(self, query: str, limit: int = 10) -> list[Candidate]:
        return self._query(query, "bitmap", limit)

    def search_videos(self, query: str, limit: int = 10) -> list[Candidate]:
        return self._query(query, "video", limit)


def _policy_stub() -> dict[str, Any]:
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[3]
    return json.loads((root / "data" / "visual_policy.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- stock adapter (API key required; terms must be DECLARED by the owner)

class StockProvider(AssetProvider):
    """Pexels-style adapter. The provider's terms are not assumed: unless the project owner fills
    providers.stock.license_declaration in data/visual_policy.json, every result is rights-unknown (human_review)."""
    name = "stock"
    trust = 0.85

    def key(self) -> str:
        return os.environ.get(self.cfg.get("api_key_env", "PEXELS_API_KEY"), "")

    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if not ok:
            return ok, why
        if not self.key():
            return False, f"no API key ({self.cfg.get('api_key_env', 'PEXELS_API_KEY')} not set)"
        return True, ""

    def _decl(self) -> dict[str, Any]:
        return dict(self.cfg.get("license_declaration") or {})

    def _get(self, url: str) -> dict[str, Any]:
        status, _h, body = self.transport()(url, headers={"Authorization": self.key()}, timeout=30.0, retries=2)
        if status != 200:
            raise ProviderUnavailable(f"stock API HTTP {status}")
        return json.loads(body.decode("utf-8"))

    def parse_images(self, data: dict[str, Any], query: str = "") -> list[Candidate]:
        d = self._decl()
        return [Candidate(provider=self.name, provider_asset_id=str(p.get("id")), media_type="image", source_page_url=p.get("url", ""),
                          download_url=(p.get("src") or {}).get("large2x") or (p.get("src") or {}).get("original", ""), title=p.get("alt", "") or "",
                          width=int(p.get("width") or 0), height=int(p.get("height") or 0), creator=p.get("photographer", "") or "",
                          license_name=d.get("license_name", ""), license_url=d.get("license_url", ""), attribution_required=bool(d.get("attribution_required", False)),
                          commercial_use_status=d.get("commercial_use_status", "unknown"), modification_status=d.get("modification_status", "unknown"),
                          raw_metadata={"avg_color": p.get("avg_color"), "declaration_used": bool(d)}, query=query)
                for p in data.get("photos", [])]

    def parse_videos(self, data: dict[str, Any], query: str = "") -> list[Candidate]:
        d = self._decl()
        out = []
        for v in data.get("videos", []):
            files = sorted([f for f in v.get("video_files", []) if (f.get("height") or 0) >= 720], key=lambda f: (f.get("height") or 0))
            f = files[0] if files else {}
            out.append(Candidate(provider=self.name, provider_asset_id=str(v.get("id")), media_type="video", source_page_url=v.get("url", ""),
                                 download_url=f.get("link", ""), title=(v.get("url", "").rstrip("/").split("/")[-1]).replace("-", " "), width=int(f.get("width") or 0),
                                 height=int(f.get("height") or 0), duration=float(v.get("duration") or 0), creator=(v.get("user") or {}).get("name", ""),
                                 license_name=d.get("license_name", ""), license_url=d.get("license_url", ""), attribution_required=bool(d.get("attribution_required", False)),
                                 commercial_use_status=d.get("commercial_use_status", "unknown"), modification_status=d.get("modification_status", "unknown"),
                                 raw_metadata={"declaration_used": bool(d)}, query=query))
        return out

    def search_images(self, query: str, limit: int = 10) -> list[Candidate]:
        q = urllib.parse.urlencode({"query": query, "per_page": limit, "orientation": "landscape"})
        return self.parse_images(self._get(f"https://api.pexels.com/v1/search?{q}"), query)

    def search_videos(self, query: str, limit: int = 10) -> list[Candidate]:
        q = urllib.parse.urlencode({"query": query, "per_page": limit, "orientation": "landscape"})
        return self.parse_videos(self._get(f"https://api.pexels.com/videos/search?{q}"), query)


# ---------------------------------------------------------------- local asset library (assets/library/**, JSON sidecars)

class LocalLibraryProvider(AssetProvider):
    name = "local"
    trust = 1.0

    def __init__(self, cfg: dict[str, Any] | None = None, root: Path | None = None, transport: Transport | None = None) -> None:
        super().__init__(cfg, transport)
        self.dir = (root or Path(".")) / "assets" / "library"

    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if ok and not self.dir.exists():
            return False, f"{self.dir} does not exist (create it and add media + .json sidecars)"
        return ok, why

    def items(self) -> list[Candidate]:
        out = []
        for p in sorted(self.dir.rglob("*")):
            media = MEDIA_EXT.get(p.suffix.lower())
            if not media:
                continue
            side = p.with_suffix(".json")
            meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
            w = h = 0
            if media == "image":
                try:
                    from PIL import Image

                    with Image.open(p) as im:
                        w, h = im.size
                except Exception:  # noqa: BLE001
                    continue
            tags = [str(t).lower() for t in meta.get("tags", [])] + [str(t).lower() for t in meta.get("subjects", [])] + \
                   [x for x in re.split(r"[^a-z0-9]+", (p.parent.name + " " + p.stem).lower()) if x]
            out.append(Candidate(provider=self.name, provider_asset_id=str(p.relative_to(self.dir)).replace("\\", "/"), media_type=media,
                                 source_page_url=meta.get("source", ""), download_url="", title=meta.get("title", p.stem.replace("_", " ")),
                                 description=meta.get("description", ""), width=int(meta.get("width") or w), height=int(meta.get("height") or h),
                                 duration=float(meta.get("duration") or 0), creator=meta.get("creator", ""), license_name=meta.get("license", ""),
                                 license_url=meta.get("license_url", ""), attribution_required=bool(meta.get("attribution_required", False)),
                                 commercial_use_status=meta.get("commercial_use_status", "unknown"), modification_status=meta.get("modification_status", "unknown"),
                                 raw_metadata={"sidecar": str(side) if side.exists() else None, "focus": meta.get("focus")}, origin="local",
                                 tags=sorted(set(tags)), local_path=str(p)))
        return out

    def _search(self, query: str, media: str, limit: int) -> list[Candidate]:
        qt = {w for w in re.split(r"[^a-z0-9]+", query.lower()) if len(w) > 2}
        scored = []
        for c in self.items():
            if c.media_type != media:
                continue
            words = set(c.tags) | {w for w in re.split(r"[^a-z0-9]+", (c.title + " " + c.description).lower()) if w}
            hit = len(qt & words)
            if hit:
                c.query = query
                scored.append((hit, c))
        return [c for _, c in sorted(scored, key=lambda x: -x[0])[:limit]]

    def search_images(self, query: str, limit: int = 10) -> list[Candidate]:
        return self._search(query, "image", limit)

    def search_videos(self, query: str, limit: int = 10) -> list[Candidate]:
        return self._search(query, "video", limit)

    def download(self, c: Candidate, dest: Path, max_bytes: int) -> Path:
        import shutil

        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(c.local_path, dest)
        return dest


def providers_for(root: Path, policy: dict[str, Any], *, web: bool, local: bool, pixabay: bool = False, transport: Transport | None = None) -> list[AssetProvider]:
    """Priority order: local library -> YouTube clips (opt-in) -> Pixabay -> Wikimedia (secondary) -> optional stock (Pexels, disabled)."""
    from .pixabay import PixabayProvider
    from .youtube_clips import YouTubeClipProvider

    cfg = policy["providers"]
    out: list[AssetProvider] = []
    if local:
        out.append(LocalLibraryProvider(cfg.get("local"), root=root))
    if os.environ.get("YTF_YOUTUBE_CLIPS") == "1" and "youtube" in cfg:
        out.append(YouTubeClipProvider(cfg["youtube"], transport=transport))
    if (web or pixabay) and "pixabay" in cfg:
        out.append(PixabayProvider(cfg["pixabay"], root=root, transport=transport, policy=policy))
    if web:
        out.append(WikimediaCommonsProvider(cfg.get("wikimedia"), transport=transport))
        out.append(StockProvider(cfg.get("stock"), transport=transport))
    for p in out:
        p.policy = policy
    return out