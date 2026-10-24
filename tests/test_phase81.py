"""Phase 8.1 tests: profile-aware publish safety, per-project upload config, tokenized safety-consequence detection,
profile fact vocabularies, per-profile narration, theme tokens, profile-status, preflight-idea, and a non-production
profile reaching ready_to_upload without any channel. No network, no paid calls, no uploads, no video render."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.core import state as S  # noqa: E402
from scripts.youtube_factory.core.ideas import new_idea  # noqa: E402
from scripts.youtube_factory.core.pipeline import publish, run_pipeline  # noqa: E402
from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.core.publishing import build_upload_config, profile_status, publish_blockers, uploader_args  # noqa: E402
from scripts.youtube_factory.phase3.checks import consequences, lexicon_for  # noqa: E402
from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402

ORIGINAL_TECH_TERMS = (
    "volt", "amp", "milliamp", "alternator", "parasitic", "sulfat", "regulator", "diode", "ground strap",
    "cold cranking", "cca", "load test", "state of charge", "multimeter", "ammeter", "resistance", "fuse",
    "relay", "module", "electrolyte", "terminal", "voltage drop", "charging system", "starter",
)
LIFECYCLE = ("researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload")


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp())
    for d in ("profiles", "themes"):
        shutil.copytree(ROOT / d, tmp / d)
    (tmp / "data").mkdir()
    for d in ("research_policies", "publishing", "policies", "narration"):
        shutil.copytree(ROOT / "data" / d, tmp / "data" / d)
    for f in ("source_policy.json", "model_prices.json", "safety_rules.json"):
        shutil.copy(ROOT / "data" / f, tmp / "data" / f)
    (tmp / "projects").mkdir()
    return tmp


def set_credentials(root: Path, name: str = "default", channel: str = "UCWlvSA0Pl8dR5vcouJv0l0g", title: str = "Before You Replace It", files: bool = True) -> None:
    (root / "secrets").mkdir(exist_ok=True)
    if files:
        for f in (f"{name}_client.json", f"{name}_token.json"):
            (root / "secrets" / f).write_text("{}", encoding="utf-8")
    path = root / "data" / "publishing" / "credentials_profiles.json"
    reg = json.loads(path.read_text(encoding="utf-8"))
    reg["profiles"][name] = {"client_secrets": f"secrets/{name}_client.json", "token": f"secrets/{name}_token.json",
                             "authenticated_channel_id": channel, "authenticated_channel_title": title}
    path.write_text(json.dumps(reg), encoding="utf-8")


def edit_profile(root: Path, pid: str, **publishing) -> None:
    path = root / "profiles" / f"{pid}.json"
    prof = json.loads(path.read_text(encoding="utf-8"))
    prof["publishing"].update(publishing)
    path.write_text(json.dumps(prof), encoding="utf-8")


class PublishSafetyTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.s = Settings(root=self.root)
        self.orig = Project.check_render_allowed
        Project.check_render_allowed = lambda self: {}  # approval is mocked; the real check hashes approved files

    def tearDown(self):
        Project.check_render_allowed = self.orig
        shutil.rmtree(self.root, ignore_errors=True)

    def ready(self, idea, domain=None):
        p = new_idea(self.root, idea, domain=domain)
        for st in LIFECYCLE:
            S.advance(p, st, skip_ok=True)
        return p

    def test_non_automotive_refused_dry_run_and_confirm(self):
        set_credentials(self.root)
        p = self.ready("Why does Wi-Fi get slower at night?")
        calls = []
        for confirm in (False, True):
            with self.assertRaises(ApprovalError) as ctx:
                publish(self.s, p.slug, confirm=confirm, runner=lambda *a, **k: calls.append(a))
            msg = str(ctx.exception)
            for needle in ("not production_ready", "no youtube_channel_id", "no youtube_credentials_profile", "can still be made"):
                self.assertIn(needle, msg)
        self.assertEqual(calls, [])
        self.assertFalse(p.path("youtube_publish.json").exists())

    def test_cannot_borrow_automotive_credentials(self):
        set_credentials(self.root)
        edit_profile(self.root, "technology", production_ready=True, youtube_channel_id="UCtechTEST", youtube_channel_title="Tech Test", youtube_credentials_profile="default")
        blockers = publish_blockers(self.root, load_profile(self.root, "technology"), topic={"domain": "technology"})
        self.assertEqual(len(blockers), 1)
        self.assertIn("authenticated to UCWlvSA0Pl8dR5vcouJv0l0g", blockers[0])

    def test_missing_credentials_files_and_unknown_profile(self):
        set_credentials(self.root, "tech", channel="UCtechTEST", title="Tech Test", files=False)
        edit_profile(self.root, "technology", production_ready=True, youtube_channel_id="UCtechTEST", youtube_channel_title="Tech Test", youtube_credentials_profile="tech")
        text = " ".join(publish_blockers(self.root, load_profile(self.root, "technology"), topic={"domain": "technology"}))
        self.assertIn("token file is missing", text)
        edit_profile(self.root, "technology", youtube_credentials_profile="nope")
        self.assertIn("not defined", " ".join(publish_blockers(self.root, load_profile(self.root, "technology"))))

    def test_domain_and_metadata_mismatch(self):
        auto = load_profile(self.root, "automotive")
        self.assertTrue(any("does not match" in b for b in publish_blockers(self.root, auto, topic={"domain": "technology"})))
        self.assertTrue(any("channel_name" in b for b in publish_blockers(self.root, auto, topic={"domain": "automotive"}, meta={"channel_name": "Tech Explained"})))

    def test_fixtures_and_production_ready_without_channel(self):
        auto = load_profile(self.root, "automotive")
        self.assertTrue(any("FIXTURE" in b for b in publish_blockers(self.root, auto, topic={"domain": "automotive", "fixture": True})))
        edit_profile(self.root, "science", production_ready=True)
        self.assertTrue(publish_blockers(self.root, load_profile(self.root, "science")))

    def test_configured_profile_publishes_with_its_own_credentials(self):
        set_credentials(self.root, "tech", channel="UCtechTEST", title="Tech Test")
        edit_profile(self.root, "technology", production_ready=True, youtube_channel_id="UCtechTEST", youtube_channel_title="Tech Test", youtube_credentials_profile="tech")
        p = self.ready("Why does Wi-Fi get slower at night?")
        r = publish(self.s, p.slug, confirm=False)
        cfg = json.loads(Path(r["config"]).read_text(encoding="utf-8"))
        self.assertEqual((cfg["expected_channel_id"], cfg["expected_channel_title"], cfg["category_id"], cfg["privacy"]), ("UCtechTEST", "Tech Test", "28", "private"))
        args = uploader_args(self.root, load_profile(self.root, "technology"))
        self.assertEqual(args, ["--client-secrets", str(self.root / "secrets/tech_client.json"), "--token", str(self.root / "secrets/tech_token.json")])

    def test_original_youtube_publish_json_never_mutated(self):
        set_credentials(self.root)
        (self.root / "youtube_publish.json").write_text(json.dumps({"expected_channel_id": "UCWlvSA0Pl8dR5vcouJv0l0g", "category_id": "2"}), encoding="utf-8")
        before = (self.root / "youtube_publish.json").read_bytes()
        p = self.ready("Why does my car battery keep dying overnight?", domain="automotive")
        publish(self.s, p.slug, confirm=False)
        self.assertEqual((self.root / "youtube_publish.json").read_bytes(), before)
        edit_profile(self.root, "automotive", youtube_channel_id="UCother")
        self.assertTrue(any("differs from youtube_publish.json" in b for b in publish_blockers(self.root, load_profile(self.root, "automotive"))))


class AutomotivePublishRegressionTests(unittest.TestCase):
    def test_config_identical_to_pre_81_and_command_unchanged(self):
        base = json.loads((ROOT / "youtube_publish.json").read_text(encoding="utf-8"))
        meta, report = {"titles": ["T"], "description": "D", "tags": ["a"]}, {"video": "v.mp4", "thumbnail": "t.png"}
        old = {"video": "v.mp4", "thumbnail": "t.png", "title": "T", "description": "D", "tags": ["a"], "category_id": base.get("category_id", "27"),
               "privacy": "private", "publish_at": None, "made_for_kids": False, "contains_synthetic_media": base.get("contains_synthetic_media", False),
               "notify_subscribers": base.get("notify_subscribers", True), "expected_channel_id": base.get("expected_channel_id"),
               "expected_channel_title": base.get("expected_channel_title")}
        auto = load_profile(ROOT, "automotive")
        self.assertEqual(build_upload_config(auto, report=report, meta=meta, fallback_title="x"), old)
        self.assertEqual(uploader_args(ROOT, auto), [])
        self.assertEqual(publish_blockers(ROOT, auto), [])


class SafetyLexiconTests(unittest.TestCase):
    def test_ordinary_language_does_not_trigger(self):
        for lex in (None, lexicon_for("technology"), lexicon_for("history")):
            for text in ("The Short Answer", "Check the firewall settings", "Breakfast matters", "the damage-control plan",
                         'The "Damage Control" episode', "An ignition misfire", "unburned fuel", "a short time later", "fired up about it"):
                self.assertEqual(consequences(text, lex), [], (text, lex and lex.profile))

    def test_real_safety_reasons_still_trigger(self):
        for lex in (None, lexicon_for("technology"), lexicon_for("home_repair")):
            self.assertIn("fire", consequences("This is a fire risk.", lex))
            self.assertIn("injur", consequences("There is a risk of injury.", lex))
            self.assertIn("damag", consequences("It can damage the component.", lex))
            self.assertIn("shock", consequences("an electrical shock hazard", lex))
            self.assertIn("short", consequences("It can short out the board.", lex))

    def test_profile_specific_concepts(self):
        self.assertIn("hydrogen", consequences("Charging releases hydrogen gas."))  # automotive keeps its own concepts
        self.assertNotIn("hydrogen", consequences("Charging releases hydrogen gas.", lexicon_for("history")))
        self.assertIn("carbon monoxide", consequences("A blocked flue can cause carbon monoxide buildup.", lexicon_for("home_repair")))

    def test_unsupported_onscreen_reason_blocks_in_generic_domain(self):
        from scripts.youtube_factory.phase3.checks import run_checks
        from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack, Source
        src = Source("S1", "https://x.invalid", "x.invalid", 1, "ok")
        claim = Claim("C1", "Routers share radio channels.", "S1", "Routers share radio channels.", True, "verified", "human")
        def script(headline):
            return {"domain": "technology", "sections": [{"id": "s", "kind": "hook", "title": "T", "scenes": [{
                "narration": "Routers share radio channels.", "claim_ids": ["C1"], "headline": headline, "subhead": "", "captions": ["Routers share radio channels."],
                "visual": {"type": "callout", "statement": "Routers share radio channels."},
                "sentences": [{"text": "Routers share radio channels.", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]}]}]}
        kinds = lambda h: {f.kind for f in run_checks(script(h), EvidencePack([src], [claim]), ROOT)}  # noqa: E731
        self.assertNotIn("onscreen_safety_rationale", kinds("The Short Answer"))
        self.assertIn("onscreen_safety_rationale", kinds("Fire Risk Ahead"))


class FactTermTests(unittest.TestCase):
    def test_automotive_vocabulary_is_the_original(self):
        lex = lexicon_for("automotive")
        self.assertEqual(lex.terms, ORIGINAL_TECH_TERMS)
        self.assertEqual(lex.match, "substring")
        self.assertEqual(lexicon_for(None).terms, ORIGINAL_TECH_TERMS)  # legacy scripts

    def test_domain_vocabularies(self):
        self.assertGreaterEqual(len(lexicon_for("technology").fact_hits("Latency rises when the router channel is crowded at 5 GHz")), 3)
        self.assertIn("apr", lexicon_for("personal_finance").fact_hits("Your APR is not your utilization"))
        self.assertTrue(lexicon_for("history").fact_hits("In 476 AD the western empire ended"))
        self.assertEqual(lexicon_for("technology").fact_hits("The alternator voltage drop"), [])  # no automotive leakage
        self.assertEqual(lexicon_for("general_education").fact_hits("Cats purr when calm"), [])

    def test_hidden_fact_review_uses_profile_vocabulary(self):
        from scripts.youtube_factory.phase3.checks import sentence_checks
        from scripts.youtube_factory.phase3.evidence import EvidencePack
        flags = []
        script = {"sections": [{"id": "s", "scenes": [{"narration": "Router latency and bandwidth drop.", "claim_ids": [],
                                                      "sentences": [{"text": "Router latency and bandwidth drop.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]}]}]}
        sentence_checks(script, EvidencePack([], []), lambda sev, kind, where, msg: flags.append(kind), automotive=False, lexicon=lexicon_for("technology"))
        self.assertIn("possible_hidden_fact", flags)


class NarrationTests(unittest.TestCase):
    def test_automotive_narration_is_exactly_video_001_v2(self):
        from scripts.youtube_factory.core.narration_config import loudnorm, tts_config
        base = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))["tts"]
        self.assertEqual(tts_config(ROOT, load_profile(ROOT, "automotive")), base)
        self.assertEqual(loudnorm(load_profile(ROOT, "automotive")), "I=-16:TP=-1.5:LRA=11")

    def test_generic_render_content_does_not_read_battery_content(self):
        from scripts.youtube_factory.core.narration_config import render_audio_settings
        from scripts.youtube_factory.phase3.storyboard import to_render_content
        root = make_root()  # no content/ directory at all
        try:
            prof = load_profile(root, "science")
            json_prof = json.loads((root / "profiles" / "science.json").read_text(encoding="utf-8"))
            json_prof["narration"].update({"voice": "af_heart", "speed": 0.95, "section_pause": 0.8})
            (root / "profiles" / "science.json").write_text(json.dumps(json_prof), encoding="utf-8")
            prof = load_profile(root, "science")
            board = {"topic": "t", "scenes": [{"id": "a", "narration": "x.", "chapter": {"title": "One"}}, {"id": "b", "narration": "y.", "chapter": {"title": "One"}},
                                              {"id": "c", "narration": "z.", "chapter": {"title": "Two"}}]}
            c = to_render_content(board, video_id="v", title="t", thumbnail={}, series="SCIENCE EXPLAINED", root=root, audio_settings=render_audio_settings(root, prof))
            self.assertEqual((c["tts"]["kokoro"]["voice"], c["tts"]["kokoro"]["speed"], c["tts"]["pauses"]["section"]), ("af_heart", 0.95, 0.8))
            self.assertEqual([s.get("section_start", False) for s in c["scenes"]], [False, False, True])
            self.assertEqual(c["audio"]["loudnorm"], "I=-16:TP=-1.5:LRA=11")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_section_pause_only_when_configured(self):
        from scripts.youtube_factory.narration import PauseConfig
        self.assertIsNone(PauseConfig().section)
        self.assertEqual(PauseConfig().multiplier, 1.0)

    def test_project_pause_multiplier_and_floors(self):
        import hashlib
        from scripts.youtube_factory.core.narration_config import (
            DEFAULT_PAUSE_MULTIPLIER,
            MIN_SCENE_TRANSITION,
            MIN_SECTION_TRANSITION,
            MIN_SENTENCE_PAUSE,
            narration_settings,
            render_audio_settings,
            tts_config,
        )
        auto = load_profile(ROOT, "automotive")
        # Default projects still use 1.00 pause multiplier
        self.assertEqual(narration_settings(auto)["pause_multiplier"], DEFAULT_PAUSE_MULTIPLIER)
        default_tts = tts_config(ROOT, auto)
        self.assertNotIn("multiplier", default_tts["pauses"])
        for slug in ("why_does_my_car_battery_keep_dying_overnight", "what_does_code_p0420_actually_mean_and_why_the_c", "why_does_wi_fi_get_slower_at_night"):
            t_path = ROOT / "projects" / slug / "topic.json"
            if t_path.exists():
                t_data = json.loads(t_path.read_text(encoding="utf-8"))
                prof = load_profile(ROOT, t_data.get("domain") or "automotive")
                self.assertEqual(narration_settings(prof, t_data.get("narration"))["pause_multiplier"], 1.0, slug)

        # Project-level pause multiplier (0.80) and 1.10x speed load correctly for brake project
        brake_dir = ROOT / "projects" / "why_does_my_car_shake_when_braking"
        topic = json.loads((brake_dir / "topic.json").read_text(encoding="utf-8"))
        self.assertEqual(topic["narration"], {"speed": 1.1, "pause_multiplier": 0.8})
        audio_cfg = render_audio_settings(ROOT, auto, topic.get("narration"))
        tts = audio_cfg["tts"]
        self.assertEqual(tts["kokoro"]["speed"], 1.1)
        self.assertEqual(tts["kokoro"]["voice"], "am_michael")
        pauses = tts["pauses"]
        self.assertEqual(pauses["multiplier"], 0.8)

        # 0.80 multiplier shortens ordinary pauses while preserving natural hierarchy
        base_pauses = default_tts["pauses"]
        self.assertLess(pauses["sentence"], base_pauses["sentence"])
        self.assertLess(pauses["lead_in"], base_pauses["lead_in"])
        self.assertLess(pauses["tail"], base_pauses["tail"])
        self.assertLess(pauses["first_lead_in"], base_pauses["first_lead_in"])
        self.assertLess(pauses["last_tail"], base_pauses["last_tail"])
        scene_transition = round(pauses["tail"] + pauses["lead_in"], 3)
        section_transition = round(pauses["tail"] + pauses["section"], 3)
        self.assertLess(scene_transition, round(base_pauses["tail"] + base_pauses["lead_in"], 3))
        self.assertLess(section_transition, round(base_pauses["tail"] + base_pauses["lead_in"], 3))
        self.assertLess(pauses["sentence"], scene_transition)
        self.assertLess(scene_transition, section_transition)

        # Minimum pause floors are respected even under stronger compression
        self.assertGreaterEqual(pauses["sentence"], MIN_SENTENCE_PAUSE)
        self.assertGreaterEqual(scene_transition, MIN_SCENE_TRANSITION)
        self.assertGreaterEqual(section_transition, MIN_SECTION_TRANSITION)
        tight = tts_config(ROOT, auto, {"pause_multiplier": 0.5, "sentence_pause": 0.30, "tail": 0.25, "lead_in": 0.20, "section_pause": 0.20})["pauses"]
        self.assertGreaterEqual(tight["sentence"], MIN_SENTENCE_PAUSE)
        self.assertGreaterEqual(round(tight["tail"] + tight["lead_in"], 3), MIN_SCENE_TRANSITION)
        self.assertGreaterEqual(round(tight["tail"] + tight["section"], 3), MIN_SECTION_TRANSITION)
        self.assertLess(tight["sentence"], round(tight["tail"] + tight["lead_in"], 3))
        self.assertLess(round(tight["tail"] + tight["lead_in"], 3), round(tight["tail"] + tight["section"], 3))

        # Script text and approved visual package remain unchanged
        approval = json.loads((brake_dir / "approval.json").read_text(encoding="utf-8"))
        for fname, expected_sha in approval["hashes"].items():
            actual_sha = hashlib.sha256((brake_dir / fname).read_bytes()).hexdigest()
            self.assertEqual(actual_sha, expected_sha, fname)
        v_app = json.loads((brake_dir / "visuals" / "visual_approval.json").read_text(encoding="utf-8"))
        self.assertEqual(v_app["storyboard_sha256"], approval["hashes"]["storyboard.json"])
        self.assertEqual(len(v_app["assets"]), 18)


class ThemeTokenTests(unittest.TestCase):
    def test_every_theme_defines_every_render_color_and_token(self):
        from scripts.youtube_factory import gfx
        from scripts.youtube_factory.core.themes import list_themes, load_theme
        colors = {k for k in dir(gfx) if k.isupper() and isinstance(getattr(gfx, k), tuple) and len(getattr(gfx, k)) == 3} - {"WHITE", "BLACK"}
        for tid in list_themes(ROOT):
            t = load_theme(ROOT, tid)
            self.assertEqual(colors - set(t["palette"]), set(), tid)
            for token in ("background", "panel", "panel_alt", "text_primary", "text_secondary", "accent", "accent_secondary", "warning", "positive", "line", "muted"):
                self.assertIn(t["tokens"][token], t["palette"], (tid, token))

    def test_automotive_theme_equals_original_constants(self):
        from scripts.youtube_factory import gfx
        from scripts.youtube_factory.core.themes import load_theme
        for k, v in load_theme(ROOT, "automotive_dark")["palette"].items():
            self.assertEqual(tuple(v), getattr(gfx, k), k)
        self.assertEqual(gfx.PANEL_ALT, (18, 25, 32))  # the old hard-coded checklist fill

    def test_generic_scene_code_has_no_literal_colors(self):
        import re
        pat = re.compile(r"\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\)")
        for mod in ("scenes_generic.py", "scenes_domain.py"):
            text = (ROOT / "scripts" / "youtube_factory" / mod).read_text(encoding="utf-8")
            self.assertEqual(pat.findall(text), [], mod)


class StatusAndPreflightTests(unittest.TestCase):
    def test_profile_status(self):
        self.assertEqual(profile_status(ROOT, "automotive")["label"], "PRODUCTION READY")
        for pid in ("technology", "science", "history", "home_repair", "personal_finance", "general_education"):
            st = profile_status(ROOT, pid)
            self.assertEqual(st["label"], "VIDEO READY / PUBLISH BLOCKED", pid)
            self.assertTrue(any("production_ready" in b for b in st["publish_blockers"]))

    def test_preflight_wifi(self):
        from scripts.youtube_factory.core.preflight import preflight_idea
        root = make_root()
        try:
            r = preflight_idea(root, "Why does Wi-Fi get slower at night?")
            self.assertEqual((r["classified_domain"], r["profile"], r["theme"]), ("technology", "technology", "dark_tech"))
            self.assertTrue(r["render_supported"] and r["research_supported"])
            self.assertFalse(r["publishing_configured"])
            self.assertEqual(r["voice"]["voice"], "am_michael")
            self.assertEqual([p["stage"] for p in r["paid_stages"]], ["research", "script"])
            self.assertEqual(list((root / "projects").iterdir()), [])
            self.assertEqual((r["created_project"], r["api_calls"]), (False, 0))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class GenericRealRunTests(unittest.TestCase):
    def test_non_production_profile_reaches_ready_to_upload_without_a_channel(self):
        from test_phase7 import FakeStages

        class Stages(FakeStages):
            def render(self, settings, project, progress):
                self.calls.append(("render",))
                return {"qc_passed": True, "video": None}

        root = make_root()
        orig = Project.check_render_allowed
        try:
            s = Settings(root=root)
            p = new_idea(root, "Why is the sky blue during the day?")
            from scripts.youtube_factory.core import budget as B
            B.set_budget(p, 1.0)
            Project.check_render_allowed = lambda self: {}
            stages = Stages()
            r = run_pipeline(s, p, allow_paid=True, stages=stages)
            self.assertEqual(r.state, "ready_to_upload")
            self.assertIn("VIDEO READY", r.stopped)
            self.assertIn("publishing BLOCKED", r.stopped)
            self.assertIn(("render",), stages.calls)
            self.assertTrue(p.path("ready_for_review").exists())
            with self.assertRaises(ApprovalError):
                publish(s, p.slug, confirm=True, runner=lambda *a, **k: self.fail("uploader must not run"))
        finally:
            Project.check_render_allowed = orig
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
