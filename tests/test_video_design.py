"""2026-12-24: custom video designs (core/design.py): the customer's colours, fonts and layout on top of a look."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.core import design as D  # noqa: E402
from scripts.youtube_factory.core.themes import active_style, apply_theme, list_themes, load_theme  # noqa: E402

LIGHT = {"colors": {"background": "#f7f3ea", "accent": "#ffd400", "text": "#eeeeee"}, "titlePosition": "top", "captions": "clean", "progress": "dots", "tag": "tag"}
DARK = {"colors": {"background": "#2b0a3d", "accent": "#30104a"}, "titlePosition": "right", "pictures": "full", "progress": "none", "tag": "none",
        "chapterLabel": False, "grid": False, "titleSize": "large", "captionSize": "large", "uppercase": True, "corners": "square"}


class DesignRulesTests(unittest.TestCase):
    def test_normalize_keeps_known_choices_and_refuses_bad_ones(self) -> None:
        self.assertIsNone(D.normalize(None))
        self.assertIsNone(D.normalize({"unknown": 1}))
        self.assertEqual(D.normalize({"titleFont": "bebas", "x": 1, "grid": False, "colors": {"accent": "#FFAA00", "y": "z"}}),
                         {"titleFont": "bebas", "grid": False, "colors": {"accent": "#ffaa00"}})
        for bad in ({"titleFont": "../../etc/passwd"}, {"bodyFont": "bebas"}, {"grid": "yes"}, {"colors": {"accent": "red"}}, {"colors": [1]}, {"captions": "huge"},
                    {"colors": {"text": "#ffffff\n"}}, {"corners": ["soft"]}):
            with self.assertRaises(ValueError, msg=str(bad)):
                D.normalize(bad)

    def test_every_look_can_be_opened_in_the_editor(self) -> None:
        for tid in list_themes(ROOT):
            start = D.design_of(load_theme(ROOT, tid))
            self.assertEqual(D.normalize(start), start, tid)

    def test_any_colours_stay_readable(self) -> None:
        shades = ("#000000", "#ffffff", "#808080", "#ff0000", "#ffff00", "#0000ff", "#7a7a20", "#f7f3ea")
        base = load_theme(ROOT, "dark_tech")["palette"]
        for bg in shades:
            for other in shades:
                pal, light = D.palette_for(base, {"background": bg, "background2": other, "panel": other, "accent": other, "accent2": bg, "text": other})
                for surface in ("BG_TOP", "BG_BOTTOM", "CARD"):
                    self.assertGreaterEqual(D.contrast(pal["INK"], pal[surface]), 4.5, (bg, other, surface))
                    self.assertGreaterEqual(D.contrast(pal["BLUE"], pal[surface]), 3.5, (bg, other, surface))
                self.assertEqual(light, D.is_light(pal["BG_TOP"]))
                self.assertGreaterEqual(D.contrast(D.on_accent(pal["BLUE"]), pal["BLUE"]), 4.0)

    def test_no_design_leaves_the_look_alone_and_a_design_is_undone_after_the_render(self) -> None:
        from scripts.youtube_factory import gfx

        theme = load_theme(ROOT, "ocean_depths")
        self.assertIs(D.themed(theme, None), theme)
        before = gfx.BG_TOP
        with apply_theme(ROOT, "ocean_depths", D.normalize(DARK)):
            self.assertEqual(gfx.BG_TOP, (0x2B, 0x0A, 0x3D))
            st = active_style()
            self.assertEqual((st["side"], st["stage"], st["radius"], st["grid"]), ("right", "full", 3, False))
        self.assertEqual(gfx.BG_TOP, before)
        self.assertEqual(theme, load_theme(ROOT, "ocean_depths"))


class DesignRenderTests(unittest.TestCase):
    def runtimes(self, design):
        from scripts.youtube_factory.qc import QCReport, check_layout
        from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer

        from scripts.youtube_factory.core.fixtures import prepare
        from scripts.youtube_factory.phase3.storyboard import to_render_content

        p = prepare(ROOT, "science")
        content = to_render_content(p["board"], video_id="x", title="t", thumbnail=p["thumb"], series="FACEFREE", root=ROOT)
        scenes = [{"id": sc["id"], "duration": 6.0, "sentences": [(0.3, 5.5, sc["narration"])]} for sc in content["scenes"]]
        with apply_theme(ROOT, "dark_tech", D.normalize(design)):
            v = VideoRenderer({"video_spec": content, "fps": 10, "scenes": scenes})
            rts = [v.runtime(i) for i in range(len(scenes))]
            report = QCReport()
            check_layout(report, rts, 10, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
            frame = rts[0].render(4.0, v.background)
        return report.errors, rts, frame

    def test_designs_pass_the_layout_checks_and_change_the_frame(self) -> None:
        plain_errors, plain, a = self.runtimes(None)
        light_errors, light, b = self.runtimes(LIGHT)
        dark_errors, dark, c = self.runtimes(DARK)
        self.assertEqual((plain_errors, light_errors, dark_errors), ([], [], []))
        self.assertTrue(any(rt.layout == "wide" for rt in light))                      # title on top
        self.assertFalse(any(rt.layout == "wide" for rt in plain))
        owners = {r.owner for rt in dark for r in rt.report.screen_text}
        self.assertFalse({"kicker", "topbar"} & owners)                                # both switched off
        self.assertEqual(b.convert("RGB").getpixel((4, 1000))[0] > 200, True)
        self.assertEqual(len({x.tobytes() for x in (a, b, c)}), 3)

    def test_unreached_progress_segments_are_faint_in_the_finished_video(self) -> None:
        _e, rts, frame = self.runtimes(None)
        x, w = rts[0].seg_geom[-1]
        from scripts.youtube_factory.renderer_v2 import TOPBAR

        self.assertLess(max(frame.convert("RGB").getpixel((int(x + w / 2), int(TOPBAR.cy)))), 110)   # was solid white

    def test_covers_stay_readable_on_light_and_mid_backgrounds(self) -> None:
        import tempfile

        from scripts.youtube_factory.thumbnail_generic import render_thumbnail_generic

        with tempfile.TemporaryDirectory() as d:
            for bg in ("#ffffff", "#f7c948", "#7a7a7a", "#c2185b", "#101418"):
                with apply_theme(ROOT, "dark_tech", D.normalize({"colors": {"background": bg, "background2": bg, "accent": "#ff6600"}})):
                    qc = render_thumbnail_generic({"thumbnail": {"engine": "generic", "headline": "WHY CHASES END"}}, Path(d) / "c.png")
                self.assertEqual(qc["errors"], [], bg)


class DesignFallbackTests(unittest.TestCase):
    def test_a_design_that_does_not_fit_is_trimmed_not_fatal(self) -> None:
        from unittest import mock

        from scripts.youtube_factory.core import pipeline as P

        logs, said = [], []
        project = SimpleNamespace(read=lambda name: {"targets": {"wpm": 150}} if name == "script.json" else {},
                                  logger=lambda: SimpleNamespace(warning=lambda *a: logs.append(a)))
        design = {"colors": {"accent": "#ff0000"}, "titleFont": "comfortaa", "titlePosition": "top", "corners": "round"}
        # fails while the title font is used
        with mock.patch("scripts.youtube_factory.phase3.workflow.layout_preflight", lambda *a: ["too wide"] if active_style()["fonts"].get("display") else []):
            out = P.usable_design(SimpleNamespace(root=ROOT), project, "dark_tech", design, said.append)
        self.assertEqual(out, {"colors": {"accent": "#ff0000"}, "corners": "round"})
        self.assertEqual(len(said), 1)
        with mock.patch("scripts.youtube_factory.phase3.workflow.layout_preflight", lambda *a: []):
            self.assertEqual(P.usable_design(SimpleNamespace(root=ROOT), project, "dark_tech", design, said.append), design)
        self.assertIsNone(P.usable_design(SimpleNamespace(root=ROOT), project, "dark_tech", None, said.append))


class DesignSaasTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("design@example.com")

    def run_for(self, topic_id: str):
        from saas.jobs import JobRun
        from saas.models import GenerationJob, Topic, Workspace

        with self.env.platform.db.session() as s:
            t = s.get(Topic, topic_id)
            ws = s.get(Workspace, t.workspace_id)
            job = GenerationJob(workspace_id=ws.id, topic_id=t.id, kind="generate", state="RUNNING", idempotency_key=f"k-{topic_id}", attempt_id="a", lease_owner="w")
            s.add(job)
            s.flush()
            jid = job.id
        return JobRun(self.env.platform, jid, "a", "w")

    def test_topic_design_round_trip_and_bad_input(self) -> None:
        r = self.c.post("/api/topics", json={"title": "Why do cats purr so loudly?", "style": "dark_tech", "design": {**LIGHT, "junk": 1}})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["design"], D.normalize(LIGHT))
        self.assertEqual(self.c.post("/api/topics", json={"title": "Why do cats purr softly?", "design": {"titleFont": "nope"}}).status_code, 422)
        r = self.c.put(f"/api/topics/{r.json()['id']}/style", json={"style": None, "design": None})
        self.assertEqual((r.json()["style"], r.json()["design"]), (None, None))
        d = self.c.get("/api/styles").json()
        self.assertEqual({f["id"] for f in d["fonts"]}, set(D.FONTS))
        self.assertTrue(all(x["design"]["colors"] for x in d["styles"]))
        p = self.c.post("/api/designs/preview", json={"style": "dark_tech", "design": LIGHT})
        self.assertTrue(p.json()["colors"]["light"])
        self.assertNotEqual(p.json()["colors"]["text"], "#eeeeee")   # pale text on a pale background is adjusted

    def test_saved_designs_default_and_isolation(self) -> None:
        a = self.c.post("/api/designs", json={"name": "Mine", "style": "dark_tech", "design": DARK, "makeDefault": True})
        self.assertEqual(a.status_code, 201, a.text)
        did = a.json()["id"]
        again = self.c.post("/api/designs", json={"name": " mine ", "style": None, "design": LIGHT}).json()
        self.assertEqual((again["id"], len(again["saved"]), again["defaultId"]), (did, 1, did))   # same name replaces it and stays the default
        self.assertEqual(self.c.post("/api/designs", json={"name": "Empty", "design": {}}).status_code, 422)
        other = self.env.signup("other@example.com")
        self.assertEqual(other.get("/api/designs").json()["saved"], [])
        self.assertEqual(other.put("/api/designs/default", json={"id": did}).status_code, 404)
        self.assertEqual(other.delete(f"/api/designs/{did}").status_code, 404)

        plain = self.c.post("/api/topics", json={"title": "Why do dogs bark at night?"}).json()["id"]
        look = self.c.post("/api/topics", json={"title": "Why do owls hoot at dusk?", "style": "dark_tech"}).json()["id"]
        own = self.c.post("/api/topics", json={"title": "Why do frogs croak in spring?", "style": "arctic_steel", "design": DARK}).json()["id"]
        run = self.run_for(plain)
        self.assertEqual((run.style, run.design), (None, D.normalize(LIGHT)))              # nothing picked: the default design
        run = self.run_for(look)
        self.assertEqual((run.style, run.design), ("dark_tech", None))                     # a picked look wins over the default
        run = self.run_for(own)
        self.assertEqual((run.style, run.design), ("arctic_steel", D.normalize(DARK)))
        self.assertEqual(self.c.delete(f"/api/designs/{did}").json(), {"saved": [], "defaultId": None, "max": 20})

    def test_series_episodes_use_the_series_design(self) -> None:
        from saas import series as SR
        from saas.models import AutomationProfile, Channel

        cfg = SR.normalize_settings({"theme": "Roman roads", "count": 3, "style": "dark_tech", "design": DARK})
        self.assertEqual(SR.normalize_settings({"count": 4}, cfg)["design"], D.normalize(DARK))
        self.assertIsNone(SR.normalize_settings({"design": None}, cfg)["design"])
        with self.assertRaises(ValueError):
            SR.normalize_settings({"design": {"corners": "wavy"}}, cfg)
        with self.env.platform.db.session() as s:
            from saas.models import Workspace
            from sqlalchemy import select

            ws = s.scalar(select(Workspace).limit(1))
            ch = Channel(workspace_id=ws.id, title="C", youtube_channel_id="UCx", status="connected")
            s.add(ch)
            s.flush()
            p = AutomationProfile(workspace_id=ws.id, channel_id=ch.id, name="Rome", enabled=False, ready_buffer=0, schedule={}, topic_strategy="SERIES", series=cfg, publishing={})
            s.add(p)
            s.flush()
            t = SR.next_topic(s, p, ch)
            self.assertEqual((t.style, t.design), ("dark_tech", D.normalize(DARK)))
            p.series = SR.normalize_settings({"style": None, "design": None}, cfg)
            self.assertEqual((SR.next_topic(s, p, ch).style, SR.next_topic(s, p, ch).design), (None, None))


if __name__ == "__main__":
    unittest.main()
