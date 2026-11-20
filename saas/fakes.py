"""Fake providers for TEST mode and the clearly-labelled development MOCK mode. They never touch the network."""

from __future__ import annotations

from typing import Any


class FakeStripe:
    def __init__(self, *, unique_ids: bool = False) -> None:
        self.unique_ids = unique_ids
        self.customers: list[dict[str, Any]] = []
        self.checkouts: list[dict[str, Any]] = []
        self.portals: list[dict[str, Any]] = []
        self.configurations: list[list[str]] = []
        self.subscription_prices: dict[str, str] = {}   # subscription id -> current price (plan changes)
        self.cancel_at_period_end: dict[str, bool] = {}   # subscription id -> last renewal switch sent
        self.canceled_now: list[str] = []
        self.fail_cancel = False

    def create_customer(self, *, email: str, workspace_id: str) -> str:
        import uuid

        # deterministic for tests; unique across processes/restarts for long-running staging (a counter collided after a restart)
        cid = f"cus_test_{uuid.uuid4().hex[:14]}" if self.unique_ids else f"cus_test_{len(self.customers) + 1:04d}"
        self.customers.append({"id": cid, "email": email, "workspace_id": workspace_id})
        return cid

    def create_checkout_session(self, *, customer_id: str, price_id: str, workspace_id: str, success_url: str, cancel_url: str,
                                metadata: dict[str, str] | None = None) -> str:
        sid = f"cs_test_{len(self.checkouts) + 1:04d}"
        self.checkouts.append({"id": sid, "customer": customer_id, "price": price_id, "workspace_id": workspace_id, "metadata": dict(metadata or {}),
                               "success_url": success_url})
        return f"https://checkout.stripe.test/c/{sid}"

    def create_payment_checkout_session(self, *, customer_id: str, price_id: str, workspace_id: str, success_url: str, cancel_url: str,
                                        metadata: dict[str, str]) -> str:
        sid = f"cs_test_{len(self.checkouts) + 1:04d}"
        self.checkouts.append({"id": sid, "mode": "payment", "customer": customer_id, "price": price_id, "workspace_id": workspace_id,
                               "metadata": dict(metadata), "success_url": success_url})
        return f"https://checkout.stripe.test/c/{sid}"

    def create_portal_session(self, *, customer_id: str, return_url: str, configuration: str | None = None, flow_data: dict[str, Any] | None = None) -> str:
        self.portals.append({"customer": customer_id, "return_url": return_url, "configuration": configuration, "flow_data": flow_data})
        return f"https://billing.stripe.test/p/{customer_id}" + ("/confirm" if flow_data else "")

    def set_cancel_at_period_end(self, subscription_id: str, cancel: bool) -> None:
        if self.fail_cancel:
            raise RuntimeError("fake Stripe outage")
        self.cancel_at_period_end[subscription_id] = cancel

    def cancel_subscription_now(self, subscription_id: str) -> None:
        if self.fail_cancel:
            raise RuntimeError("fake Stripe outage")
        self.canceled_now.append(subscription_id)

    def subscription_item(self, subscription_id: str) -> tuple[str, str]:
        return f"si_{subscription_id}", self.subscription_prices.get(subscription_id, "")

    def create_plan_change_configuration(self, price_ids: list[str]) -> str:
        self.configurations.append(list(price_ids))
        return f"bpc_test_{len(self.configurations):04d}"


