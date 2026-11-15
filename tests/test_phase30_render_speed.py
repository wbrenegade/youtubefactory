"""Phase 30: faster renders with identical frames. The layout probe records text boxes without rasterizing glyphs, letterboxed
photos reuse the previous frame while their size is unchanged, and the encoder uses x264 veryfast."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def legacy_renderer():
    from scripts.youtube_factory.renderer_v2 import VideoRenderer

    spec = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    scenes = []
    for s in spec["scenes"]:
        scenes.append({"id": s["id"], "duration": 9.0, "sentences": [(0.3, 8.6, s.get("narration") or "x")]})
    return VideoRenderer({"video_spec": spec, "fps": 30, "scenes": scenes}), spec


class ProbeTests(unittest.TestCase):
    def test_measure_only_probe_records_the_same_text_boxes_and_camera(self):
        from scripts.youtube_factory import gfx

        fast, spec = legacy_renderer()
        real_init = gfx.Canvas.__init__

        def drawing_init(self, *a, measure_only=False, **kw):   # the old behaviour: every probe rasterizes its glyphs
            real_init(self, *a, measure_only=False, **kw)

        with mock.patch.object(gfx.Canvas, "__init__", drawing_init):
            slow, _ = legacy_renderer()
            slow_rts = [slow.runtime(i) for i in range(len(spec["scenes"]))]
        for i, old in enumerate(slow_rts):
            new = fast.runtime(i)
            self.assertEqual([(r.text, r.rect.tuple(), r.appear, r.vanish, r.fits) for r in new.report.stage_text],
                             [(r.text, r.rect.tuple(), r.appear, r.vanish, r.fits) for r in old.report.stage_text], spec["scenes"][i]["id"])
            self.assertEqual(new.cam_states, old.cam_states)

    def test_text_bounds_without_drawing_match_drawn_bounds(self):
        from PIL import Image, ImageDraw

        from scripts.youtube_factory.layout import draw_text_lines, fit_text

        fitted = fit_text("Brake rotors warp less often than people think", family="display", max_width=500, max_height=300, max_size=48,
                          min_size=20, max_lines=3)
        for align in ("left", "center", "right"):
            drawn = draw_text_lines(ImageDraw.Draw(Image.new("RGBA", (1200, 800))), fitted, (40, 30), (255, 255, 255, 255), align=align, box_width=600, scale=2.0)
            self.assertEqual(draw_text_lines(None, fitted, (40, 30), (255, 255, 255, 255), align=align, box_width=600, scale=2.0).tuple(), drawn.tuple())


class LetterboxCacheTests(unittest.TestCase):
    def test_reused_frames_are_identical_to_fresh_ones(self):
        from PIL import Image

        from scripts.youtube_factory.visuals import compositor as C

        src = Image.effect_noise((900, 1400), 60).convert("RGB")
        bg = Image.effect_noise((1280, 720), 30).convert("RGB")
        for zoom in (1.0, 1.0001, 1.0002, 1.01, 1.0101, 1.03, 1.05):
            cached = C._letterbox(src, bg, 1280, 720, zoom)
            C._LETTERBOX_LAST.clear()
            fresh = C._letterbox(src, bg, 1280, 720, zoom)
            self.assertEqual(cached.tobytes(), fresh.tobytes(), zoom)

    def test_a_new_photo_is_never_served_from_the_cache(self):
        from PIL import Image

        from scripts.youtube_factory.visuals import compositor as C

        bg = Image.new("RGB", (640, 360), (10, 10, 10))
        a, b = Image.new("RGB", (300, 600), (255, 0, 0)), Image.new("RGB", (300, 600), (0, 0, 255))
        self.assertNotEqual(C._letterbox(a, bg, 640, 360, 1.0).tobytes(), C._letterbox(b, bg, 640, 360, 1.0).tobytes())

    def test_returned_frames_are_independent_copies(self):
        from PIL import Image

        from scripts.youtube_factory.visuals import compositor as C

        src, bg = Image.new("RGB", (300, 600), (200, 50, 50)), Image.new("RGB", (640, 360), (0, 0, 0))
        first = C._letterbox(src, bg, 640, 360, 1.0)
        first.paste((0, 255, 0), (0, 0, 640, 360))
        self.assertNotEqual(C._letterbox(src, bg, 640, 360, 1.0).getpixel((320, 180)), (0, 255, 0))


class EncoderSettingsTests(unittest.TestCase):
    def test_veryfast_preset_and_worker_count(self):
        src = (ROOT / "scripts" / "youtube_factory" / "renderer_v2.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("YTF_X264_PRESET", "veryfast")', src)
        self.assertIn('"-crf", "18"', src)
        self.assertIn("max(2, min(10, (os.cpu_count() or 2) - 1))", src)


if __name__ == "__main__":
    unittest.main()
