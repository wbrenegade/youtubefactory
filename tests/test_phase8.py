"""Phase 8 tests: profile branding + validation, generic thumbnail rules, generic metadata, placeholder guard,
fixture isolation (queue/duplicates/publish), extended visual QC (layout diversity, brand and automotive leaks),
domain fixtures passing the production checks, and automotive defaults unchanged. No network, no paid calls, no video render."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.branding import LEGACY, all_brand_labels, branding, for_topic  # noqa: E402
from scripts.youtube_factory.core.fixtures import FIXTURE_DOMAINS, build, load_fixture  # noqa: E402
from scripts.youtube_factory.core.metadata_generic import build_metadata, thumbnail_input  # noqa: E402
from scripts.youtube_factory.core.profiles import load_profile, validate_all  # noqa: E402
from scripts.youtube_factory.core.visual_qc import layout_diversity, visual_qc  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError  # noqa: E402

SCRIPT = {"sections": [{"id": "hook", "title": "The question", "scenes": [{"sentences": [{"text": "Wi-Fi devices take turns on a shared channel."},
                                                                                            {"text": "More devices means more waiting."}]}]},
                       {"id": "end", "title": "The answer", "scenes": [{"sentences": [{"text": "Crowding is the usual cause."}]}]}]}


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp())
    for d in ("profiles", "themes"):
        shutil.copytree(ROOT / d, tmp / d)
    (tmp / "data").mkdir()
    shutil.copytree(ROOT / "data" / "research_policies", tmp / "data" / "research_policies")
    for f in ("source_policy.json", "model_prices.json", "safety_rules.json"):
        shutil.copy(ROOT / "data" / f, tmp / "data" / f)
    (tmp / "projects").mkdir()
    return tmp


class BrandingTests(unittest.TestCase):
    def test_automotive_branding_is_the_original_channel(self):
        b = branding(load_profile(ROOT, "automotive"))
        self.assertEqual(b["channel_name"], "Before You Replace It")
        self.assertEqual(b["brand_label"], "BEFORE YOU REPLACE IT")
        self.assertEqual(b["visual_theme"], "automotive_dark")
        self.assertEqual(for_topic(ROOT, {"question": "legacy project, no domain"}), LEGACY)

    def test_test_brands_per_profile(self):
        labels = all_brand_labels(ROOT)
        expected = {"technology": "TECH EXPLAINED", "science": "SCIENCE EXPLAINED", "history": "HISTORY EXPLAINED",
                    "personal_finance": "MONEY EXPLAINED", "general_education": "EXPLAINED"}
        for pid, label in expected.items():
            self.assertEqual(labels[pid], label)
            self.assertNotIn("REPLACE", label)
        self.assertEqual(len(set(labels.values())), len(labels))

    def test_validate_profiles_passes_and_detects_problems(self):
        results = validate_all(ROOT)
        self.assertTrue(all(r["ok"] for r in results.values()), {k: r["problems"] for k, r in results.items() if not r["ok"]})
        root = make_root()
        try:
            p = json.loads((root / "profiles" / "science.json").read_text(encoding="utf-8"))
            p["branding"]["visual_theme"] = "no_such_theme"
            p["branding"]["thumbnail_style"] = "automotive_legacy"
            p["visuals"]["preferred_types"].append("hologram")
            (root / "profiles" / "science.json").write_text(json.dumps(p), encoding="utf-8")
            bad = validate_all(root)["science"]
            self.assertFalse(bad["ok"])
            text = " ".join(bad["problems"])
            for needle in ("no_such_theme", "automotive_legacy", "hologram"):
                self.assertIn(needle, text)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ThumbnailTests(unittest.TestCase):
    def render(self, cfg):
        from scripts.youtube_factory.thumbnail_generic import render_thumbnail_generic
        out = Path(tempfile.mkdtemp()) / "t.png"
        try:
            return render_thumbnail_generic({"thumbnail": cfg}, out), out
        finally:
            pass

    def test_every_style_renders_clean(self):
        from PIL import Image
        from scripts.youtube_factory.thumbnail_generic import STYLES
        for style in STYLES:
            cfg = {"engine": "generic", "style": style, "headline": "Why Is the Sky Blue?", "subtext": "Scattered light"}
            if style == "statistic_focal":
                cfg = {"engine": "generic", "style": style, "headline": "Credit Utilization", "value": "30%"}
            res, out = self.render(cfg)
            self.assertEqual(res["errors"], [], style)
            self.assertLessEqual(res["text_ideas"], 2)
            self.assertEqual(Image.open(out).size, (1280, 720))
            shutil.rmtree(out.parent, ignore_errors=True)

    def test_a_long_headline_alone_may_use_a_fourth_line(self):
        res, out = self.render({"engine": "generic", "style": "subject_headline", "headline": "What Is the Fastest Production Supercar"})
        self.assertEqual((res["errors"], res["text"][0]["lines"]), ([], 4))
        res, out = self.render({"engine": "generic", "style": "subject_headline", "headline": "Why Is the Sky Blue?"})
        self.assertLessEqual(res["text"][0]["lines"], 3)   # headlines that fit keep their layout
        shutil.rmtree(out.parent, ignore_errors=True)

    def test_rules_are_enforced(self):
        res, out = self.render({"style": "statistic_focal", "headline": "Credit Utilization", "subtext": "Explained", "value": "30%"})
        self.assertTrue(any("text ideas" in e for e in res["errors"]))
        res, _ = self.render({"style": "subject_headline", "headline": "one two three four five six seven eight"})
        self.assertTrue(any("words" in e for e in res["errors"]))
        res, _ = self.render({"style": "subject_headline", "headline": "Why Cats Purr", "footer": "SUBSCRIBE NOW"})
        self.assertTrue(any("footer" in e for e in res["errors"]))
        res, _ = self.render({"style": "subject_headline", "headline": "Why Cats Purr", "subline": "typo key"})
        self.assertTrue(any("unknown thumbnail keys" in w for w in res["warnings"]))

    def test_thumbnail_input_uses_profile_style_and_idea_words(self):
        t = thumbnail_input("Why does Wi-Fi actually slow down at night?", load_profile(ROOT, "technology"))
        self.assertEqual(t["engine"], "generic")
        self.assertEqual(t["style"], "concept_diagram")
        self.assertLessEqual(len(t["headline"].split()), 7)  # Phase 8.4: 2-5 preferred, grammar wins; 7 = thumbnail engine hard limit
        self.assertNotIn("actually", t["headline"].lower())

    def test_automotive_thumbnail_engine_untouched(self):
        import hashlib
        src = (ROOT / "scripts" / "youtube_factory" / "thumbnail_v2.py").read_bytes()
        backup = ROOT / "backups" / "phase8_pre_20261009_201143" / "scripts" / "youtube_factory" / "thumbnail_v2.py"
        if backup.exists():
            self.assertEqual(hashlib.sha256(src).hexdigest(), hashlib.sha256(backup.read_bytes()).hexdigest())


class MetadataTests(unittest.TestCase):
    def test_generic_metadata(self):
        prof = load_profile(ROOT, "technology")
        meta = build_metadata(idea="Why Wi-Fi slows down at night", profile=prof, script=SCRIPT, sources=[{"title": "RFC", "url": "https://example.org/rfc"}])
        self.assertEqual(meta["titles"][0], "Why Wi-Fi slows down at night")
        self.assertEqual(meta["category_id"], "28")
        self.assertEqual(meta["brand_label"], "TECH EXPLAINED")
        self.assertIn("Wi-Fi devices take turns on a shared channel.", meta["description"])
        self.assertIn("https://example.org/rfc", meta["description"])
        self.assertIn("synthetic (text-to-speech) voice", meta["description"])
        self.assertEqual([c["start_seconds"] for c in meta["chapters"]][0], 0)
        self.assertLessEqual(len(meta["tags"]), 12)
        self.assertEqual(meta["publish"]["privacy"], "private")
        self.assertNotIn("before you replace it", json.dumps(meta).lower())
        self.assertFalse(meta["fixture"])

    def test_fixture_metadata_is_marked(self):
        meta = build_metadata(idea="Why cats purr", profile=load_profile(ROOT, "general_education"), script=SCRIPT, sources=[], fixture=True)
        self.assertTrue(all(t.startswith("[TEST FIXTURE]") for t in meta["titles"]))
        self.assertIn("NON-PUBLISHABLE TEST FIXTURE", meta["description"])

    def test_no_invented_words_in_tags(self):
        meta = build_metadata(idea="Why Wi-Fi slows down at night", profile=load_profile(ROOT, "technology"), script=SCRIPT, sources=[])
        corpus = ("Why Wi-Fi slows down at night " + " ".join(st["text"] for sec in SCRIPT["sections"] for sc in sec["scenes"] for st in sc["sentences"])).lower()
        for tag in meta["tags"]:
            for word in tag.split():
                self.assertIn(word, corpus)


class PlaceholderTests(unittest.TestCase):
    def test_production_refuses_placeholders_fixture_mode_allows(self):
        from scripts.youtube_factory.pipeline_v2 import unresolved_placeholders
        spec = {"scenes": [{"id": "s1", "visual": {"type": "callout"}}, {"id": "s2", "visual": {"type": "image_placeholder", "description": "x"}}]}
        self.assertEqual(unresolved_placeholders(spec), ["s2"])
        root = make_root()
        try:
            content = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
            content["id"] = "phase8_placeholder_guard"
            content["scenes"][1]["visual"] = {"type": "image_placeholder", "description": "x"}
            path = root / "c.json"
            path.write_text(json.dumps(content), encoding="utf-8")
            from scripts.youtube_factory.pipeline import PipelineError
            from scripts.youtube_factory.pipeline_v2 import run_pipeline_v2
            with self.assertRaises(PipelineError) as ctx:
                run_pipeline_v2(project_root=root, content_path=path)
            self.assertIn("placeholder", str(ctx.exception).lower())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_visual_qc_placeholder_severity(self):
        spec = {"series": "TECH EXPLAINED", "scenes": [{"id": "s1", "captions": ["a"], "visual": {"type": "image_placeholder", "description": "x"}}]}
        qc_prod = visual_qc(spec, {"checks": {"thumbnail": {"engine": "generic"}}}, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels={}, fixture_mode=False)
        qc_fix = visual_qc(spec, {"checks": {"thumbnail": {"engine": "generic"}}}, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels={}, fixture_mode=True)
        self.assertFalse(qc_prod["passed"])
        self.assertTrue(qc_fix["passed"])
        self.assertTrue(any("placeholder" in w for w in qc_fix["warnings"]))


class VisualQCTests(unittest.TestCase):
    def spec(self, types, series="TECH EXPLAINED", **extra):
        return {"series": series, "title": "t", "scenes": [{"id": f"s{i}", "headline": "h", "captions": ["c"], "visual": {"type": t, "statement": "x", "nodes": [{"text": "x"}], "events": [{"text": "x"}], "quote": "x", **extra}} for i, t in enumerate(types)]}

    def test_layout_diversity(self):
        ok = layout_diversity(self.spec(["timeline", "quote_card", "process_flow", "callout"]))
        self.assertTrue(ok["ok"])
        # process_flow, cause_effect and sequence are all the Flow layout
        bad = layout_diversity(self.spec(["process_flow", "cause_effect", "sequence", "callout"]))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["top_layout"], "Flow")
        qc = visual_qc(self.spec(["process_flow", "cause_effect", "sequence", "callout"]), {"checks": {"thumbnail": {"engine": "generic"}}}, profile_id="technology",
                       brand_label="TECH EXPLAINED", all_brand_labels={}, fixture_mode=True)
        self.assertTrue(qc["passed"])  # review metric only
        self.assertTrue(any("layout overuse" in w for w in qc["warnings"]))

    def test_brand_and_automotive_leaks(self):
        labels = all_brand_labels(ROOT)
        pq = {"checks": {"thumbnail": {"engine": "generic"}}}
        wrong_series = visual_qc(self.spec(["callout"], series="BEFORE YOU REPLACE IT"), pq, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)
        self.assertFalse(wrong_series["passed"])
        other = self.spec(["callout"])
        other["scenes"][0]["headline"] = "Science Explained"
        self.assertFalse(visual_qc(other, pq, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)["passed"])
        legacy_art = visual_qc(self.spec(["weak_battery"]), pq, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)
        self.assertFalse(legacy_art["passed"])
        old_thumb = visual_qc(self.spec(["callout"]), {"checks": {"thumbnail": {"engine": "v2"}}}, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)
        self.assertFalse(old_thumb["passed"])
        sub = self.spec(["callout"])
        sub["scenes"][0]["subhead"] = "Before you replace anything"
        self.assertFalse(visual_qc(sub, pq, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)["passed"])
        clean = visual_qc(self.spec(["callout"]), pq, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels=labels, fixture_mode=True)
        self.assertTrue(clean["passed"], clean["errors"])

    def test_empty_visual_payload_fails(self):
        spec = {"series": "TECH EXPLAINED", "scenes": [{"id": "s1", "captions": ["c"], "visual": {"type": "checklist", "items": [{"text": "wrong key"}]}}]}
        qc = visual_qc(spec, {"checks": {"thumbnail": {"engine": "generic"}}}, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels={}, fixture_mode=True)
        self.assertFalse(qc["passed"])
        self.assertIn("steps", " ".join(qc["errors"]))

    def test_missing_captions_fail(self):
        spec = self.spec(["callout"])
        spec["scenes"][0]["captions"] = []
        self.assertFalse(visual_qc(spec, {"checks": {"thumbnail": {"engine": "generic"}}}, profile_id="technology", brand_label="TECH EXPLAINED", all_brand_labels={}, fixture_mode=True)["passed"])


class ThemeWorkerTests(unittest.TestCase):
    def test_spawned_render_workers_receive_the_active_theme(self):
        import subprocess
        from scripts.youtube_factory.core.themes import ENV_PALETTE, apply_theme, load_theme
        probe = "from scripts.youtube_factory.core.themes import activate_from_env; activate_from_env(); from scripts.youtube_factory import gfx; print(list(gfx.BG_TOP))"
        def child():
            return json.loads(subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True, check=True).stdout)
        default = child()
        self.assertEqual(default, load_theme(ROOT, "automotive_dark")["palette"]["BG_TOP"])  # no theme active: original palette
        with apply_theme(ROOT, "clean_documentary"):
            self.assertEqual(child(), load_theme(ROOT, "clean_documentary")["palette"]["BG_TOP"])
        self.assertNotIn(ENV_PALETTE, __import__("os").environ)
        self.assertEqual(child(), default)


class SubheadTests(unittest.TestCase):
    def test_generic_subheads_only_for_domain_projects(self):
        from scripts.youtube_factory.phase3.onscreen import GENERIC_SUBHEAD, apply_cards
        def script():
            return {"sections": [{"id": "hook", "kind": "hook", "title": "Q", "scenes": [{"sentences": [{"text": "A question."}]}]}]}
        legacy = script()
        apply_cards(legacy, {"hook/scene1": {"type": "callout", "statement": "A question."}})
        self.assertEqual(legacy["sections"][0]["scenes"][0]["subhead"], "Before you replace anything")  # automotive default unchanged
        generic = script()
        apply_cards(generic, {"hook/scene1": {"type": "callout", "statement": "A question."}}, kind_subheads=GENERIC_SUBHEAD)
        self.assertEqual(generic["sections"][0]["scenes"][0]["subhead"], "The question")


class FixtureTests(unittest.TestCase):
    def test_fixtures_are_marked_and_cover_all_domain_types(self):
        from scripts.youtube_factory.scenes_domain import DOMAIN_TYPES
        used = set()
        for d in FIXTURE_DOMAINS:
            fx = load_fixture(ROOT, d)
            self.assertTrue(fx["fixture"])
            self.assertFalse(fx["publishable"])
            self.assertIn("NON-PUBLISHABLE", fx["notice"])
            used |= {sc["visual"]["type"] for sec in fx["sections"] for sc in sec["scenes"]}
            words = sum(len(st["text"].split()) for sec in fx["sections"] for sc in sec["scenes"] for st in sc["sentences"])
            self.assertTrue(95 <= words <= 170, (d, words))
        self.assertEqual(set(DOMAIN_TYPES) - used, set())

    def test_fixtures_pass_production_checks_except_test_placeholder(self):
        from scripts.youtube_factory.phase3.checks import run_checks
        from scripts.youtube_factory.phase3.onscreen import GENERIC_SUBHEAD, apply_cards
        for d in FIXTURE_DOMAINS:
            fx = load_fixture(ROOT, d)
            script, pack, cards, heads = build(ROOT, fx)
            apply_cards(script, cards, heads, kind_subheads=GENERIC_SUBHEAD)
            blocks = [f for f in run_checks(script, pack, ROOT, None) if f.severity == "block"]
            self.assertEqual([f.kind for f in blocks if f.kind != "placeholder_visual"], [], d)
            self.assertTrue(all(c.method == "TEST_ONLY_fixture" for c in pack.claims))
            div = layout_diversity({"scenes": [sc for sec in script["sections"] for sc in sec["scenes"]]})
            self.assertTrue(div["ok"], (d, div))

    def test_fixtures_invisible_to_duplicates_and_queue(self):
        from scripts.youtube_factory.core.ideas import IdeaQueue, existing_ideas, find_duplicates
        root = make_root()
        try:
            shutil.copytree(ROOT / "fixtures" / "domain_render", root / "fixtures" / "domain_render", ignore=shutil.ignore_patterns("output"))
            self.assertEqual(find_duplicates(root, "Why the sky is blue"), [])
            self.assertEqual(existing_ideas(root), [])
            self.assertEqual(IdeaQueue(root).ideas, [])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_publish_refuses_fixtures(self):
        from scripts.youtube_factory.core.ideas import new_idea
        from scripts.youtube_factory.core.pipeline import FIXTURE_MARKER, package_ready_for_review, publish
        from scripts.youtube_factory.phase3.config import Settings
        root = make_root()
        try:
            p = new_idea(root, "Why does the sky look blue during the day?")
            src = root / "v.txt"
            src.write_text("x", encoding="utf-8")
            package_ready_for_review(p.path("ready_for_review"), {"narration": src}, fixture=True, publish_hint="")
            self.assertTrue((p.path("ready_for_review") / FIXTURE_MARKER).exists())
            calls = []
            with self.assertRaises(ApprovalError) as ctx:
                publish(Settings(root=root), p.slug, confirm=True, runner=lambda *a, **k: calls.append(a))
            self.assertIn("FIXTURE", str(ctx.exception))
            self.assertEqual(calls, [])
            with self.assertRaises(ApprovalError):
                publish(Settings(root=root), "../fixtures/domain_render", confirm=True, runner=lambda *a, **k: calls.append(a))
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