class FakeGoogle:
    """Simulates Google OAuth + YouTube for one or more fake channels keyed by authorization code."""

    def __init__(self) -> None:
        self.codes: dict[str, dict[str, Any]] = {}       # code -> {"refresh": ..., "channels": [...], "scope": ...}
        self.refresh_tokens: dict[str, dict[str, Any]] = {}
        self.revoked: set[str] = set()
        self.uploads: list[dict[str, Any]] = []
        self.analytics_rows: list[list[Any]] = []
        self.upload_error: Exception | None = None
        self.upload_lands_anyway = False          # with upload_error: simulate "uploaded, but the response was lost"
        self.thumbnail_error: Exception | None = None
        self.thumbnails: dict[str, str] = {}
        self.video_rows: list[list[Any]] = []
        self.clock: Any = None
        self.calls: list[str] = []

    def add_authorization(self, code: str, *, refresh_token: str, channels: list[dict[str, Any]], scope: str | None = None) -> None:
        from .youtube import SCOPES

        self.codes[code] = {"refresh": refresh_token, "channels": channels, "scope": scope or " ".join(SCOPES)}
        self.refresh_tokens[refresh_token] = {"channels": channels}

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
        self.calls.append("exchange")
        if code not in self.codes or not code_verifier:
            from fastapi import HTTPException

            raise HTTPException(status_code=400, detail="Google did not accept the authorization. Try connecting again.")
        auth = self.codes.pop(code)   # codes are single use
        return {"access_token": f"access-for-{auth['refresh']}", "refresh_token": auth["refresh"], "scope": auth["scope"], "expires_in": 3600}

    def refresh(self, *, refresh_token: str) -> dict[str, Any]:
        from .youtube import TokenRevoked

        self.calls.append("refresh")
        if refresh_token in self.revoked or refresh_token not in self.refresh_tokens:
            raise TokenRevoked()
        return {"access_token": f"access-for-{refresh_token}", "expires_in": 3600}

    def revoke(self, *, token: str) -> None:
        self.revoked.add(token)

    def my_channels(self, *, access_token: str) -> list[dict[str, Any]]:
        self.calls.append("channels")
        refresh = access_token.removeprefix("access-for-")
        return list((self.refresh_tokens.get(refresh) or {}).get("channels") or [])

    def analytics_daily(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        self.calls.append("analytics")
        headers = [{"name": n} for n in ("day", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes", "comments",
                                         "subscribersGained", "subscribersLost")]
        return {"columnHeaders": headers, "rows": self.analytics_rows}

    def analytics_by_video(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        self.calls.append("analytics_video")
        headers = [{"name": n} for n in ("video", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage",
                                         "subscribersGained", "subscribersLost")]
        return {"columnHeaders": headers, "rows": self.video_rows}

    def _channel_for(self, access_token: str) -> str | None:
        chans = self.my_channels(access_token=access_token)
        self.calls.pop()
        return chans[0]["id"] if chans else None

    def upload_video(self, *, access_token: str, path: str, metadata: dict[str, Any], progress: Any = None) -> str:
        from .youtube import video_resource

        self.calls.append("upload")
        body = video_resource(metadata)
        if self.upload_error:
            if self.upload_lands_anyway:   # the upload reached YouTube but the confirmation was lost
                self._store(access_token, body)
            raise self.upload_error
        return self._store(access_token, body)

    def _store(self, access_token: str, body: dict[str, Any]) -> str:
        vid = f"fakeVid{len(self.uploads) + 1:04d}"
        self.uploads.append({"access": access_token, "metadata": body, "id": vid, "channelId": self._channel_for(access_token),
                             "publishedAt": self.now_iso()})
        return vid

    def now_iso(self) -> str:
        from datetime import datetime, timezone

        return (self.clock() if self.clock else datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def set_thumbnail(self, *, access_token: str, video_id: str, path: str, content_type: str) -> None:
        self.calls.append("thumbnail")
        if self.thumbnail_error:
            raise self.thumbnail_error
        self.thumbnails[video_id] = content_type

    def video_status(self, *, access_token: str, video_id: str) -> dict[str, Any] | None:
        self.calls.append("video_status")
        up = next((u for u in self.uploads if u["id"] == video_id), None)
        if up is None:
            return None
        st = up["metadata"]["status"]
        return {"id": video_id, "channelId": up["channelId"], "title": up["metadata"]["snippet"]["title"], "publishedAt": up["publishedAt"],
                "privacyStatus": st["privacyStatus"], "publishAt": st.get("publishAt"), "uploadStatus": "uploaded", "processingStatus": "succeeded",
                "madeForKids": st["selfDeclaredMadeForKids"], "containsSyntheticMedia": st["containsSyntheticMedia"]}

    def recent_uploads(self, *, access_token: str, max_results: int = 25) -> list[dict[str, Any]]:
        self.calls.append("recent_uploads")
        ch = self._channel_for(access_token)
        out = [{"videoId": u["id"], "title": u["metadata"]["snippet"]["title"], "publishedAt": u["publishedAt"], "channelId": u["channelId"],
                "privacyStatus": u["metadata"]["status"]["privacyStatus"]} for u in reversed(self.uploads) if u["channelId"] == ch]
        return out[:max_results]


class MockYouTube:
    """Clearly-labelled MOCK YOUTUBE for staging and development (YOUTUBE_MODE=mock). Stateless tokens + uploads kept in the platform
    database, so separate web / worker / scheduler processes agree. Never touches the network.

    Consent: /api/oauth/youtube/mock-consent issues an authorization code naming a fake channel (the channel id is derived from the
    workspace so two workspaces never share one). Failure injection for staging drills: a title containing [mock-ambiguous] uploads
    but loses the confirmation; [mock-reject] is refused before any byte."""

    PREFIX = "mock1"

    def __init__(self, db: Any = None, clock: Any = None):
        self.db, self.clock = db, clock

    # tokens: mock1.<channel_id>.<b64 title>.<nonce>  (refresh) / access-mock1... (access)
    @staticmethod
    def make_code(channel_id: str, title: str) -> str:
        import base64
        import secrets

        t = base64.urlsafe_b64encode(title.encode()[:80]).decode().rstrip("=")
        return f"mock1.{channel_id}.{t}.{secrets.token_hex(6)}"

    @staticmethod
    def _parse(token: str) -> tuple[str, str] | None:
        import base64

        token = token.removeprefix("access-")
        parts = token.split(".")
        if len(parts) != 4 or parts[0] != "mock1":
            return None
        title = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4)).decode(errors="replace")
        return parts[1], title

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
        from fastapi import HTTPException

        from .youtube import SCOPES

        if not code_verifier or self._parse(code) is None:
            raise HTTPException(status_code=400, detail="Google did not accept the authorization. Try connecting again.")
        return {"access_token": f"access-{code}", "refresh_token": code, "scope": " ".join(SCOPES), "expires_in": 3600}

    def refresh(self, *, refresh_token: str) -> dict[str, Any]:
        from .youtube import TokenRevoked

        if self._parse(refresh_token) is None or self._get(f"mock_youtube:revoked:{refresh_token[-12:]}"):
            raise TokenRevoked()
        return {"access_token": f"access-{refresh_token}", "expires_in": 3600}

    def revoke(self, *, token: str) -> None:
        self._set(f"mock_youtube:revoked:{token[-12:]}", True)

    def my_channels(self, *, access_token: str) -> list[dict[str, Any]]:
        parsed = self._parse(access_token)
        return [{"id": parsed[0], "title": parsed[1], "handle": None, "thumbnail": None}] if parsed else []

    def analytics_daily(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        from datetime import date, timedelta

        ch = (self._parse(access_token) or ("", ""))[0]
        seed = sum(ord(c) for c in ch) % 50
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
        rows, d = [], d0
        while d <= d1:
            k = (d - d0).days
            views = 40 + seed + 3 * k
            rows.append([d.isoformat(), views, round(views * 2.1, 1), 126, 41.5, views // 20, views // 50, 1 + k % 3, k % 2])
            d += timedelta(days=1)
        headers = [{"name": n} for n in ("day", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes",
                                         "comments", "subscribersGained", "subscribersLost")]
        return {"columnHeaders": headers, "rows": rows}

    def analytics_by_video(self, *, access_token: str, start: str, end: str) -> dict[str, Any]:
        ch = (self._parse(access_token) or ("", ""))[0]
        ups = [u for u in self._get(f"mock_youtube:uploads:{ch}") or []]
        headers = [{"name": n} for n in ("video", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage",
                                         "subscribersGained", "subscribersLost")]
        return {"columnHeaders": headers, "rows": [[u["videoId"], 120 + i * 7, 260.5 + i, 130, 44.0, 2, 0] for i, u in enumerate(ups)]}

    def upload_video(self, *, access_token: str, path: str, metadata: dict[str, Any], progress: Any = None) -> str:
        import hashlib
        import os

        from .youtube import UploadAmbiguous, UploadRejected, video_resource

        body = video_resource(metadata)
        title = body["snippet"]["title"]
        if "[mock-reject]" in title:
            raise UploadRejected("mock: refused before upload")
        ch = (self._parse(access_token) or ("", ""))[0]
        vid = "mock" + hashlib.sha256(f"{ch}:{title}:{os.path.getsize(path)}:{self._now()}".encode()).hexdigest()[:7]
        ups = self._get(f"mock_youtube:uploads:{ch}") or []
        ups.insert(0, {"videoId": vid, "title": title, "publishedAt": self._now(), "privacyStatus": body["status"]["privacyStatus"],
                       "publishAt": body["status"].get("publishAt"), "madeForKids": body["status"]["selfDeclaredMadeForKids"],
                       "containsSyntheticMedia": body["status"]["containsSyntheticMedia"], "channelId": ch})
        self._set(f"mock_youtube:uploads:{ch}", ups[:50])
        if "[mock-ambiguous]" in title:
            raise UploadAmbiguous("mock: upload stored but the confirmation was lost")
        return vid

    def set_thumbnail(self, *, access_token: str, video_id: str, path: str, content_type: str) -> None:
        return None

    def video_status(self, *, access_token: str, video_id: str) -> dict[str, Any] | None:
        for key_ch in [(self._parse(access_token) or ("", ""))[0]]:
            for u in self._get(f"mock_youtube:uploads:{key_ch}") or []:
                if u["videoId"] == video_id:
                    return {"id": video_id, "channelId": u["channelId"], "title": u["title"], "publishedAt": u["publishedAt"],
                            "privacyStatus": u["privacyStatus"], "publishAt": u.get("publishAt"), "uploadStatus": "uploaded",
                            "processingStatus": "succeeded", "madeForKids": u["madeForKids"], "containsSyntheticMedia": u["containsSyntheticMedia"]}
        return None

    def recent_uploads(self, *, access_token: str, max_results: int = 25) -> list[dict[str, Any]]:
        ch = (self._parse(access_token) or ("", ""))[0]
        return [{k: u[k] for k in ("videoId", "title", "publishedAt", "channelId", "privacyStatus")} for u in (self._get(f"mock_youtube:uploads:{ch}") or [])][:max_results]

    # ---- storage in platform_settings (mock only)
    def _now(self) -> str:
        from datetime import datetime, timezone

        return (self.clock() if self.clock else datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _get(self, key: str) -> Any:
        if self.db is None:
            return None
        from .models import PlatformSetting

        with self.db.session() as s:
            row = s.get(PlatformSetting, key[:80])
            return None if row is None else row.value

    def _set(self, key: str, value: Any) -> None:
        if self.db is None:
            return
        from datetime import datetime, timezone

        from .models import PlatformSetting

        with self.db.session() as s:
            row = s.get(PlatformSetting, key[:80])
            if row is None:
                s.add(PlatformSetting(key=key[:80], value=value, updated_at=datetime.now(timezone.utc)))
            else:
                row.value, row.updated_at = value, datetime.now(timezone.utc)
