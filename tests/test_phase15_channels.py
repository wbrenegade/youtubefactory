"""Phase 15: create / connect YouTube channels.

All Google/YouTube interaction is mocked through ui.backend.channels FLOW_FACTORY / CHANNEL_LISTER / IMAGE_PROVIDER_FACTORY.
Every test uses a temporary factory root; no real channel, token, profile or Google call is touched.
"""

from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

import ui.backend.app as backend
import ui.backend.channels as CH
from scripts.youtube_factory.core.profiles import load_profile, validate_all
from scripts.youtube_factory.core.publishing import build_upload_config, credentials_registry, publish_blockers
from tests.test_phase14_creator_analytics import CH as BYRI, FakeYouTube, _factory, _vid
from ui.backend import analytics as A

ORIGIN = {"Origin": "http://127.0.0.1:8765"}
NEW1 = "UCnewChannelAAAAAAAAAAAA"
NEW2 = "UCnewChannelBBBBBBBBBBBB"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"fake-png-body").decode()


class FakeCreds:
    scopes = CH.UPLOAD_SCOPES

    def to_json(self) -> str:
        return json.dumps({"token": "NEW-SECRET-TOKEN", "refresh_token": "NEW-REFRESH-SECRET", "client_secret": "CLIENT-SECRET", "scopes": CH.UPLOAD_SCOPES})


class FakeFlow:
    def __init__(self, log: list[dict[str, Any]]):
        self.log = log

    def run_local_server(self, **kw: Any) -> FakeCreds:
        self.log.append(kw)
        return FakeCreds()


def chan(cid: str, title: str, handle: str | None = None) -> dict[str, Any]:
    return {"id": cid, "title": title, "handle": handle, "thumbnail": f"https://yt3.example/{cid}.jpg", "description": "", "country": "US"}


class ChannelSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        _factory(self.root)
        self.flow_log: list[dict[str, Any]] = []
        self.listed: list[dict[str, Any]] = [chan(BYRI, "Before You Replace It", "@beforeyoureplaceit"), chan(NEW1, "Fix It Before You Replace It", "@fixitbefore")]
        self.lister_calls = 0

        def lister(creds: Any) -> list[dict[str, Any]]:
            self.lister_calls += 1
            assert isinstance(creds, FakeCreds)
            return list(self.listed)

        self.patches = [patch.object(backend, "ROOT", self.root), patch.object(backend, "automation_engine", None),
                        patch.object(backend, "jobs", backend.JobManager(self.root)),
                        patch.object(CH, "FLOW_FACTORY", lambda path, scopes: FakeFlow(self.flow_log)),
                        patch.object(CH, "CHANNEL_LISTER", lister)]
        for p in self.patches:
            p.start()
        self.c = TestClient(backend.app)
        self.upload_token_hash = hashlib.sha256((self.root / "secrets" / "youtube_token.json").read_bytes()).hexdigest()
        self.default_cred = credentials_registry(self.root)["default"]

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    # ---- helpers
    def draft(self, mode: str = "create") -> dict[str, Any]:
        r = self.c.post("/api/channel-setup/drafts", json={"mode": mode}, headers=ORIGIN)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def patch_(self, did: str, body: dict[str, Any]) -> dict[str, Any]:
        r = self.c.patch(f"/api/channel-setup/drafts/{did}", json=body, headers=ORIGIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def detect(self, did: str) -> dict[str, Any]:
        r = self.c.post(f"/api/channel-setup/drafts/{did}/detect?run_async=false", headers=ORIGIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def connect(self, did: str, cid: str) -> Any:
        return self.c.post(f"/api/channel-setup/drafts/{did}/connect", json={"channelId": cid}, headers=ORIGIN)

    def full_setup(self, *, audience: str = "not_made_for_kids", domain: str = "home_repair") -> dict[str, Any]:
        d = self.draft()
        self.patch_(d["id"], {"identity": {"name": "Fix It Before You Replace It", "audience": audience}})
        self.c.post(f"/api/channel-setup/drafts/{d['id']}/youtube-handoff", headers=ORIGIN)
        self.detect(d["id"])
        self.assertEqual(self.connect(d["id"], NEW1).status_code, 200)
        r = self.c.post(f"/api/channel-setup/drafts/{d['id']}/configure", json={"domain": domain, "categoryId": "26", "visibility": "private"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ---- tests
    def test_new_draft_defaults_and_wizard_persistence(self) -> None:
        d = self.draft()
        self.assertEqual(d["status"], "draft")
        self.assertEqual(d["identity"]["audience"], "not_made_for_kids")  # explicit, shown default
        self.assertIn("confirmed by YouTube", d["identity"]["handleStatus"])
        self.patch_(d["id"], {"step": 2, "idea": {"name": "Fix It Before You Replace It", "niche": "Home repair troubleshooting"},
                              "identity": {"handle": "FixItBefore", "fallbackHandles": ["@FixItHQ"], "country": "us", "audience": "made_for_kids"},
                              "strategy": {"domain": "home_repair", "topicStrategy": "MIXED", "videosPerWeek": 3}})
        stored = json.loads(CH.drafts_path().read_text(encoding="utf-8"))  # survives a restart: it is on disk
        self.assertEqual(stored[0]["step"], 2)
        self.assertEqual(stored[0]["identity"]["handle"], "@FixItBefore")
        self.assertEqual(stored[0]["identity"]["country"], "US")
        again = TestClient(backend.app).get(f"/api/channel-setup/drafts/{d['id']}").json()
        self.assertEqual(again["strategy"]["topicStrategy"], "MIXED")
        self.assertEqual(again["identity"]["audience"], "made_for_kids")
        bad = self.c.patch(f"/api/channel-setup/drafts/{d['id']}", json={"identity": {"handle": "no spaces allowed!"}}, headers=ORIGIN)
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(self.c.patch(f"/api/channel-setup/drafts/{d['id']}", json={"identity": {"audience": "kids?"}}, headers=ORIGIN).status_code, 422)

    def test_suggestions_are_free_and_local(self) -> None:
        d = self.draft()
        self.patch_(d["id"], {"idea": {"name": "Fix It Before You Replace It", "niche": "Home repair troubleshooting"}})
        s = self.c.post(f"/api/channel-setup/drafts/{d['id']}/suggest", headers=ORIGIN).json()
        self.assertFalse(s["ai"])
        self.assertIn("@FixItBeforeYouReplaceIt", s["handles"])
        self.assertEqual(self.flow_log, [])
        self.assertEqual(self.lister_calls, 0)

    def test_creation_step_is_an_official_browser_action(self) -> None:
        d = self.draft()
        r = self.c.post(f"/api/channel-setup/drafts/{d['id']}/youtube-handoff", headers=ORIGIN).json()
        self.assertEqual(r["action"], "open_browser")
        self.assertTrue(r["url"].startswith("https://www.youtube.com/"))
        self.assertFalse(r["apiChannelCreation"])
        self.assertEqual(len(r["instructions"]), 5)
        self.assertEqual(self.c.get(f"/api/channel-setup/drafts/{d['id']}").json()["status"], "waiting_for_youtube")
        self.assertEqual(self.lister_calls, 0)  # opening YouTube calls no API
        conn = self.draft("connect")
        self.assertEqual(self.c.post(f"/api/channel-setup/drafts/{conn['id']}/youtube-handoff", headers=ORIGIN).status_code, 409)

    def test_no_channel_creation_api_is_ever_used(self) -> None:
        src = Path(CH.__file__).read_text(encoding="utf-8")
        for forbidden in ("channels().insert", "channels().delete", ".insert(part", "password"):
            self.assertNotIn(forbidden, src.replace("never asks for your Google password", ""))
        self.full_setup()
        self.assertEqual(self.lister_calls, 1)  # one read-only channels.list(mine=true) call
        self.assertEqual(self.flow_log[0]["open_browser"], True)

    def test_new_channel_detection(self) -> None:
        d = self.draft()
        out = self.detect(d["id"])
        det = out["detection"]
        self.assertEqual(det["status"], "found")
        self.assertEqual([c["id"] for c in det["candidates"]], [NEW1])
        self.assertEqual([k["id"] for k in det["known"]], [BYRI])  # already-known channels are never offered as new
        self.assertEqual(out["status"], "detected")
        self.assertTrue(CH.pending_token_path(d["id"]).is_file())
        self.assertNotIn("pendingToken", det)

    def test_no_new_channel_found(self) -> None:
        self.listed = [chan(BYRI, "Before You Replace It")]
        d = self.draft()
        out = self.detect(d["id"])
        self.assertEqual(out["detection"]["status"], "none")
        self.assertFalse(CH.pending_token_path(d["id"]).exists())

    def test_multiple_channel_selection(self) -> None:
        self.listed = [chan(NEW1, "Fix It Before You Replace It"), chan(NEW2, "Second Channel")]
        d = self.draft()
        self.assertEqual(len(self.detect(d["id"])["detection"]["candidates"]), 2)
        r = self.connect(d["id"], NEW2)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["connected"]["channelId"], NEW2)
        self.assertEqual(r.json()["connected"]["title"], "Second Channel")

    def test_channel_id_comes_only_from_api(self) -> None:
        d = self.draft()
        self.detect(d["id"])
        self.assertEqual(self.connect(d["id"], "UCtypedByTheUser12345").status_code, 409)
        self.assertEqual(self.connect(d["id"], BYRI).status_code, 409)  # known channel: never re-bound
        undetected = self.draft()
        self.assertEqual(self.connect(undetected["id"], NEW1).status_code, 409)
        self.assertEqual(self.connect(d["id"], NEW1).status_code, 200)

    def test_separate_token_references_and_default_token_untouched(self) -> None:
        d = self.full_setup()
        reg = credentials_registry(self.root)
        new_name = d["connected"]["credentialsProfile"]
        self.assertNotEqual(new_name, "default")
        new = reg[new_name]
        self.assertNotEqual(new["token"], "secrets/youtube_token.json")
        self.assertTrue(new["token"].startswith("secrets/youtube_fix-it-before-you-replace-it-"))
        self.assertEqual(new["authenticated_channel_id"], NEW1)
        self.assertEqual(json.loads((self.root / new["token"]).read_text(encoding="utf-8"))["token"], "NEW-SECRET-TOKEN")
        self.assertEqual(reg["default"], self.default_cred)
        self.assertEqual(hashlib.sha256((self.root / "secrets" / "youtube_token.json").read_bytes()).hexdigest(), self.upload_token_hash)
        self.assertFalse(CH.pending_token_path(d["id"]).exists())

    def test_publishing_profile_creation(self) -> None:
        self.full_setup()
        prof = load_profile(self.root, "home_repair")
        pub = prof["publishing"]
        self.assertEqual(pub["youtube_channel_id"], NEW1)
        self.assertTrue(pub["production_ready"])
        self.assertEqual(pub["youtube_category_id"], "26")
        self.assertEqual(pub["publish_default_privacy"], "private")
        self.assertFalse(pub["made_for_kids"])
        self.assertEqual(prof["branding"]["channel_name"], "Fix It Before You Replace It")
        self.assertTrue(validate_all(self.root)["home_repair"]["ok"])
        self.assertEqual(publish_blockers(self.root, prof), [])
        auto = load_profile(self.root, "automotive")["publishing"]
        self.assertEqual(auto["youtube_channel_id"], BYRI)  # the automotive channel is untouched
        self.assertEqual(auto["youtube_credentials_profile"], "default")
        chans = self.c.get("/api/channels").json()
        self.assertEqual({(c["id"], c["profileId"]) for c in chans}, {(BYRI, "automotive"), (NEW1, "home_repair")})
        self.assertTrue(list((self.root / "ui" / "backend" / "data" / "profile_backups").glob("home_repair.*.json")))

    def test_domain_already_bound_to_another_channel_is_refused(self) -> None:
        d = self.draft()
        self.detect(d["id"])
        self.connect(d["id"], NEW1)
        r = self.c.post(f"/api/channel-setup/drafts/{d['id']}/configure", json={"domain": "automotive"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(load_profile(self.root, "automotive")["publishing"]["youtube_channel_id"], BYRI)

    def test_cross_channel_publishing_rejection(self) -> None:
        self.full_setup(audience="made_for_kids")
        home = load_profile(self.root, "home_repair")
        auto = load_profile(self.root, "automotive")
        self.assertIn("project domain 'automotive' does not match the publishing profile 'home_repair'",
                      publish_blockers(self.root, home, topic={"domain": "automotive"}))
        self.assertIn("project domain 'home_repair' does not match the publishing profile 'automotive'",
                      publish_blockers(self.root, auto, topic={"domain": "home_repair"}))
        meta = {"titles": ["T"], "tags": []}
        self.assertEqual(build_upload_config(home, report={}, meta=meta, fallback_title="T")["expected_channel_id"], NEW1)
        self.assertTrue(build_upload_config(home, report={}, meta=meta, fallback_title="T")["made_for_kids"])
        self.assertEqual(build_upload_config(auto, report={}, meta=meta, fallback_title="T")["expected_channel_id"], BYRI)
        self.assertFalse(build_upload_config(auto, report={}, meta=meta, fallback_title="T")["made_for_kids"])
        # pointing the new profile at the other channel's credentials is a hard publish blocker
        tampered = json.loads(json.dumps(home))
        tampered["publishing"]["youtube_credentials_profile"] = "default"
        self.assertTrue(any("is authenticated to" in b for b in publish_blockers(self.root, tampered)))

    def test_analytics_channel_separation(self) -> None:
        d = self.full_setup()
        chans = {c["channelId"]: c for c in A.configured_channels(self.root)}
        self.assertNotEqual(A.analytics_token_path(self.root, chans[NEW1]["credentialsProfile"]), A.analytics_token_path(self.root, chans[BYRI]["credentialsProfile"]))
        self.assertTrue(A.auth_status(self.root, chans[NEW1])["needsConnection"])
        store = A.AnalyticsStore(self.root / "ui" / "backend" / "data" / "analytics.db")
        fakes = {BYRI: FakeYouTube({"byriVid0001": _vid("Car clicks but won't start", 20)}, channel_id=BYRI),
                 NEW1: FakeYouTube({"newVid00001": _vid("Why does my faucet drip?", 20)}, channel_id=NEW1)}
        eng = A.AnalyticsSyncEngine(self.root, store, client_factory=lambda root, ch: fakes[ch["channelId"]], history_fn=lambda root: [])
        self.assertTrue(eng.sync(BYRI, "all")["ok"])
        self.assertTrue(eng.sync(NEW1, "all")["ok"])
        self.assertEqual([v["video_id"] for v in store.videos(NEW1)], ["newVid00001"])
        self.assertEqual([v["video_id"] for v in store.videos(BYRI)], ["byriVid0001"])
        wrong = A.AnalyticsSyncEngine(self.root, store, client_factory=lambda root, ch: fakes[BYRI], history_fn=lambda root: [])
        self.assertFalse(wrong.sync(NEW1, "public")["ok"])  # an analytics identity for another channel is refused, never merged
        self.assertEqual(len(store.videos(NEW1)), 1)
        self.assertEqual(d["config"]["automationEnabled"], False)

    def test_automation_off_by_default(self) -> None:
        d = self.full_setup()
        self.assertFalse(d["config"]["automationEnabled"])
        fin = self.c.post(f"/api/channel-setup/drafts/{d['id']}/finish", json={"analyticsChoice": "later"}, headers=ORIGIN).json()
        self.assertEqual(fin["status"], "ready")
        self.assertFalse((self.root / "ui" / "backend" / "data" / "automation.db").exists())  # no automation profile was created
        card = next(c for c in self.c.get("/api/creator/channels").json() if c["channelId"] == NEW1)
        self.assertFalse(card["automationOn"])
        self.assertEqual(card["automationProfiles"], [])

    def test_existing_channel_connection_skips_creation(self) -> None:
        d = self.draft("connect")
        out = self.detect(d["id"])
        self.assertEqual(out["detection"]["status"], "found")
        self.assertEqual(self.connect(d["id"], NEW1).status_code, 200)
        r = self.c.post(f"/api/channel-setup/drafts/{d['id']}/configure", json={"domain": "technology", "categoryId": "28"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 200, r.text)
        fin = self.c.post(f"/api/channel-setup/drafts/{d['id']}/finish", json={}, headers=ORIGIN).json()
        self.assertEqual(fin["status"], "ready")
        self.assertEqual(CH.registry()[NEW1]["source"], "connected_existing")
        self.assertNotIn("waiting_for_youtube", [h["status"] for h in fin["history"]])

    def test_draft_cancellation_removes_only_local_setup(self) -> None:
        d = self.draft()
        self.detect(d["id"])
        self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/upload", json={"kind": "profile", "dataBase64": PNG}, headers=ORIGIN)
        r = self.c.delete(f"/api/channel-setup/drafts/{d['id']}", headers=ORIGIN).json()
        self.assertTrue(r["deleted"])
        self.assertFalse(r["youtubeChannelDeleted"])
        self.assertFalse(CH.pending_token_path(d["id"]).exists())
        self.assertFalse(CH.draft_dir(d["id"]).exists())
        self.assertEqual(self.c.get("/api/channel-setup/drafts").json(), [])
        self.assertEqual(self.lister_calls, 1)  # no further Google call (nothing on YouTube is deleted)
        done = self.full_setup()
        self.assertEqual(self.c.delete(f"/api/channel-setup/drafts/{done['id']}", headers=ORIGIN).status_code, 409)

    def test_secret_redaction(self) -> None:
        d = self.draft()
        self.detect(d["id"])
        self.connect(d["id"], NEW1)
        self.c.post(f"/api/channel-setup/drafts/{d['id']}/configure", json={"domain": "home_repair"}, headers=ORIGIN)
        payloads = [self.c.get("/api/channel-setup/drafts").text, self.c.get(f"/api/channel-setup/drafts/{d['id']}").text,
                    self.c.get("/api/creator/channels").text, self.c.get("/api/channels").text]
        for text in payloads:
            for secret in ("NEW-SECRET-TOKEN", "NEW-REFRESH-SECRET", "CLIENT-SECRET", "UPLOAD-ACCESS-TOKEN-SECRET", "secrets/youtube_", "secrets\\\\youtube_"):
                self.assertNotIn(secret, text)

    def test_branding_stays_local_and_ai_needs_explicit_confirmation(self) -> None:
        d = self.draft()
        r = self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/upload", json={"kind": "banner", "filename": "b.png", "dataBase64": PNG}, headers=ORIGIN)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["branding"]["banner"]["appliedToYouTube"])
        self.assertNotIn("path", r.json()["branding"]["banner"])
        self.assertEqual(self.c.get(f"/api/channel-setup/drafts/{d['id']}/branding/banner").status_code, 200)
        bad = self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/upload", json={"kind": "banner", "dataBase64": base64.b64encode(b"GIF89a").decode()}, headers=ORIGIN)
        self.assertEqual(bad.status_code, 415)
        calls: list[str] = []

        class FakeProvider:
            def available(self) -> tuple[bool, str]:
                return True, ""

            def reservation(self) -> float:
                return 0.04

            def generate_image(self, prompt: str, **kw: Any) -> Any:
                calls.append(prompt)
                kw["dest"].write_bytes(b"\x89PNG\r\n\x1a\nai")

                class C:
                    raw_metadata = {"cost_usd": 0.04}
                return C()

        with patch.object(CH, "IMAGE_PROVIDER_FACTORY", lambda cfg, settings: FakeProvider()):
            est = self.c.get(f"/api/channel-setup/drafts/{d['id']}/branding/generate/estimate").json()
            self.assertEqual(est["estimatedCostPerImage"], 0.04)
            self.assertEqual(calls, [])  # estimating never generates
            self.assertEqual(self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/generate", json={"kind": "profile"}, headers=ORIGIN).status_code, 400)
            self.assertEqual(self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/generate", json={"kind": "profile", "confirmCost": True, "estimatedCost": 0.5}, headers=ORIGIN).status_code, 409)
            ok = self.c.post(f"/api/channel-setup/drafts/{d['id']}/branding/generate", json={"kind": "profile", "confirmCost": True, "estimatedCost": 0.04}, headers=ORIGIN)
            self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(len(calls), 1)
        self.assertEqual(ok.json()["branding"]["profileImage"]["source"], "ai_generated")

    def test_detection_failure_saves_nothing(self) -> None:
        class BoomFlow:
            def run_local_server(self, **kw: Any) -> Any:
                raise RuntimeError("access_denied")

        with patch.object(CH, "FLOW_FACTORY", lambda path, scopes: BoomFlow()):
            d = self.draft()
            out = self.detect(d["id"])
        self.assertEqual(out["detection"]["status"], "failed")
        self.assertFalse(CH.pending_token_path(d["id"]).exists())
        self.assertEqual(credentials_registry(self.root), {"default": self.default_cred})


if __name__ == "__main__":
    unittest.main()
