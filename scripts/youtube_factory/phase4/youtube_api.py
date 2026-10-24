"""YouTube Data API v3 access for topic discovery: response cache, batching and quota accounting.

Key handling: the API key is sent only in the X-Goog-Api-Key request header. It never appears in a
URL, a cache key, a cache file, a log line or an exception message (messages are also redacted).

Quota (Google's published costs): search.list = 100 units per call; videos.list and channels.list =
1 unit per call for up to 50 ids. The default project quota is 10,000 units per day.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("ytf.discovery.api")
API = "https://www.googleapis.com/youtube/v3"
QUOTA_COST = {"search": 100, "videos": 1, "channels": 1}
DAILY_DEFAULT_QUOTA = 10_000
BATCH = 50
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "dailyLimitExceededUnreg"}
RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}

Transport = Callable[[str, dict[str, Any]], dict[str, Any]]


class YouTubeApiError(RuntimeError):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(f"YouTube API error {status} ({reason}): {message}")
        self.status, self.reason = status, reason


class QuotaExceeded(YouTubeApiError):
    """Daily quota is used up. Discovery stops calling the API and works from cache."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


def http_transport(api_key: str, timeout: float = 30.0, retries: int = 2) -> Transport:
    if not api_key:
        raise YouTubeApiError(0, "noKey", "YOUTUBE_API_KEY is not set")

    def call(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{API}/{endpoint}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"X-Goog-Api-Key": api_key, "Accept": "application/json", "User-Agent": "YouTubeFactory-TopicDiscovery/1.0"})
        last: YouTubeApiError | None = None
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                reason, message = parse_error(exc.read())
                message = _redact(message, api_key)
                if reason in QUOTA_REASONS:
                    raise QuotaExceeded(exc.code, reason, message) from None
                last = YouTubeApiError(exc.code, reason, message)
                if reason not in RATE_REASONS and exc.code < 500:
                    raise last from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last = YouTubeApiError(0, "network", _redact(str(exc), api_key))
            if attempt < retries:
                time.sleep(2.0 * (2**attempt))
        assert last is not None
        raise last

    return call


def parse_error(body: bytes) -> tuple[str, str]:
    try:
        err = json.loads(body.decode("utf-8", "replace")).get("error", {})
        reasons = [e.get("reason", "") for e in err.get("errors", [])]
        return (reasons[0] if reasons else str(err.get("status", "unknown"))), str(err.get("message", ""))[:300]
    except (ValueError, AttributeError):
        return "unknown", body[:200].decode("utf-8", "replace")


class ResponseCache:
    """JSON file of {key: {"fetched_at": iso8601, "data": ...}} with per-entry expiry."""

    def __init__(self, path: Path, max_age_hours: float, now: Callable[[], datetime] = utcnow):
        self.path, self.max_age, self.now = path, timedelta(hours=max_age_hours), now
        self.entries: dict[str, Any] = {}
        if path.exists():
            try:
                self.entries = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                log.warning("cache %s unreadable; starting empty", path.name)
        self.hits = self.misses = self.expired = 0
        self.dirty = False

    def fresh(self, key: str) -> bool:
        entry = self.entries.get(key)
        if not entry:
            return False
        return self.now() - datetime.fromisoformat(entry["fetched_at"]) <= self.max_age

    def get(self, key: str, *, force: bool = False) -> Any | None:
        entry = self.entries.get(key)
        if entry is None:
            self.misses += 1
            return None
        if force or not self.fresh(key):
            self.expired += 1
            return None
        self.hits += 1
        return entry["data"]

    def stale(self, key: str) -> Any | None:
        """Expired data, used only as a fallback when the quota is exhausted (labeled in the run record)."""
        entry = self.entries.get(key)
        return entry["data"] if entry else None

    def fetched_at(self, key: str) -> str | None:
        entry = self.entries.get(key)
        return entry["fetched_at"] if entry else None

    def put(self, key: str, data: Any) -> None:
        self.entries[key] = {"fetched_at": self.now().isoformat(timespec="seconds"), "data": data}
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.entries, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)
        self.dirty = False

    def stats(self) -> dict[str, int]:
        return {"hits": self.hits, "misses": self.misses, "expired": self.expired, "entries": len(self.entries)}


def search_params(query: str, max_results: int = 50) -> dict[str, Any]:
    return {"part": "snippet", "q": query, "type": "video", "maxResults": max_results, "relevanceLanguage": "en", "regionCode": "US", "order": "relevance"}


def search_key(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode("utf-8")).hexdigest()[:32]


