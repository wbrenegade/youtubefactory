"""2026-11-28: video formats (list / news / story / commentary), the gaming profile, and commentary over the customer's own footage."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_clip(path: Path, seconds: int = 40, loud: tuple[int, int] = (22, 30)) -> Path:
    """A test 'gameplay' recording: moving test picture, a quiet tone that gets loud between `loud` seconds."""
    a, b = loud
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={seconds}", "-f", "lavfi",
                    "-i", f"sine=frequency=440:duration={seconds}", "-filter_complex", f"[1:a]volume='if(between(t,{a},{b}),1.0,0.03)':eval=frame[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


class FormatDetectionTests(unittest.TestCase):
    def test_titles_pick_their_format(self) -> None:
        from scripts.youtube_factory.core.formats import detect_format, effective_format, list_count, normalize

        cases = {"Make a GTA6 gameplay video": "commentary", "GTA 6: everything we know": "news", "Top 10 best Minecraft seeds": "list",
                 "5 scariest bosses in Elden Ring": "list", "Write me a scary story about a lighthouse": "story",
                 "The true story of the Titanic": "explainer", "How does a GPU work?": "explainer",
                 "Why is there a chemical reaction in batteries?": "explainer", "GTA 6 release date leaks": "news"}
        for title, fmt in cases.items():
            self.assertEqual(detect_format(title), fmt, title)
        # lists with no number in the title (2026-12-06: "top funniest interviews" was made as an explainer about what makes one funny)
        for title in ("top  funniest interviews", "Funniest late night interviews ever", "Most awkward interviews", "Craziest moments in live TV",
                      "Best boss fights of all time", "Strangest deep sea creatures"):
            self.assertEqual(detect_format(title), "list", title)
            self.assertEqual(list_count(title), 10, title)
        for title in ("What makes an interview funny?", "Fastest way to learn guitar", "Best practices for sourdough", "Best time to visit Japan",
                      "Why are the best players left handed?", "The honest truth about solar panels"):
            self.assertEqual(detect_format(title), "explainer", title)
        self.assertEqual(list_count("Top 5 fastest cars"), 5)
        self.assertEqual(list_count("Best Minecraft seeds ranked"), 10)
        self.assertEqual(list_count("Top 50 songs"), 10)    # capped: a 50-entry countdown can't fit a video
        self.assertEqual(normalize("story", "Top 10 cars"), "story")   # the customer's choice wins over the title
        self.assertEqual(normalize(None, "Top 10 cars"), "list")
        self.assertEqual(effective_format("commentary", has_footage=False), "news")
        self.assertEqual(effective_format("commentary", has_footage=True), "commentary")

    def test_gaming_profile_is_valid_and_routes_game_topics(self) -> None:
        from scripts.youtube_factory.core.classify import classify, refine_domain
        from scripts.youtube_factory.core.profiles import validate_all

        self.assertEqual(validate_all(ROOT)["gaming"]["problems"], [])
        for t in ("Make a GTA6 gameplay video", "Top 10 best Minecraft seeds", "Elden Ring lore explained"):
            self.assertEqual(classify(ROOT, t).domain, "gaming", t)
            self.assertEqual(refine_domain("general_education", t), "gaming", t)   # SaaS: left on the default type
        self.assertEqual(refine_domain("general_education", "How does a search engine work?"), "general_education")
        self.assertEqual(refine_domain("general_education", "What is the fastest car ever?"), "cars")
        self.assertEqual(refine_domain("technology", "Is the PS5 faster than a gaming PC?"), "technology")   # a picked type is kept


def _ctx(fmt: str, title: str, **kw):
    from scripts.youtube_factory.core.formats import apply_to_context
    from scripts.youtube_factory.core.profiles import load_profile
    from scripts.youtube_factory.phase3.multipass import context_for_profile

    return apply_to_context(context_for_profile(load_profile(ROOT, "gaming")), fmt, title, **kw)


def _plan(kinds: list[str], claims: list[str] | None = None, words: int = 100) -> dict:
    return {"sections": [{"id": f"s{i + 1}", "kind": k, "title": f"#{i} Item" if k == "entry" else k.title(), "purpose": "p", "procedure_context": "none",
                          "claim_ids": list(claims or []) if k not in ("hook", "ending") else [], "target_words": words} for i, k in enumerate(kinds)],
            "safety_warnings": [], "uncertainties": [], "must_include": [], "excluded_claims": [], "missing_evidence": []}


class ListResearchTests(unittest.TestCase):
    """2026-12-07: "Top 5 funniest celebrity interiews" found no usable sources: the relevance check wanted "top", "funniest" and the
    misspelt "interiews" on every page, and research used science/reference sites."""

    def test_ranking_words_are_not_topic_concepts_and_typos_still_match(self) -> None:
        from scripts.youtube_factory.phase5.relevance import assess_relevance, idea_terms

        self.assertEqual(idea_terms("Top 5 funniest celebrity interiews"), ["celebrity", "interiew"])
        self.assertEqual(idea_terms("10 fastest cars of all time"), ["car"])
        self.assertEqual(idea_terms("Why does Wi-Fi get slower at night?"), ["wi-fi", "slow", "night"])   # explainers unchanged
        page = ("Boasts, rants and bantz: star interviews that got the world talking. " + "When the celebrity sat down for the interview, "
                "the host could not stop laughing. Interviews like this one, with a celebrity at ease, are rare. " * 6)
        prof = json.loads((ROOT / "profiles" / "entertainment.json").read_text(encoding="utf-8"))
        a = assess_relevance(page, title="Star interviews that got us all talking", url="https://www.theguardian.com/media/x",
                             idea="Top 5 funniest celebrity interiews", profile=prof, questions=[], tier="B")
        self.assertTrue(a["usable"], a["reasons"])
        self.assertIn("interiew", a["concepts_in_body"])
        car = assess_relevance("Cats sleep a lot. " * 30, title="Cats", url="https://x.org/cats", idea="Why do cars rust?", profile={}, questions=[])
        self.assertNotIn("car", car["concepts_in_body"])   # short words are never stretched to a near spelling

    def test_pop_culture_topics_use_the_entertainment_profile(self) -> None:
        from scripts.youtube_factory.core.classify import refine_domain
        from scripts.youtube_factory.core.profiles import load_profile, validate_profile

        for title in ("Top 5 funniest celebrity interiews", "Most awkward interviews", "Best Oscar speeches of all time"):
            self.assertEqual(refine_domain("general_education", title), "entertainment", title)
        for title in ("How do job interviews work?", "Why do cats knead blankets?"):
            self.assertEqual(refine_domain("general_education", title), "general_education", title)
        prof = load_profile(ROOT, "entertainment")
        validate_profile(prof)
        self.assertIn("variety.com", prof["source_policy"]["trusted_search_domains"])


class RealEventsTests(unittest.TestCase):
    """2026-12-23: "Top 5 craziest police chases" stopped with no verified facts: wrong profile (science/reference sites), "chases" cut
    to "chas" so no article about a "chase" counted as relevant, and every "in 1994" claim held as context-specific."""

    def test_real_incidents_use_the_real_events_profile(self) -> None:
        from scripts.youtube_factory.core.classify import refine_domain

        for t in ("Top 5 craziest police chases", "Top 10 biggest heists", "Top 5 prison escapes", "Worst plane crashes", "How did the bank robbery end?"):
            self.assertEqual(refine_domain("general_education", t), "real_events", t)
        self.assertEqual(refine_domain("automotive", "Top 5 craziest car chases"), "real_events")
        self.assertEqual(refine_domain("history", "Top 5 prison escapes"), "history")   # a picked type is kept
        for t in ("Best car chase scenes in movies", "Top 5 heist movies", "How do police chases work?", "Why do cats chase lasers?",
                  "How do I escape a rip current?", "What causes plane crashes?"):
            self.assertNotEqual(refine_domain("general_education", t), "real_events", t)

    def test_incidents_caught_on_camera_use_the_real_events_profile(self) -> None:
        """2026-12-25: "Top 5 road rage moments caught on camera" stopped with 3 verified facts as general education."""
        from scripts.youtube_factory.core.classify import classify, refine_domain
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase5.relevance import assess_relevance

        for t in ("Top 5 road rage moments caught on camera", "Craziest road rage incidents", "Top 5 dashcam crashes", "Worst dash cam accidents",
                  "Robberies caught on camera", "Top 10 car thefts caught on video", "Road rage caught on camera"):
            self.assertEqual(refine_domain("general_education", t), "real_events", t)
            self.assertEqual(refine_domain("automotive", t), "real_events", t)
        self.assertEqual(classify(ROOT, "Top 5 road rage incidents").domain, "real_events")
        for t in ("How to avoid road rage", "Why do people get road rage?", "The dangers of road rage", "Best dash cams of 2026", "What is a dash cam?",
                  "Funniest animals caught on camera", "Ghosts caught on camera", "Funniest bloopers caught on camera", "Road rage scenes in movies"):
            self.assertNotEqual(refine_domain("general_education", t), "real_events", t)
        prof = load_profile(ROOT, "real_events")
        policy = prof["source_policy"]
        self.assertIn("abc7chicago.com", policy["tiers"]["B"]["domains"])
        self.assertLessEqual(len(policy["trusted_search_domains"]), 100)   # the search tool's limit
        self.assertEqual(len(policy["trusted_search_domains"]), len(set(policy["trusted_search_domains"])))
        page = "Police said the road rage incident began at a light. The Audi driver struck the Camry and drove off while a witness recorded. " * 8
        a = assess_relevance(page, title="Road rage in Rogers Park", url="https://abc7chicago.com/post/x", idea="Top 5 road rage moments caught on camera",
                             profile=prof, questions=[], tier="B")
        self.assertTrue(a["usable"], a["reasons"])

    def test_a_chase_article_is_relevant(self) -> None:
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase5.relevance import assess_relevance, topic_concepts

        page = "The police chase was shown live. Officers followed the white Bronco along the freeway until the chase ended. " * 10
        for pid in ("real_events", "general_education"):
            a = assess_relevance(page, title="The police chase that stopped America", url="https://www.latimes.com/x",
                                 idea="Top 5 craziest police chases", profile=load_profile(ROOT, pid), questions=[], tier="B")
            self.assertTrue(a["usable"], (pid, a["reasons"]))
        pursuit = assess_relevance(page.replace("chase", "pursuit"), title="Pursuit", url="https://x.org/a", idea="Top 5 craziest police chases",
                                   profile=load_profile(ROOT, "real_events"), questions=[], tier="B")
        self.assertTrue(pursuit["usable"], pursuit["reasons"])
        self.assertNotIn("care", topic_concepts("Why do cars rust?", {})[0]["terms"])

    def test_when_and_where_it_happened_does_not_hold_a_claim(self) -> None:
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase5.pack import specific_context_reasons

        claim = "In 1994, police in California followed O.J. Simpson's white Bronco for about 60 miles."
        held = lambda pid: specific_context_reasons(claim, claim, "B", "latimes.com", True, [], load_profile(ROOT, pid)["specific_context"])[0]  # noqa: E731
        self.assertEqual(held("real_events"), [])
        self.assertTrue(held("general_education"))


    def test_a_burning_car_is_supported_by_caught_fire(self) -> None:
        from scripts.youtube_factory.phase3.checks import consequences, lexicon_for

        lex = lexicon_for("real_events")
        self.assertEqual(consequences("turned a police SUV into a burning escape scene", lex), ["burn"])
        self.assertIn("burn", lex.supported("their police SUV, which caught on fire"))
        self.assertIn("kill", lex.supported("Two suspects died in the crash"))
        self.assertNotIn("burn", lex.supported("Two suspects died in the crash"))
        self.assertEqual(consequences("The chase shocked the nation and sparked a deadly debate", lex), [])
        self.assertNotIn("burn", lexicon_for("automotive").supported("it caught on fire"))   # other profiles unchanged

    def test_an_onscreen_word_flag_finds_its_sentence(self) -> None:
        """The flag quotes the card, so neither the repair nor the cut could act and the video stopped."""
        from types import SimpleNamespace

        from scripts.youtube_factory.phase3.workflow import blocking_findings

        flag = SimpleNamespace(severity="block", kind="onscreen_safety_rationale", where="s5/scene5",
                               message="on-screen text adds a safety reason ['burn'] that the cited evidence does not support: '#3 The Chase | Four officers'")
        draft = {"sections": [{"id": "s4", "sentences": [{"text": "He was burned elsewhere."}]},
                              {"id": "s5", "sentences": [{"text": "Four officers were hurt."}, {"text": "Two men were burned in the crash."}]}]}
        found = blocking_findings([flag], draft, domain="real_events")
        self.assertEqual([f["sentence"] for f in found], ["Two men were burned in the crash."])


class WriterFormatTests(unittest.TestCase):
    targets = {"min": 900, "max": 1100, "minutes": [7, 9], "wpm": 130}

    def test_a_list_needs_exactly_its_count_of_entries(self) -> None:
        from scripts.youtube_factory.phase3.multipass import validate_plan

        ctx = _ctx("list", "Top 5 hardest bosses in Elden Ring")
        self.assertEqual((ctx.list_count, ctx.min_sections, ctx.max_sections), (5, 7, 9))
        ok = _plan(["hook"] + ["entry"] * 5 + ["ending"], ["C1"], words=140)
        self.assertEqual(validate_plan(ok, {"C1"}, self.targets, ctx), [])
        short = _plan(["hook"] + ["entry"] * 4 + ["ending"], ["C1"], words=170)
        self.assertTrue(any("exactly 5 'entry'" in e for e in validate_plan(short, {"C1"}, self.targets, ctx)))
        self.assertNotIn("not like a list", ctx.plan_rules)   # the explainer's "tell it like a story, not a list" rule is replaced

    def test_a_list_with_no_number_may_stop_short_of_ten(self) -> None:
        # 2026-12-06: research backed only some entries and the whole video stopped; with no number promised, 5-10 entries are fine
        from scripts.youtube_factory.phase3.multipass import validate_plan

        ctx = _ctx("list", "top funniest interviews")
        self.assertEqual((ctx.list_min, ctx.list_count, ctx.min_sections, ctx.max_sections), (5, 10, 7, 14))
        for n in (5, 7, 10):
            plan = _plan(["hook"] + ["entry"] * n + ["ending"], ["C1"], words=1000 // (n + 2))
            self.assertFalse([e for e in validate_plan(plan, {"C1"}, self.targets, ctx) if "'entry'" in e], n)
        four = _plan(["hook"] + ["entry"] * 4 + ["ending"], ["C1"], words=160)
        self.assertTrue(any("5 to 10 'entry'" in e for e in validate_plan(four, {"C1"}, self.targets, ctx)))
        self.assertIn("Never add an entry without its own verified claims", ctx.plan_rules)

    def test_news_reports_must_be_attributed(self) -> None:
        from scripts.youtube_factory.phase3.multipass import validate_script

        ctx = _ctx("news", "GTA 6: everything we know")
        plan = _plan(["hook", "confirmed", "reported", "ending"], ["C1"])
        script = {"sections": [
            {"id": "s1", "sentences": [{"text": "Here is what we know.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]},
            {"id": "s2", "sentences": [{"text": "Rockstar confirmed a 2026 release.", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]},
            {"id": "s3", "sentences": [{"text": "The map is twice the size of Los Santos.", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]},
            {"id": "s4", "sentences": [{"text": "That is the picture so far.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]}]}
        errors = validate_script(script, plan, {"C1"}, None, ctx=ctx)
        self.assertEqual(len([e for e in errors if "'reported' section" in e]), 1)
        script["sections"][2]["sentences"][0]["text"] = "According to leaked footage, the map is twice the size of Los Santos."
        self.assertEqual([e for e in validate_script(script, plan, {"C1"}, None, ctx=ctx) if "'reported'" in e], [])

    def test_a_story_is_written_without_evidence(self) -> None:
        from scripts.youtube_factory.phase3.evidence import EvidencePack
        from scripts.youtube_factory.phase3.multipass import run_multipass

        ctx = _ctx("story", "Write me a scary story about a lighthouse")
        self.assertTrue(ctx.fiction)
        self.assertEqual(ctx.minutes, (3.0, 5.0))
        targets = {"min": 400, "max": 600, "minutes": [3, 5], "wpm": 130}
        kinds = ["hook", "setup", "scene", "scene", "twist", "ending"]
        plan = _plan(kinds, [], words=85)
        draft = {"sections": [{"id": f"s{i + 1}", "sentences": [{"text": ("The lamp went dark at 3 in the morning and the keeper climbed the stairs " * 7).strip() + ".",
                                                                   "type": "technical", "claim_ids": [], "procedure": "none"}]} for i in range(6)]}
        prompts = []

        class LLM:
            def generate_json(self, system, prompt, purpose, max_tokens, validator, repairs):
                prompts.append((purpose, prompt))
                out = {"p31:plan": plan, "p31:write": draft, "p31:review": {"findings": [], "summary": "fine"}}[purpose]
                self.last = validator(out)
                assert self.last == [], self.last
                return json.loads(json.dumps(out))

        llm = LLM()
        result = run_multipass(llm, "Write me a scary story about a lighthouse", EvidencePack(), targets, progress=lambda *_: None, ctx=ctx)
        self.assertEqual([s["kind"] for s in result["plan"]["sections"]], kinds)
        self.assertIn("not based on research", prompts[0][1])
        self.assertNotIn("Do not plan any fact that is not in the evidence", prompts[0][1])

    def test_commentary_has_one_section_per_highlight(self) -> None:
        footage = {"highlights": [{"length": 12.0, "what": "A car chase through the docks."}, {"length": 12.0, "what": "A rooftop jump."},
                                  {"length": 12.0, "what": ""}]}
        ctx = _ctx("commentary", "Make a GTA6 gameplay video", footage=footage)
        self.assertEqual((ctx.fmt, ctx.list_count, ctx.min_sections, ctx.max_sections), ("commentary", 3, 5, 5))
        self.assertIn("H2 (12 s): A rooftop jump.", ctx.plan_context)
        self.assertLess(ctx.minutes[1], 2.0)   # about as long as the footage, not a 7-minute explainer
        self.assertIs(_ctx("commentary", "x", footage=None).fmt, "explainer")   # no footage: the writer is unchanged


class PipelineFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for d in ("profiles", "themes", "data"):
            shutil.copytree(ROOT / d, self.tmp / d)

    def test_story_and_commentary_skip_research_and_explainers_do_not(self) -> None:
        from scripts.youtube_factory.core.ideas import new_idea
        from scripts.youtube_factory.core.pipeline import run_pipeline
        from scripts.youtube_factory.phase3.config import Settings

        story = new_idea(self.tmp, "Write me a scary story about a lighthouse keeper", domain="general_education", fmt="story")
        self.assertEqual(story.read("topic.json")["format"], "story")
        self.assertEqual(story.read("research_plan.json")["questions"], [])
        r = run_pipeline(Settings(root=self.tmp), story, allow_paid=False, progress=lambda *_: None)
        self.assertEqual(r.state, "evidence_ready")
        self.assertIn("story: research skipped", r.actions)
        plain = new_idea(self.tmp, "Why do lighthouses use Fresnel lenses?", domain="general_education")
        self.assertNotIn("format", plain.read("topic.json"))   # explainers keep the old topic.json exactly
        self.assertEqual(run_pipeline(Settings(root=self.tmp), plain, allow_paid=False, progress=lambda *_: None).state, "classified")
        news = new_idea(self.tmp, "GTA 6: everything we know so far", domain="gaming", fmt="news")
        ids = [q["id"] for q in news.read("research_plan.json")["questions"]]
        self.assertIn("news_confirmed", ids)
        self.assertIn("news_reported", ids)
        top = new_idea(self.tmp, "Top 5 funniest interviews", domain="general_education", fmt="list")
        qs = top.read("research_plan.json")["questions"]
        # a countdown researches named examples only, not "what mechanism explains Top 5 funniest interviews?"
        self.assertEqual([q["id"] for q in qs], ["list_ranking", "list_details", "list_measure"])
        self.assertIn("named real examples are most often listed among the funniest interviews", qs[0]["intent"])
        self.assertEqual([c["id"] for c in top.read("research_plan.json")["coverage_categories"]], ["list_ranking", "list_details", "list_measure"])

    def test_checks_do_not_ask_fiction_for_sources(self) -> None:
        from scripts.youtube_factory.phase3.checks import run_checks
        from scripts.youtube_factory.phase3.evidence import EvidencePack

        scene = {"narration": "The lamp was 40 percent brighter that night.", "claim_ids": [], "captions": [], "headline": "Night"}
        script = {"domain": "general_education", "writer_mode": "generic_profile", "sections": [{"id": "s1", "kind": "scene", "scenes": [scene]}]}
        kinds = {f.kind for f in run_checks(dict(script, format="story"), EvidencePack(), ROOT)}
        self.assertNotIn("unverified_number", kinds)
        self.assertNotIn("uncited_technical", kinds)
        self.assertIn("unverified_number", {f.kind for f in run_checks(script, EvidencePack(), ROOT)})   # an explainer still is checked


class StoryboardFormatTests(unittest.TestCase):
    def test_entries_get_a_rank_and_news_sections_a_tag(self) -> None:
        from scripts.youtube_factory.phase3.storyboard import build_storyboard

        def sec(kind, title):
            return {"id": kind, "kind": kind, "title": title, "scenes": [{"narration": "Some words here.", "headline": title, "subhead": "",
                                                                          "visual": {"type": "callout", "statement": title}, "captions": []}]}
        board = build_storyboard({"sections": [sec("hook", "Intro"), sec("entry", "#7 Bugatti Chiron"), sec("reported", "Leaks"),
                                                sec("confirmed", "Official")]}, 150)
        scenes = board["scenes"]
        self.assertEqual((scenes[1].get("rank"), scenes[1]["kicker"]), (7, "NUMBER 7"))
        self.assertEqual(scenes[2].get("tag"), "reported")
        self.assertTrue(scenes[2]["kicker"].startswith("UNCONFIRMED"))
        self.assertTrue(scenes[3]["kicker"].startswith("CONFIRMED"))
        self.assertNotIn("rank", scenes[0])


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class FootageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.clip = make_clip(self.tmp / "game.mp4")

    def test_the_loudest_busiest_stretch_is_a_highlight(self) -> None:
        from scripts.youtube_factory.footage import find_highlights, pick_segments, probe

        self.assertEqual(probe(self.clip)["has_audio"], True)
        hl = find_highlights([self.clip], 2, self.tmp / "work", length=8)
        best = max(hl, key=lambda h: h["score"])
        self.assertTrue(18 <= best["start"] <= 26, hl)
        self.assertEqual([h["start"] for h in hl], sorted(h["start"] for h in hl))   # kept in time order
        self.assertEqual(pick_segments([0.0] * 5, 3, 8), [(0.0, 0.0)])   # a file shorter than a segment still gives one

    def test_scenes_play_their_highlight_from_its_start_with_the_game_sound(self) -> None:
        from scripts.youtube_factory.footage import HIGHLIGHTS_FILE, attach_footage, mix_footage_audio
        from scripts.youtube_factory.phase3.project import Project

        p = Project(self.tmp, "commentary_test")
        p.dir.mkdir(parents=True)
        p.write(HIGHLIGHTS_FILE, {"files": [], "highlights": [
            {"file": str(self.clip), "start": 4.0, "length": 10.0, "seconds_in_file": 40.0, "has_audio": True},
            {"file": str(self.clip), "start": 22.0, "length": 10.0, "seconds_in_file": 40.0, "has_audio": True}]})
        words = " ".join(["word"] * 10)   # ~4 s each
        content = {"scenes": [{"id": "a", "narration": words, "chapter": {"index": 0, "kind": "hook"}},
                              {"id": "b", "narration": words, "chapter": {"index": 1, "kind": "highlight"}},
                              {"id": "c", "narration": words, "chapter": {"index": 1, "kind": "highlight"}},
                              {"id": "d", "narration": words, "chapter": {"index": 2, "kind": "highlight"}},
                              {"id": "e", "narration": words, "chapter": {"index": 3, "kind": "ending"}}]}
        self.assertEqual(attach_footage(p, content), ["a", "b", "c", "d", "e"])
        starts = [s["media"]["start"] for s in content["scenes"]]
        self.assertEqual(starts, [4.0, 4.0, 8.0, 22.0, 22.0])   # the hook shows H1, a section continues through its highlight
        self.assertTrue(all(s["media"]["fullscreen"] and s["media"]["game_audio"] for s in content["scenes"]))
        narration = self.tmp / "n.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "20", str(narration)], check=True)
        out = mix_footage_audio(content["scenes"], [0, 4, 8, 12, 16], [4, 4, 4, 4, 4], narration, self.tmp / "mix.wav")
        self.assertIsNotNone(out)
        vol = subprocess.run(["ffmpeg", "-i", str(out), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
        self.assertNotIn("max_volume: -91", vol)   # silent narration, but the game sound is in the mix
        self.assertIsNone(mix_footage_audio([{"media": {}}], [0], [4], narration, self.tmp / "none.wav"))

    def test_the_start_time_reaches_the_frame_cutter(self) -> None:
        from scripts.youtube_factory.visuals import compositor

        seen = {}

        def fake(src, out_dir, start, duration, fps, w, h):
            seen.update(start=start, duration=duration)
            from PIL import Image

            out_dir.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (w, h)).save(out_dir / "f_00001.jpg")
            return [out_dir / "f_00001.jpg"]

        with mock.patch.object(compositor, "clip_frames", fake):
            compositor.MediaSource({"kind": "video", "path": str(self.clip), "start": 22.0, "duration": 5.0, "clip_duration": 17.8,
                                    "frames_dir": str(self.tmp / "frames")}, 64, 36)
        self.assertEqual(seen, {"start": 22.0, "duration": 5.0})


class FootageApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("f@example.com", workspace="F")
        self.ws = self.env.workspace_id(self.c)
        self.topic = self.c.post("/api/topics", json={"title": "Make a GTA6 gameplay video", "format": "commentary"}).json()
        self.data = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 10   # 2572 bytes with an MP4 signature

    def start(self, **kw):
        body = {"topicId": self.topic["id"], "name": "run.mp4", "sizeBytes": len(self.data), "consent": True, **kw}
        return self.c.post("/api/uploads/footage", json=body)

    def test_topics_keep_their_video_type(self) -> None:
        self.assertEqual((self.topic["format"], self.topic["detectedFormat"]), ("commentary", "commentary"))
        auto = self.c.post("/api/topics", json={"title": "Top 10 best Minecraft seeds"}).json()
        self.assertEqual((auto["format"], auto["detectedFormat"]), (None, "list"))
        self.assertEqual(self.c.post("/api/topics", json={"title": "Top 10 best Minecraft seeds", "format": "poem"}).status_code, 422)
        r = self.c.put(f"/api/topics/{auto['id']}/format", json={"format": "story"})
        self.assertEqual(r.json()["detectedFormat"], "story")
        names = [f["id"] for f in self.c.get("/api/formats").json()["formats"]]
        self.assertEqual(names, ["explainer", "list", "news", "story", "commentary"])

    def test_footage_needs_creator_and_consent_and_arrives_in_pieces(self) -> None:
        self.assertEqual(self.start().status_code, 403)                 # Starter / free: commentary is a Creator/Pro feature
        self.env.set_plan(self.ws, "creator")
        self.assertEqual(self.start(consent=False).status_code, 422)
        self.assertEqual(self.start(sizeBytes=3_000_000_000).status_code, 413)
        with mock.patch("saas.footage.PART_SIZE", 1024):
            up = self.start().json()
            self.assertEqual((up["parts"], up["partSize"], up["status"]), (3, 1024, "uploading"))
            put = lambda n, b: self.c.put(f"/api/uploads/footage/{up['id']}/parts/{n}", content=b, headers={"content-type": "application/octet-stream"})  # noqa: E731
            self.assertEqual(put(1, b"not a video" + b"x" * 1013).status_code, 415)   # the first piece must be a video file
            self.assertEqual(put(1, self.data[:1024]).status_code, 200)
            self.assertEqual(put(2, self.data[1024:2000]).status_code, 422)          # a short middle piece
            self.assertEqual(self.c.post(f"/api/uploads/footage/{up['id']}/complete", json={"seconds": 60}).status_code, 409)   # not all there
            self.assertEqual(put(2, self.data[1024:2048]).status_code, 200)
            self.assertEqual(put(3, self.data[2048:]).status_code, 200)
            done = self.c.post(f"/api/uploads/footage/{up['id']}/complete", json={"seconds": 61.4, "width": 1920, "height": 1080})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()["status"], done.json()["seconds"]), ("ready", 61.4))
        listed = self.c.get(f"/api/topics/{self.topic['id']}/footage").json()
        self.assertEqual([f["id"] for f in listed], [up["id"]])
        from saas.footage import fetch_for_job
        from saas.models import FootageClip

        with self.env.platform.db.session() as s:
            row = s.get(FootageClip, up["id"])
            self.assertIsNotNone(row.consent_at)
            files = fetch_for_job(s, self.env.platform, self.ws, [up["id"]], Path(tempfile.mkdtemp()))
            self.assertEqual(files[0].read_bytes(), self.data)                 # the pieces were joined in order
            self.assertEqual(fetch_for_job(s, self.env.platform, "someone-else", [up["id"]], Path(tempfile.mkdtemp())), [])
        other = self.env.signup("g@example.com", workspace="G")
        self.assertEqual(other.delete(f"/api/footage/{up['id']}").status_code, 404)
        self.assertEqual(self.c.delete(f"/api/footage/{up['id']}").status_code, 204)
        self.assertEqual(self.c.get(f"/api/topics/{self.topic['id']}/footage").json(), [])


if __name__ == "__main__":
    unittest.main()
