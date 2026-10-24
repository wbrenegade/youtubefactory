"""Pixabay provider (Phase 10.2): the primary web source for real images and video.

Operating rules (all limits in data/visual_policy.json providers.pixabay):
  - the API key comes from PIXABAY_API_KEY (environment or .env) and is never logged, cached, persisted or printed: every error
    message is redacted, cache keys and stored metadata never contain it, and requests are made with retries=0 (no retry logging);
  - rate limit tracked from X-RateLimit-* headers (default ~100 requests / 60 s), paced, with a small reserve; HTTP 429 puts the
    provider into a cooldown (shared state file) instead of failing the run; no attempt is made to bypass limits;
  - search responses are cached (by search.py) and reused for 24 hours; identical searches never consume requests;
  - only the selected candidates are downloaded (no mass downloads); videos use a ~1080p variant, never 4K by default.
Rights come from the dated provider-policy snapshot recorded by the owner; every asset still starts as pending human visual review.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Candidate, now
from .providers import AssetProvider, ProviderUnavailable


class PixabayCooldown(ProviderUnavailable):
    pass


def _env_key(root: Path | None, name: str) -> str:
    val = os.environ.get(name, "")
    if not val and root is not None and (root / ".env").exists():
        from ..phase3.config import load_dotenv

        val = load_dotenv(root / ".env").get(name, "")
    return val.strip()


def _slug_title(page_url: str) -> str:
    m = re.search(r"/(?:photos|videos|illustrations|vectors)/([^/]+?)-\d+/?$", page_url or "")
    return m.group(1).replace("-", " ") if m else ""


class PixabayProvider(AssetProvider):
    name = "pixabay"
    trust = 0.9

    def __init__(self, cfg: dict[str, Any] | None = None, *, root: Path | None = None, transport: Any = None, policy: dict[str, Any] | None = None,
                 state_path: Path | None = None) -> None:
        super().__init__(cfg, transport)
        self.root = root
        self.policy = policy or {}
        self.state_path = state_path or ((root or Path(".")) / "data" / "visual_cache" / "pixabay_rate_state.json")
        self.malformed = 0

    # ---- key / availability / rate state
    def key(self) -> str:
        return _env_key(self.root, self.cfg.get("api_key_env", "PIXABAY_API_KEY"))

    def _redact(self, text: str) -> str:
        k = self.key()
        text = str(text)
        if k:
            text = text.replace(k, "***")
        return re.sub(r"([?&]key=)[^&\s]+", r"\1***", text)

    def state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _save_state(self, st: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(st, indent=2), encoding="utf-8")

    def available(self) -> tuple[bool, str]:
        if not self.cfg.get("enabled", True):
            return False, "disabled in data/visual_policy.json"
        if not self.key():
            return False, f"no API key ({self.cfg.get('api_key_env', 'PIXABAY_API_KEY')} not set)"
        cd = float(self.state().get("cooldown_until") or 0)
        if cd > time.time():
            return False, f"rate-limit cooldown for {int(cd - time.time())} more second(s)"
        return True, ""

    def rate_summary(self) -> dict[str, Any]:
        st = self.state()
        cd = float(st.get("cooldown_until") or 0)
        return {"limit": st.get("limit"), "remaining": st.get("remaining"), "reset_at": st.get("reset_at"),
                "cooldown_seconds_left": max(0, int(cd - time.time())), "updated_at": st.get("updated_at")}

    def _request(self, base: str, params: dict[str, Any]) -> dict[str, Any]:
        rl = self.cfg.get("rate_limit", {})
        st = self.state()
        nowt = time.time()
        if float(st.get("cooldown_until") or 0) > nowt:
            raise PixabayCooldown(f"rate-limit cooldown ({int(float(st['cooldown_until']) - nowt)} s left)")
        remaining, reset_at = st.get("remaining"), float(st.get("reset_at") or 0)
        if remaining is not None and int(remaining) <= int(rl.get("reserve", 5)) and reset_at > nowt:
            wait = reset_at - nowt
            if wait > float(rl.get("window_seconds", 60)):
                raise PixabayCooldown(f"rate limit nearly used ({remaining} left); resets in {int(wait)} s")
            time.sleep(wait)  # wait for the window to reset; never bypass
        interval = float(rl.get("window_seconds", 60)) / max(1, int(rl.get("requests", 100)))
        gap = interval - (time.time() - float(st.get("last_request") or 0))
        if gap > 0:
            time.sleep(gap)
        url = base + "?" + urllib.parse.urlencode({"key": self.key(), **params})
        st["last_request"] = time.time()
        try:
            status, headers, body = self.transport()(url, timeout=30.0, retries=0)
        except Exception as exc:  # noqa: BLE001
            msg = self._redact(str(exc))
            if "429" in msg:
                st["cooldown_until"] = time.time() + float(rl.get("cooldown_seconds_on_429", 120))
                st["updated_at"] = now()
                self._save_state(st)
                raise PixabayCooldown(f"HTTP 429 from Pixabay; cooling down {int(float(rl.get('cooldown_seconds_on_429', 120)))} s") from None
            self._save_state(st)
            raise ProviderUnavailable(f"Pixabay request failed: {msg[:200]}") from None
        h = {k.lower(): v for k, v in (headers or {}).items()}
        if "x-ratelimit-remaining" in h:
            st.update(limit=int(h.get("x-ratelimit-limit", rl.get("requests", 100))), remaining=int(h["x-ratelimit-remaining"]),
                      reset_at=time.time() + float(h.get("x-ratelimit-reset", rl.get("window_seconds", 60))))
        st["updated_at"] = now()
        if status == 429:
            st["cooldown_until"] = time.time() + float(h.get("retry-after") or rl.get("cooldown_seconds_on_429", 120))
            self._save_state(st)
            raise PixabayCooldown("HTTP 429 from Pixabay; cooling down")
        self._save_state(st)
        if status != 200:
            raise ProviderUnavailable(f"Pixabay HTTP {status}")
        try:
            data = json.loads(body.decode("utf-8"))
        except ValueError:
            raise ProviderUnavailable("Pixabay returned malformed JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("hits", []), list):
            raise ProviderUnavailable("Pixabay response has no hits list")
        return data

    # ---- license snapshot
    def snapshot(self) -> dict[str, Any]:
        sid = self.cfg.get("policy_snapshot_id", "")
        return dict((self.policy.get("provider_policies") or {}).get(sid) or {}, id=sid)

    def _base(self, hit: dict[str, Any], media: str, query: str) -> dict[str, Any]:
        snap = self.snapshot()
        user, uid = hit.get("user", ""), hit.get("user_id")
        tags = [t.strip().lower() for t in str(hit.get("tags", "")).split(",") if t.strip()]
        title = _slug_title(hit["pageURL"])
        if title in ("", "id"):  # Pixabay video pages are /videos/id-<n>/: the slug says nothing; describe the asset by its tags
            title = ", ".join(tags[:6])
        return dict(provider=self.name, provider_asset_id=str(hit["id"]), media_type=media, source_page_url=hit["pageURL"],
                    title=title, tags=tags,
                    creator=user or "", license_name=snap.get("license_name", ""), license_url=snap.get("license_url", ""),
                    attribution_required=bool(snap.get("attribution_required", False)), commercial_use_status=snap.get("commercial_use_status", "unknown"),
                    modification_status=snap.get("modification_status", "unknown"), query=query, retrieved_at=now())

    def _meta(self, hit: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
        user, uid = hit.get("user", ""), hit.get("user_id")
        safe = {k: v for k, v in hit.items() if k not in ("userImageURL",)}
        return {"pixabay": safe, "contributor_profile_url": f"https://pixabay.com/users/{user}-{uid}/" if user and uid else "",
                "policy_snapshot": self.cfg.get("policy_snapshot_id", ""), **extra}

    # ---- parsing
    def parse_images(self, data: dict[str, Any], query: str = "") -> list[Candidate]:
        out = []
        for hit in data.get("hits", []):
            try:
                if not (hit.get("id") and hit.get("pageURL") and (hit.get("largeImageURL") or hit.get("fullHDURL"))):
                    raise KeyError("missing id/pageURL/image URL")
                ow, oh = int(hit.get("imageWidth") or 0), int(hit.get("imageHeight") or 0)
                url, cap = (hit["fullHDURL"], 1920) if hit.get("fullHDURL") else (hit["largeImageURL"], 1280)
                scale = min(1.0, cap / max(1, max(ow, oh))) if ow and oh else 1.0
                w, h = int(ow * scale), int(oh * scale)
                out.append(Candidate(**self._base(hit, "image", query), download_url=url, width=w, height=h,
                                     raw_metadata=self._meta(hit, {"original_size": [ow, oh], "variant": "fullHD" if hit.get("fullHDURL") else "large",
                                                                    "below_preferred_width": w < int(self.cfg.get("image_preferred_min_width", 1600))})))
            except (KeyError, TypeError, ValueError):
                self.malformed += 1
        return out

    def choose_variant(self, videos: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        vc = self.cfg.get("video", {})
        target, max_h, max_b = int(vc.get("target_height", 1080)), int(vc.get("max_height", 1080)), float(vc.get("max_mb", 60)) * 1e6
        ok = [(n, v) for n, v in (videos or {}).items() if isinstance(v, dict) and v.get("url") and int(v.get("height") or 0) > 0
              and int(v["height"]) <= max_h and (not v.get("size") or float(v["size"]) <= max_b)]
        if not ok:
            return None
        return sorted(ok, key=lambda nv: (abs(int(nv[1]["height"]) - target), float(nv[1].get("size") or 0)))[0]

    def parse_videos(self, data: dict[str, Any], query: str = "") -> list[Candidate]:
        out = []
        for hit in data.get("hits", []):
            try:
                if not (hit.get("id") and hit.get("pageURL") and isinstance(hit.get("videos"), dict)):
                    raise KeyError("missing id/pageURL/videos")
                pick = self.choose_variant(hit["videos"])
                variants = {n: {k: v.get(k) for k in ("width", "height", "size")} for n, v in hit["videos"].items() if isinstance(v, dict)}
                if pick is None:
                    self.malformed += 0  # valid but unusable: no variant at or below the max height/size
                    continue
                name, v = pick
                out.append(Candidate(**self._base(hit, "video", query), download_url=v["url"], width=int(v.get("width") or 0), height=int(v["height"]),
                                     duration=float(hit.get("duration") or 0),
                                     raw_metadata=self._meta(hit, {"variants": variants, "selected_variant": name, "bytes": int(v.get("size") or 0),
                                                                    "original_duration": float(hit.get("duration") or 0)})))
            except (KeyError, TypeError, ValueError):
                self.malformed += 1
        return out

    def _search(self, query: str, media: str, limit: int) -> list[Candidate]:
        per = max(3, min(200, int(self.cfg.get("per_page", 20))))
        params = {"q": query[:100], "per_page": per, "safesearch": "true" if self.cfg.get("safesearch", True) else "false", "lang": self.cfg.get("lang", "en")}
        params.update(self.cfg.get("video_params" if media == "video" else "image_params", {}))
        base = self.cfg["video_api"] if media == "video" else self.cfg["image_api"]
        out: list[Candidate] = []
        for page in range(1, int(self.cfg.get("pages_per_query", 1)) + 1):
            data = self._request(base, {**params, "page": page})
            out += self.parse_videos(data, query) if media == "video" else self.parse_images(data, query)
            if page * per >= int(data.get("totalHits") or 0) or not data.get("hits"):
                break
        return out[: max(limit, per)]

    def search_images(self, query: str, limit: int = 20) -> list[Candidate]:
        return self._search(query, "image", limit)

    def search_videos(self, query: str, limit: int = 20) -> list[Candidate]:
        return self._search(query, "video", limit)

    def download(self, c: Candidate, dest: Path, max_bytes: int) -> Path:
        try:
            return super().download(c, dest, max_bytes)
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(self._redact(str(exc))[:200]) from None


def cache_age_ok(path: Path, max_age_hours: float | None) -> bool:
    if not path.exists():
        return False
    if not max_age_hours:
        return True
    return (time.time() - path.stat().st_mtime) < float(max_age_hours) * 3600


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