class DiscoveryClient:
    """Cached, batched, quota-counted access. `refresh=True` bypasses fresh cache entries."""

    def __init__(self, transport: Transport | None, cache_dir: Path, *, search_max_age_hours: float = 168, details_max_age_hours: float = 48,
                 refresh: bool = False, now: Callable[[], datetime] = utcnow):
        self.transport = transport
        self.refresh = refresh
        self.search_cache = ResponseCache(cache_dir / "search.json", search_max_age_hours, now)
        self.video_cache = ResponseCache(cache_dir / "videos.json", details_max_age_hours, now)
        self.channel_cache = ResponseCache(cache_dir / "channels.json", details_max_age_hours, now)
        self.calls = {"search": 0, "videos": 0, "channels": 0}
        self.units = 0
        self.quota_exceeded: str | None = None
        self.errors: list[str] = []
        self.stale_used = {"search": 0, "videos": 0, "channels": 0}

    # ------------------------------------------------------------ low level
    def _call(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.quota_exceeded:
            raise QuotaExceeded(403, "quotaExceeded", "quota already exhausted earlier in this run")
        if self.transport is None:
            raise YouTubeApiError(0, "offline", "no API transport (cache-only run)")
        self.calls[endpoint] += 1
        self.units += QUOTA_COST[endpoint]  # Google charges the call even when it fails
        try:
            return self.transport(endpoint, params)
        except QuotaExceeded as exc:
            self.quota_exceeded = str(exc)
            raise

    # ------------------------------------------------------------ endpoints
    def search(self, query: str, max_results: int = 50) -> dict[str, Any]:
        params = search_params(query, max_results)
        key = search_key(params)
        cached = self.search_cache.get(key, force=self.refresh)
        if cached is not None:
            return {**cached, "from_cache": True, "fetched_at": self.search_cache.fetched_at(key)}
        try:
            raw = self._call("search", params)
        except YouTubeApiError:
            stale = self.search_cache.stale(key)
            if stale is not None and self.quota_exceeded:
                self.stale_used["search"] += 1
                return {**stale, "from_cache": True, "stale": True, "fetched_at": self.search_cache.fetched_at(key)}
            raise
        items = [
            {"video_id": it["id"]["videoId"], "title": it.get("snippet", {}).get("title", ""), "channel_id": it.get("snippet", {}).get("channelId", "")}
            for it in raw.get("items", []) if it.get("id", {}).get("videoId")
        ]
        data = {"query": query, "params": params, "total_results_reported": raw.get("pageInfo", {}).get("totalResults"), "items": items}
        self.search_cache.put(key, data)
        return {**data, "from_cache": False, "fetched_at": self.search_cache.fetched_at(key)}

    def _details(self, endpoint: str, cache: ResponseCache, ids: list[str], part: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        need: list[str] = []
        for i in dict.fromkeys(ids):
            cached = cache.get(i, force=self.refresh)
            if cached is not None:
                out[i] = cached
            else:
                need.append(i)
        for start in range(0, len(need), BATCH):
            chunk = need[start:start + BATCH]
            try:
                raw = self._call(endpoint, {"part": part, "id": ",".join(chunk), "maxResults": BATCH})
            except YouTubeApiError as exc:
                self.errors.append(f"{endpoint}: {exc}")
                for i in chunk:  # fall back to expired data if we have it
                    stale = cache.stale(i)
                    if stale is not None:
                        out[i] = stale
                        self.stale_used[endpoint] += 1
                if isinstance(exc, QuotaExceeded):
                    for i in need[start + BATCH:]:
                        stale = cache.stale(i)
                        if stale is not None:
                            out[i] = stale
                            self.stale_used[endpoint] += 1
                    break
                continue
            for item in raw.get("items", []):
                cache.put(item["id"], item)
                out[item["id"]] = item
        return out

    def videos(self, ids: list[str]) -> dict[str, Any]:
        return self._details("videos", self.video_cache, ids, "snippet,statistics,contentDetails")

    def channels(self, ids: list[str]) -> dict[str, Any]:
        return self._details("channels", self.channel_cache, ids, "snippet,statistics")

    # ------------------------------------------------------------ planning / bookkeeping
    def estimate(self, queries: list[str], max_results: int = 50) -> dict[str, Any]:
        """Quota estimate before any call. Upper bound assumes every uncached search returns new videos and channels."""
        uncached = [q for q in queries if self.refresh or not self.search_cache.fresh(search_key(search_params(q, max_results)))]
        searches = len(uncached)
        detail_calls_high = 2 * math.ceil(searches * max_results / BATCH)
        # cached searches whose video details expired also need refetching
        expired_ids = 0
        for q in queries:
            entry = self.search_cache.stale(search_key(search_params(q, max_results)))
            if entry and q not in uncached:
                expired_ids += sum(1 for it in entry["items"] if self.refresh or not self.video_cache.fresh(it["video_id"]))
        detail_calls_high += 2 * math.ceil(expired_ids / BATCH)
        return {
            "queries": len(queries),
            "searches_needed": searches,
            "searches_from_cache": len(queries) - searches,
            "units_low": searches * QUOTA_COST["search"] + (1 if searches or expired_ids else 0),
            "units_high": searches * QUOTA_COST["search"] + detail_calls_high,
            "daily_default_quota": DAILY_DEFAULT_QUOTA,
        }

    def save(self) -> None:
        for cache in (self.search_cache, self.video_cache, self.channel_cache):
            cache.save()

    def ledger(self) -> dict[str, Any]:
        return {
            "units_used": self.units,
            "calls": dict(self.calls),
            "cache": {"search": self.search_cache.stats(), "videos": self.video_cache.stats(), "channels": self.channel_cache.stats()},
            "stale_cache_used": dict(self.stale_used),
            "quota_exceeded": self.quota_exceeded,
            "errors": self.errors[:20],
        }
