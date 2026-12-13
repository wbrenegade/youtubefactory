"""2026-11-28: narrator choice + pace, the customer's own cloned voice (fal.ai Chatterbox), per-look frames (fonts, layout side,
captions, progress bar, tags), picture covers, research-gap narration and comma-split flow cards."""

from __future__ import annotations

import io
import json
import math
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def tone_wav(seconds: float, rate: int = 16000) -> bytes:
    """A spoken-like test recording: a warbling tone with short gaps (no silence-only file)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(seconds * rate)):
            t = i / rate
            amp = 0.4 if (t % 1.0) < 0.8 else 0.0
            frames += struct.pack("<h", int(32767 * amp * math.sin(2 * math.pi * (180 + 40 * math.sin(3 * t)) * t)))
        w.writeframes(bytes(frames))
    return buf.getvalue()


class NarrationChoiceTests(unittest.TestCase):
    def test_paces_and_narrators_become_the_topic_override(self) -> None:
        from scripts.youtube_factory.core.voices import narration_override

        self.assertEqual(narration_override(None, None), {"speed": 1.2, "pause_multiplier": 0.45, "voice": "am_michael"})
        self.assertEqual(narration_override("kokoro:af_heart", "brisk"), {"speed": 1.32, "pause_multiplier": 0.35, "voice": "af_heart"})
        self.assertEqual(narration_override("kokoro:not_a_voice", "relaxed")["voice"], "am_michael")
        self.assertEqual(narration_override("clone:abc", None)["voice"], "am_michael")   # no sample on the worker: the default narrator
        clone = narration_override("clone:abc", "natural", clone_sample="/w/voices/abc.mp3")
        self.assertEqual((clone["engine"], clone["clone_sample"], clone["clone_id"]), ("fal_chatterbox", "/w/voices/abc.mp3", "abc"))

    def test_tts_config_uses_the_clone_with_kokoro_as_the_fallback(self) -> None:
        from scripts.youtube_factory.core.narration_config import tts_config
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.core.voices import narration_override

        profile = load_profile(ROOT, "general_education")
        plain = tts_config(ROOT, profile, narration_override("kokoro:bm_george", "natural"))
        self.assertEqual((plain["engine"], plain["kokoro"]["voice"], plain["kokoro"]["speed"]), ("kokoro", "bm_george", 1.2))
        self.assertLess(plain["pauses"]["sentence"], profile["narration"]["sentence_pause"] + 0.001)
        cfg = tts_config(ROOT, profile, {**narration_override("clone:v1", "natural", clone_sample="/s.mp3"), "spend_file": "/p/voice_spend.json"})
        self.assertEqual((cfg["engine"], cfg["fallback_engine"]), ("fal_chatterbox", "kokoro"))
        self.assertEqual(cfg["fal_chatterbox"]["sample"], "/s.mp3")
        self.assertEqual(tts_config(ROOT, profile), tts_config(ROOT, profile, None))   # no override: unchanged


class FakeFal:
    def __init__(self, wav: bytes, fail: bool = False):
        self.wav, self.fail, self.submitted = wav, fail, []

    def submit(self, endpoint, payload):
        self.submitted.append((endpoint, payload))
        return {"n": len(self.submitted)}

    def status(self, req):
        return {"status": "FAILED" if self.fail else "COMPLETED"}

    def result(self, req):
        return {"audio": {"url": f"https://cdn.example/{req['n']}.wav"}}

    def http(self, url, **kw):
        return 200, {}, self.wav


class ClonedVoiceEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.sample = self.tmp / "voice.mp3"
        self.sample.write_bytes(b"ID3" + b"\x00" * 4000)

    def test_every_sentence_is_fetched_once_and_charged_before_sending(self) -> None:
        from scripts.youtube_factory.narration import FalChatterboxEngine

        fake = FakeFal(tone_wav(1.5, 24000))
        spend = self.tmp / "voice_spend.json"
        eng = FalChatterboxEngine(sample=self.sample, speed=1.0, spend_file=spend, key="k", client=fake, workers=2)
        eng.prepare(["One sentence here.", "Two sentences here.", "One sentence here."])
        self.assertEqual(len(fake.submitted), 2)
        self.assertTrue(fake.submitted[0][1]["audio_url"].startswith("data:audio/mpeg;base64,"))   # inline, never a public link
        audio, rate = eng.synthesize("Two sentences here.")
        self.assertEqual(rate, 24000)
        self.assertAlmostEqual(audio.size / rate, 1.5, delta=0.05)
        data = json.loads(spend.read_text(encoding="utf-8"))
        self.assertEqual((data["requests"], data["characters"]), (2, len("One sentence here.") + len("Two sentences here.")))
        self.assertAlmostEqual(data["total_usd"], data["characters"] / 1000 * 0.025, places=6)

    def test_pace_speeds_the_clone_up_and_failures_are_still_charged(self) -> None:
        from scripts.youtube_factory.errors import PipelineError
        from scripts.youtube_factory.narration import FalChatterboxEngine

        eng = FalChatterboxEngine(sample=self.sample, speed=1.2, spend_file=None, key="k", client=FakeFal(tone_wav(1.2, 24000)))
        audio, rate = eng.synthesize("Faster please.")
        self.assertAlmostEqual(audio.size / rate, 1.0, delta=0.05)
        spend = self.tmp / "s.json"
        bad = FalChatterboxEngine(sample=self.sample, speed=1.0, spend_file=spend, key="k", client=FakeFal(b"", fail=True))
        with self.assertRaises(PipelineError):
            bad.synthesize("This one fails.")
        self.assertEqual(json.loads(spend.read_text(encoding="utf-8"))["requests"], 1)
        with self.assertRaises(PipelineError):
            FalChatterboxEngine(sample=self.sample, speed=1.0, spend_file=None, key="", client=FakeFal(b""))


class VoiceApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("v@example.com", workspace="V")
        self.ws = self.env.workspace_id(self.c)

    def upload(self, data: bytes, consent: bool = True, name: str = "Me"):
        return self.c.post(f"/api/uploads/voice?name={name}&consent={'true' if consent else 'false'}", content=data, headers={"content-type": "audio/wav"})

    def test_narrators_and_pace_for_every_plan_but_cloning_needs_creator(self) -> None:
        d = self.c.get("/api/voices").json()
        self.assertEqual(d["default"], {"voice": "kokoro:am_michael", "pace": "natural"})
        self.assertGreaterEqual(len(d["narrators"]), 10)
        self.assertFalse(d["canClone"]["allowed"])
        self.assertEqual(self.upload(tone_wav(12)).status_code, 403)
        r = self.c.put("/api/voices/default", json={"voice": "kokoro:bf_emma", "pace": "brisk"})
        self.assertEqual(r.json(), {"voice": "kokoro:bf_emma", "pace": "brisk"})
        self.assertEqual(self.c.put("/api/voices/default", json={"voice": "kokoro:nope"}).status_code, 422)
        t = self.c.post("/api/topics", json={"title": "How do noise cancelling headphones work?", "voice": "kokoro:am_fenrir", "pace": "relaxed"}).json()
        self.assertEqual((t["voice"], t["pace"]), ("kokoro:am_fenrir", "relaxed"))

    def test_own_voice_needs_consent_and_a_real_recording_and_can_be_deleted(self) -> None:
        self.env.set_plan(self.ws, "creator")
        self.assertEqual(self.upload(tone_wav(12), consent=False).status_code, 422)
        self.assertEqual(self.upload(tone_wav(4)).status_code, 422)            # too short
        self.assertEqual(self.upload(b"not audio at all" * 300).status_code, 422)
        r = self.upload(tone_wav(40))
        self.assertEqual(r.status_code, 201, r.text)
        v = r.json()
        self.assertTrue(v["id"].startswith("clone:"))
        self.assertLessEqual(v["seconds"], 30.0)                               # only the first 30 s are kept
        self.assertEqual(self.c.put("/api/voices/default", json={"voice": v["id"], "pace": None}).status_code, 200)
        t = self.c.post("/api/topics", json={"title": "Why is the sky blue during the day?", "voice": v["id"]}).json()
        self.assertEqual(t["voice"], v["id"])
        from saas.models import VoiceClone

        with self.env.platform.db.session() as s:
            row = s.get(VoiceClone, v["id"].split(":", 1)[1])
            self.assertIn("my own voice", row.consent_text)
        self.assertEqual(self.c.delete(f"/api/voices/{v['id']}").status_code, 204)
        d = self.c.get("/api/voices").json()
        self.assertEqual((d["own"], d["default"]["voice"]), ([], "eleven:Brian"))   # a paid plan's default is the premium narrator
        self.assertIsNone(next(x for x in self.c.get("/api/topics").json() if x["id"] == t["id"])["voice"])
        self.assertEqual(self.c.post("/api/topics", json={"title": "Why do cats purr when they are happy?", "voice": v["id"]}).status_code, 422)

    def test_other_workspaces_cannot_use_or_delete_a_voice(self) -> None:
        self.env.set_plan(self.ws, "creator")
        v = self.upload(tone_wav(15)).json()
        other = self.env.signup("o@example.com", workspace="O")
        self.env.set_plan(self.env.workspace_id(other), "creator")
        self.assertEqual(other.put("/api/voices/default", json={"voice": v["id"]}).status_code, 422)
        self.assertEqual(other.delete(f"/api/voices/{v['id']}").status_code, 404)

    def test_microphone_is_allowed_for_the_site_itself(self) -> None:
        self.assertIn("microphone=(self)", self.c.get("/api/voices").headers["permissions-policy"])


class PremiumVoiceTests(unittest.TestCase):
    """2026-12-07: ElevenLabs narrators on fal.ai for paid plans (the Kokoro voices sounded generic)."""

    def test_override_and_tts_config(self) -> None:
        from scripts.youtube_factory.core.narration_config import tts_config
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.core.voices import is_premium, narration_override

        o = narration_override("eleven:Brian", "brisk")
        self.assertEqual((o["engine"], o["eleven_voice"], o["eleven_speed"]), ("fal_elevenlabs", "Brian", 1.15))
        self.assertEqual(narration_override("eleven:NotAVoice", None)["voice"], "am_michael")
        self.assertTrue(is_premium("eleven:Lily"))
        self.assertFalse(is_premium("kokoro:af_heart"))
        cfg = tts_config(ROOT, load_profile(ROOT, "general_education"), {**o, "spend_file": "/p/voice_spend.json"})
        self.assertEqual((cfg["engine"], cfg["fallback_engine"]), ("fal_elevenlabs", "kokoro"))
        self.assertEqual(cfg["fal_elevenlabs"], {"voice": "Brian", "speed": 1.15, "spend_file": "/p/voice_spend.json"})
        clone = tts_config(ROOT, load_profile(ROOT, "general_education"),
                           {**narration_override("clone:v1", None, clone_sample="/s.mp3"), "spend_file": "/p/voice_spend.json"})
        self.assertEqual(clone["fal_chatterbox"]["spend_file"], "/p/voice_spend.json")   # cloned-voice spend now reaches the engine too

    def test_engine_sends_neighbours_and_charges_first(self) -> None:
        from scripts.youtube_factory.narration import FalElevenLabsEngine

        tmp = Path(tempfile.mkdtemp())
        fake = FakeFal(tone_wav(1.0, 24000))
        eng = FalElevenLabsEngine(voice="Liam", speed=1.5, spend_file=tmp / "s.json", key="k", client=fake, workers=1)
        eng.prepare(["First line.", "Second line.", "Third line."])
        bodies = {p["text"]: p for e, p in fake.submitted}
        self.assertTrue(all(e == "fal-ai/elevenlabs/tts/multilingual-v2" for e, _ in fake.submitted))
        self.assertEqual((bodies["Second line."]["previous_text"], bodies["Second line."]["next_text"]), ("First line.", "Third line."))
        self.assertNotIn("previous_text", bodies["First line."])
        self.assertEqual(bodies["First line."]["voice"], "Liam")
        self.assertEqual(bodies["First line."]["speed"], 1.2)   # clamped to ElevenLabs' range
        audio, rate = eng.synthesize("Third line.")
        self.assertAlmostEqual(audio.size / rate, 1.0, delta=0.05)   # no extra tempo change
        data = json.loads((tmp / "s.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(data["total_usd"], data["characters"] / 1000 * 0.10, places=6)

    def test_refused_request_reaches_the_fallback(self) -> None:
        # Production 2026-12-13: fal answered a content-policy refusal with HTTP 422 on the result URL; the transport's own
        # error escaped narrate_scenes' PipelineError catch, so the video stopped instead of switching to the standard voice.
        from scripts.youtube_factory.narration import FalElevenLabsEngine, PipelineError

        class Refusing(FakeFal):
            def result(self, req):
                raise RuntimeError("request failed after 3 attempts: HTTP Error 422: Unprocessable Entity")

        eng = FalElevenLabsEngine(voice="Brian", speed=1.0, spend_file=None, key="k", client=Refusing(tone_wav(1.0, 24000)), workers=2)
        with self.assertRaises(PipelineError):
            eng.prepare(["One line.", "Another line."])

    def test_paid_plans_only(self) -> None:
        from saas_helpers import SaasEnv

        env = SaasEnv()
        self.addCleanup(env.close)
        c = env.signup("p@example.com", workspace="P")
        d = c.get("/api/voices").json()
        self.assertFalse(d["canPremium"]["allowed"])
        self.assertEqual(d["default"]["voice"], "kokoro:am_michael")
        self.assertGreaterEqual(len(d["premium"]), 12)
        self.assertEqual(c.put("/api/voices/default", json={"voice": "eleven:Brian"}).status_code, 403)
        env.set_plan(env.workspace_id(c), "starter")
        d = c.get("/api/voices").json()
        self.assertTrue(d["canPremium"]["allowed"])
        self.assertEqual(d["default"]["voice"], "eleven:Brian")
        self.assertEqual(c.put("/api/voices/default", json={"voice": "eleven:Jessica", "pace": "natural"}).json()["voice"], "eleven:Jessica")
        self.assertEqual(c.put("/api/voices/default", json={"voice": "eleven:Nobody"}).status_code, 422)

    def test_every_narrator_has_a_sample_to_listen_to(self) -> None:
        from scripts.youtube_factory.core.voices import public_narrators, public_premium

        folder = ROOT / "ui" / "frontend" / "public" / "assets" / "voices"
        for v in public_narrators() + public_premium():
            f = folder / (v["id"].replace(":", "_") + ".mp3")
            self.assertTrue(f.is_file() and f.stat().st_size > 10_000, f)

    def test_jobs_pick_the_premium_narrator_only_on_paid_plans(self) -> None:
        from saas.jobs import JobRun
        from saas.models import GenerationJob
        from saas_helpers import SaasEnv

        env = SaasEnv()
        self.addCleanup(env.close)
        c = env.signup("j@example.com", workspace="J")
        ws = env.workspace_id(c)

        def run(title: str, **topic) -> JobRun:
            tid = c.post("/api/topics", json={"title": title, **topic}).json()["id"]
            job = c.post("/api/generate", json={"topicId": tid, "requestId": f"voice-test-{tid}"}).json()
            assert "id" in job, job
            with env.platform.db.session() as s:
                row = s.get(GenerationJob, job["id"])
                row.attempt_id, row.lease_owner = "att", "w"
            jr = JobRun(env.platform, job["id"], "att", "w")
            with env.platform.db.session() as s:
                s.get(GenerationJob, job["id"]).state = "CANCELLED"   # free the slot for the next one
            return jr

        self.assertIsNone(run("Why do cats knead soft blankets?").voice)            # free trial: the standard narrator
        env.set_plan(ws, "creator")
        self.assertEqual(run("Why do dogs tilt their heads at sounds?").voice, "eleven:Brian")
        self.assertEqual(run("Write me a short story about a lighthouse keeper", format="story").voice, "eleven:George")
        self.assertEqual(run("Why is the ocean salty but rivers are not?", voice="kokoro:af_heart").voice, "kokoro:af_heart")


class FrameStyleTests(unittest.TestCase):
    def test_new_looks_have_frames_fonts_and_covers_and_old_looks_stay_classic(self) -> None:
        from scripts.youtube_factory.core.themes import load_theme

        seen = set()
        for p in sorted((ROOT / "themes").glob("*.json")):
            st = load_theme(ROOT, p.stem).get("style") or {}
            if p.stem in ("clean_documentary", "dark_tech", "automotive_dark"):
                self.assertNotIn("fonts", st)
                continue
            self.assertIn(st["side"], ("left", "right"))
            self.assertIn(st["caption"], ("box", "bar", "clean"))
            self.assertIn(st["topbar"], ("segments", "line", "dots"))
            self.assertIn(st["cover"], ("photo_full", "photo_right", "photo_left", "photo_band"))
            self.assertTrue(st["fonts"]["display"])
            seen.add((st["side"], st["caption"], st["topbar"], st["kicker"], st["fonts"]["display"]))
        self.assertEqual(len(seen), 12)   # every newer look has its own combination

    def test_right_side_looks_mirror_the_split_and_fonts_follow_the_look(self) -> None:
        import os

        from scripts.youtube_factory import layout as L
        from scripts.youtube_factory.core.themes import apply_theme
        from scripts.youtube_factory.renderer_v2 import LAYOUTS

        self.assertFalse(LAYOUTS["split_right"]["text"].intersects(LAYOUTS["split_right"]["stage"]))
        self.assertEqual(LAYOUTS["split_right"]["stage"].w, LAYOUTS["split"]["stage"].w)
        with tempfile.TemporaryDirectory() as d:
            shutil_copy = __import__("shutil").copy
            src = next(iter(L._font_index().values()), None) if False else None
            win = Path("C:/Windows/Fonts/arial.ttf")
            if not win.exists():
                self.skipTest("needs a font file to stand in for a look's font")
            shutil_copy(win, Path(d) / "BebasNeue-Bold.otf")
            old = os.environ.get("YTF_FONT_DIRS")
            os.environ["YTF_FONT_DIRS"] = d
            L._FONT_INDEX.clear()
            try:
                with apply_theme(ROOT, "crimson_noir"):
                    self.assertEqual(L.style_font("display"), Path(d) / "BebasNeue-Bold.otf")
                    self.assertIsNone(L.style_font("body"))     # Inter isn't installed here: the built-in body font
                with apply_theme(ROOT, "clean_documentary"):
                    self.assertIsNone(L.style_font("display"))
            finally:
                L._FONT_INDEX.clear()
                if old is None:
                    os.environ.pop("YTF_FONT_DIRS", None)
                else:
                    os.environ["YTF_FONT_DIRS"] = old

    def test_photo_cover_uses_the_videos_picture_and_passes_its_checks(self) -> None:
        from PIL import Image

        from scripts.youtube_factory.core.themes import apply_theme
        from scripts.youtube_factory.thumbnail_generic import render_thumbnail_generic

        with tempfile.TemporaryDirectory() as d:
            pic = Path(d) / "pic.jpg"
            Image.new("RGB", (1600, 900), (180, 170, 160)).save(pic)
            for look, cover in (("crimson_noir", "photo_full"), ("ocean_depths", "photo_right"), ("forest_trail", "photo_left"), ("sunset_boulevard", "photo_band")):
                with apply_theme(ROOT, look):
                    qc = render_thumbnail_generic({"thumbnail": {"engine": "generic", "headline": "BEST CARS TO MODIFY?", "photo": str(pic)}}, Path(d) / f"{look}.png")
                self.assertEqual((qc["cover"], qc["errors"]), (cover, []), look)
            with apply_theme(ROOT, "clean_documentary"):
                qc = render_thumbnail_generic({"thumbnail": {"engine": "generic", "headline": "BEST CARS TO MODIFY?", "photo": str(pic)}}, Path(d) / "c.png")
            self.assertEqual(qc["cover"], "classic")

    def test_cover_photo_needs_a_picture_without_a_credit_line(self) -> None:
        from PIL import Image

        from scripts.youtube_factory.visuals.attach import cover_photo

        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.jpg", Path(d) / "b.jpg"
            Image.new("RGB", (64, 36)).save(a)
            Image.new("RGB", (64, 36)).save(b)
            content = {"scenes": [{"media": {"kind": "image", "path": str(a), "rights": "needs_attribution"}}, {},
                                  {"media": {"kind": "image", "path": str(b), "rights": "approved"}}]}
            self.assertEqual(cover_photo(content, Path(d)), str(b))
            self.assertIsNone(cover_photo({"scenes": content["scenes"][:2]}, Path(d)))


class ScriptCardTests(unittest.TestCase):
    def test_research_gaps_read_aloud_are_blocked(self) -> None:
        from scripts.youtube_factory.phase3.checks import META

        self.assertTrue(META.search("The model year, tires, surface, weather, and complete test conditions are not specified here."))
        self.assertTrue(META.search("Prices were not available in the sources."))
        self.assertFalse(META.search("The cause is not known."))
        self.assertFalse(META.search("Your mechanic will check the sources of the leak."))

    def test_one_sentence_is_never_split_into_a_fake_flow(self) -> None:
        from scripts.youtube_factory.core.cards import choose_visual

        s = ["In one Car and Driver test, an MX-5 generated 0.90 g on the skidpad and stopped from 70 mph in 158 feet.",
             "The model year, tires, surface, weather, and complete test conditions are not specified here."]
        card = choose_visual("explanation", s, ["process_flow", "callout", "bullet_list"], wrap=True)
        self.assertEqual(card["type"], "callout")
        self.assertTrue(card["statement"].startswith("In one Car and Driver test"))
        steps = choose_visual("explanation", ["First the turbo pushes more air into the engine.", "Then the tune adds fuel to match it."],
                              ["process_flow", "callout"], wrap=True)
        self.assertEqual(steps["type"], "process_flow")


if __name__ == "__main__":
    unittest.main()
