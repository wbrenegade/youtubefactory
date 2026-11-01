"""Phase 19: download-mode beta. A finished, approved video can be downloaded with its title, description and thumbnail so the
customer uploads it to YouTube by hand: no YouTube connection needed. Fake engine, temporary database and storage only."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from tests.saas_helpers import SaasEnv
from saas.storage import S3CompatibleStorageBackend, attachment_header, safe_download_name


class DownloadPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("d@example.com", workspace="D")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")

    def tearDown(self) -> None:
        self.env.close()

    def test_package_works_without_a_channel_and_downloads_as_attachments(self) -> None:
        vid = self.env.ready_video(self.c, None, title="Why is my faucet dripping slowly?")
        r = self.c.get(f"/api/videos/{vid}/package")
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertEqual(p["title"], "Why is my faucet dripping slowly?")
        self.assertIn("Chapters", p["description"])
        self.assertEqual(p["tags"], ["fake", "test"])
        self.assertTrue(p["containsSyntheticMedia"])
        self.assertTrue(p["steps"])
        mp4 = self.c.get(p["videoDownloadUrl"])
        self.assertEqual(mp4.status_code, 200)
        self.assertEqual(mp4.headers["content-disposition"], 'attachment; filename="Why-is-my-faucet-dripping-slowly.mp4"')
        self.assertTrue(mp4.content.startswith(b"\x00\x00\x00\x18ftyp"))
        png = self.c.get(p["thumbnailDownloadUrl"])
        self.assertEqual(png.headers["content-disposition"], 'attachment; filename="Why-is-my-faucet-dripping-slowly.png"')
        # the player still streams inline
        inline = self.c.get(self.c.get(f"/api/videos/{vid}").json()["videoUrl"])
        self.assertEqual(inline.headers["content-disposition"], "inline")

    def test_package_needs_the_customer_to_approve_first(self) -> None:
        vid = self.env.ready_video(self.c, None, approve=False)
        self.assertEqual(self.c.get(f"/api/videos/{vid}/package").status_code, 409)
        self.assertEqual(self.c.post(f"/api/videos/{vid}/approve").status_code, 200)
        self.assertEqual(self.c.get(f"/api/videos/{vid}/package").status_code, 200)

    def test_package_is_private_to_the_workspace(self) -> None:
        vid = self.env.ready_video(self.c, None)
        other = self.env.signup("o@example.com", workspace="O")
        self.assertEqual(other.get(f"/api/videos/{vid}/package").status_code, 404)

    def test_download_name_cannot_change_the_signature_or_inject_headers(self) -> None:
        vid = self.env.ready_video(self.c, None)
        url = self.c.get(f"/api/videos/{vid}/package").json()["videoDownloadUrl"]
        bad = url.split("&dl=")[0] + '&dl=evil"%0d%0aSet-Cookie:x=1'
        r = self.c.get(bad)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("\n", r.headers["content-disposition"])
        self.assertNotIn("x=1", r.headers.get("set-cookie", ""))
        tampered = url.replace("&sig=", "&sig=0")
        self.assertEqual(self.c.get(tampered).status_code, 403)

    def test_missing_metadata_falls_back_to_the_video_title(self) -> None:
        self.env.engine.write_metadata = False
        vid = self.env.ready_video(self.c, None, title="How do heat pumps work in winter?")
        p = self.c.get(f"/api/videos/{vid}/package").json()
        self.assertEqual((p["title"], p["description"], p["tags"]), ("How do heat pumps work in winter?", "", []))


class DownloadOnlyModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv(flags={"youtube_connect": False, "publishing": False, "analytics": False, "automation": False})
        self.c = self.env.signup("m@example.com", workspace="M")
        self.ws = self.env.workspace_id(self.c)

    def tearDown(self) -> None:
        self.env.close()

    def test_youtube_sign_in_is_refused_but_the_free_trial_video_still_downloads(self) -> None:
        self.assertFalse(self.c.get("/api/public/config").json()["flags"]["youtube_connect"])
        self.assertEqual(self.c.post("/api/channels/connect").status_code, 403)
        vid = self.env.ready_video(self.c, None)    # free trial plan: one video
        self.assertEqual(self.c.get(f"/api/videos/{vid}/package").status_code, 200)
        topic = self.c.post("/api/topics", json={"title": "A second topic for the trial"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": topic, "channelId": None, "requestId": "gen-second-01"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "CREDITS")

    def test_operator_and_contact_are_public_config(self) -> None:
        self.env.settings.operator_name, self.env.settings.support_email = "Example Operator", "help@example.com"
        self.assertEqual(self.c.get("/api/public/config").json()["legal"], {"operatorName": "Example Operator", "supportEmail": "help@example.com"})


class SpendCapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("s@example.com", workspace="S")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.env.platform.plans["creator"]["limits"]["max_spend_usd_per_month"] = 0.12

    def tearDown(self) -> None:
        self.env.platform.plans["creator"]["limits"]["max_spend_usd_per_month"] = 30
        self.env.close()

    def test_customer_spend_cap_stops_new_videos_but_not_other_customers(self) -> None:
        self.env.ready_video(self.c, None)           # fake engine: 3 paid stages x $0.05 = $0.15 >= $0.12
        topic = self.c.post("/api/topics", json={"title": "Another topic over the cap"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": topic, "channelId": None, "requestId": "gen-over-cap1"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "SPEND_CAP")
        other = self.env.signup("t@example.com", workspace="T")
        self.env.set_plan(self.env.workspace_id(other), "creator")
        self.env.ready_video(other, None)            # a different workspace is unaffected

    def test_every_plan_has_a_spend_cap(self) -> None:
        import json
        from pathlib import Path

        plans = json.loads((Path(__file__).resolve().parents[1] / "saas" / "plans.json").read_text(encoding="utf-8"))["plans"]
        self.assertTrue(all(p["limits"]["max_spend_usd_per_month"] > 0 for p in plans))


class WaitlistApprovalTests(unittest.TestCase):
    def test_approving_a_waitlisted_signup_emails_them(self) -> None:
        from sqlalchemy import select

        from saas.models import EmailOutbox, User

        env = SaasEnv(signup_mode="approval")
        try:
            r = env.client().post("/api/auth/signup", json={"email": "w@example.com", "password": "long-enough-pass", "workspaceName": "W"})
            self.assertEqual(r.json()["status"], "pending_approval")
            with env.platform.db.session() as s:
                env.platform.set_setting(s, "signup_mode", "open", None)
            admin = env.admin("boss@example.com")
            with env.platform.db.session() as s:
                uid = s.scalar(select(User.id).where(User.email == "w@example.com"))
            self.assertEqual(admin.post(f"/api/admin/users/{uid}/approve").status_code, 200)
            with env.platform.db.session() as s:
                body = s.scalar(select(EmailOutbox.body).where(EmailOutbox.to_address == "w@example.com", EmailOutbox.template == "account_approved"))
            self.assertIn("https://app.test/login", body)
        finally:
            env.close()


class DownloadOnlyProductionConfigTests(unittest.TestCase):
    def test_production_without_a_google_app_is_allowed_only_in_download_only_mode(self) -> None:
        from saas.config import DEFAULT_FLAGS
        from tests.test_phase17_platform import hosted

        no_google = dict(youtube_mode="mock", youtube_real_test_channel_ids=[], google_client_id="", google_client_secret="", google_redirect_uri="")
        self.assertTrue(hosted(**no_google).validate())
        self.assertEqual(hosted(**no_google, flags={**DEFAULT_FLAGS, "youtube_connect": False}).validate(), [])


class DownloadNameTests(unittest.TestCase):
    def test_safe_names(self) -> None:
        self.assertEqual(safe_download_name('../../etc/"passwd"\r\n.mp4'), "etc-passwd-.mp4")
        self.assertEqual(safe_download_name("Why does my car shake?.mp4"), "Why-does-my-car-shake-.mp4")
        self.assertEqual(safe_download_name(""), "facefree")
        self.assertEqual(attachment_header("Ünïcode title.png"), 'attachment; filename="n-code-title.png"')

    def test_s3_presigned_download_sets_content_disposition(self) -> None:
        b = S3CompatibleStorageBackend.__new__(S3CompatibleStorageBackend)
        b.bucket, b.presign_client = "bkt", MagicMock()
        b.presign_client.generate_presigned_url.return_value = "https://s3/x"
        key = "ws/00000000-0000-0000-0000-000000000000/video/11111111-1111-1111-1111-111111111111.mp4"
        b.presigned_get(key, 60, "My video.mp4")
        params = b.presign_client.generate_presigned_url.call_args.kwargs["Params"]
        self.assertEqual(params["ResponseContentDisposition"], 'attachment; filename="My-video.mp4"')
        b.presigned_get(key, 60)
        self.assertNotIn("ResponseContentDisposition", b.presign_client.generate_presigned_url.call_args.kwargs["Params"])


if __name__ == "__main__":
    unittest.main()


class TenantFactoryConfigTests(unittest.TestCase):
    """The real factory needs its tracked data/ configuration inside every workspace (production failed at research without it)."""

    def test_workspace_root_has_the_config_the_pipeline_reads(self) -> None:
        import fnmatch
        from pathlib import Path

        from saas.config import REPO_ROOT
        from saas.jobs import FactoryPipelineEngine

        env = SaasEnv()
        try:
            root = FactoryPipelineEngine(env.platform).workspace_root("00000000-0000-0000-0000-0000000000aa", ai_visuals=False)
            for rel in ("data/research_policies/default.json", "data/narration/default.json", "data/policies/safety_consequences.json",
                        "data/source_policy.json", "data/model_prices.json", "data/curated_topics.json", "profiles", "themes"):
                self.assertTrue((root / rel).exists(), rel)
        finally:
            env.close()
        allow = [l[1:].rstrip("/") for l in (Path(REPO_ROOT) / ".dockerignore").read_text(encoding="utf-8").splitlines() if l.startswith("!")]
        copies = " ".join(l for l in (Path(REPO_ROOT) / "deploy" / "Dockerfile.saas").read_text(encoding="utf-8").splitlines() if l.startswith("COPY"))
        for rel in FactoryPipelineEngine.CONFIG_DIRS + FactoryPipelineEngine.CONFIG_FILES:
            self.assertTrue(any(rel == a or fnmatch.fnmatch(rel, a) for a in allow), f"{rel} is seeded per workspace but excluded by .dockerignore")
            self.assertIn(f" {rel} ", f" {copies} ".replace("\n", " "), f"{rel} is seeded per workspace but never COPYed into the image")


class AdvisoryFlagWaiverTests(unittest.TestCase):
    """Standard Generation waives only advisory script notes; anything that needs a human still stops the job."""

    def test_only_advisory_kinds_are_waived(self) -> None:
        import tempfile
        from pathlib import Path

        from saas.jobs import waive_advisory_flags
        from scripts.youtube_factory.phase3.checks import Flag, save_flags
        from scripts.youtube_factory.phase3.project import Project

        with tempfile.TemporaryDirectory() as tmp:
            project = Project(Path(tmp), "p")
            project.dir.mkdir(parents=True)
            save_flags(project.path("flags.json"), [
                Flag("F1", "review", "coverage", "script", "12 verified claims are never used"),
                Flag("F2", "review", "repetition", "s5/scene2", "repeats wording from s1/scene1"),
                Flag("F3", "review", "missing_evidence", "s3", "writer reported missing evidence"),
                Flag("F4", "review", "possible_hidden_fact", "s2/scene1", "nontechnical sentence may state a fact"),
                Flag("F5", "review", "unsupported_safety", "s4/scene1", "safety reason without a claim"),
                Flag("F6", "block", "meta_narration", "s6/scene1", "talks about the evidence"),
                Flag("F7", "review", "length", "script", "narration is 1055 words; target range is 812-1044"),
            ])
            self.assertEqual(waive_advisory_flags(project), ["F1", "F2", "F3", "F7"])
            self.assertEqual([f.id for f in project.unresolved()], ["F4", "F5", "F6"])
            self.assertEqual(project.resolutions()["F1"]["reviewer"], "FaceFree Standard Generation")
            self.assertEqual(waive_advisory_flags(project), [])  # idempotent


class EspeakInPlaceTests(unittest.TestCase):
    """The SaaS worker's /tmp is noexec, so Kokoro's espeak must load from its installed path, not a tempdir copy."""

    def test_linux_swaps_in_the_in_place_loader_and_windows_is_untouched(self) -> None:
        from unittest.mock import patch

        from phonemizer.backend.espeak import api, wrapper

        from scripts.youtube_factory import narration

        original = wrapper.EspeakAPI
        try:
            with patch.object(narration.os, "name", "nt"):
                narration.load_espeak_in_place()
            self.assertIs(wrapper.EspeakAPI, original)
            with patch.object(narration.os, "name", "posix"):
                narration.load_espeak_in_place()
                swapped = wrapper.EspeakAPI
                narration.load_espeak_in_place()  # idempotent
            self.assertTrue(getattr(swapped, "_ytf_in_place", False))
            self.assertTrue(issubclass(swapped, api.EspeakAPI))
            self.assertIs(wrapper.EspeakAPI, swapped)
        finally:
            wrapper.EspeakAPI = original


class ContainerScriptLineEndingTests(unittest.TestCase):
    """Deploys are `git archive`d from a Windows checkout (core.autocrlf=true); a CRLF shebang broke ffmpeg in production."""

    def test_container_shell_scripts_are_forced_to_lf(self) -> None:
        import subprocess

        from saas.config import REPO_ROOT

        out = subprocess.run(["git", "check-attr", "eol", "--", "deploy/bin/ffmpeg", "deploy/bin/ffprobe"],
                             cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.count("eol: lf"), 2, out)
