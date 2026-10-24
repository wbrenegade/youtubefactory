"""Phase 9.1: deterministic question grammar for symptom ideas ("Why does my car shake when braking?")."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.metadata_generic import thumbnail_headline  # noqa: E402
from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.core.questions import build_questions, parse_idea  # noqa: E402

AUTO = load_profile(ROOT, "automotive")
BRAKE = "Why does my car shake when braking?"
SYMPTOMS = {
    "Why does my car shake when braking?": ("a car", "shake", "shakes", "shaking", "while braking"),
    "Why does my steering wheel shake when braking?": ("a steering wheel", "shake", "shakes", "shaking", "while braking"),
    "Why does my engine hesitate when accelerating?": ("an engine", "hesitate", "hesitates", "hesitating", "while accelerating"),
    "Why does my car vibrate at highway speed?": ("a car", "vibrate", "vibrates", "vibrating", "at highway speed"),
    "Why does my brake pedal pulsate when stopping?": ("a brake pedal", "pulsate", "pulsates", "pulsating", "while stopping"),
}


def qmap(idea, profile=AUTO):
    return {q["id"]: q["intent"] for q in build_questions(idea, profile)}


class BrakeQuestionTests(unittest.TestCase):
    def test_exact_brake_wording(self):
        q = qmap(BRAKE)
        self.assertEqual(q["what_is_it"], "What is happening when a car shakes while braking?")
        self.assertEqual(q["why_it_happens"], "What causes a car to shake while braking?")
        self.assertEqual(q["misconceptions"], "What is commonly misunderstood about a car shaking while braking?")
        self.assertEqual(q["not_conclude"], "What should a viewer NOT conclude just because a car shakes while braking?")
        self.assertEqual(q["diagnostic_sequence"], "What diagnostic checks should be performed, in order, before replacing parts for a car that shakes while braking?")

    def test_stable_ids(self):
        self.assertEqual(list(qmap(BRAKE)), ["what_is_it", "why_it_happens", "misconceptions", "evidence", "exceptions", "varies_by_context",
                                             "official_guidance", "not_conclude", "diagnostic_sequence", "specific_specs", "replacement_risks"])

    def test_parse(self):
        p = parse_idea(BRAKE)
        self.assertEqual((p["subject"], p["clause"]), ("my car", "my car shakes when braking"))


class SymptomFormTests(unittest.TestCase):
    def test_other_symptom_ideas(self):
        for idea, (subj, base, third, ger, tail) in SYMPTOMS.items():
            q = qmap(idea)
            self.assertEqual(q["what_is_it"], f"What is happening when {subj} {third} {tail}?", idea)
            self.assertEqual(q["why_it_happens"], f"What causes {subj} to {base} {tail}?", idea)
            self.assertEqual(q["misconceptions"], f"What is commonly misunderstood about {subj} {ger} {tail}?", idea)
            self.assertEqual(q["not_conclude"], f"What should a viewer NOT conclude just because {subj} {third} {tail}?", idea)
            self.assertIn(f"for {subj} that {third} {tail}?", q["diagnostic_sequence"], idea)

    def test_no_malformed_forms_anywhere(self):
        bad = re.compile(r"\b\w+ings\b|\w+inging\b|\bmy\b|\{|\}| shake when| [a-z]+s when \w+ings")
        ideas = list(SYMPTOMS) + ["Why do my brakes squeal when stopping?", "Why does my check engine light flash?", "Why does my battery die overnight?"]
        for idea in ideas:
            for qid, intent in qmap(idea).items():
                self.assertFalse(bad.search(intent), f"{idea} / {qid}: {intent}")
                self.assertTrue(intent[0].isupper() and intent.endswith("?"), intent)
                self.assertNotIn("??", intent)

    def test_plural_subject_has_no_article(self):
        q = qmap("Why do my brakes squeal when stopping?")
        self.assertEqual(q["why_it_happens"], "What causes brakes to squeal while stopping?")

    def test_headline_grammar(self):
        self.assertEqual(thumbnail_headline(BRAKE), "WHY MY CAR SHAKES WHEN BRAKING")
        self.assertEqual(thumbnail_headline("Why does my engine hesitate when accelerating?"), "WHY MY ENGINE HESITATES WHEN ACCELERATING")


class NoRegressionTests(unittest.TestCase):
    def test_existing_forms_unchanged(self):
        cases = {
            "Why does Wi-Fi get slower at night?": "What is happening when Wi-Fi gets slower at night?",
            "Why do cats purr?": "What is happening when cats purr?",
            "Why did the Roman Empire fall?": "What happened when the Roman Empire fell?",
            "Why is the sky blue?": "What makes the sky blue?",
        }
        for idea, expected in cases.items():
            self.assertEqual(parse_idea(idea)["what_is_it"], expected)
        self.assertEqual(thumbnail_headline("Why does Wi-Fi get slower at night?"), "WHY WI-FI SLOWS AT NIGHT")

    def test_non_why_forms_keep_about_topic(self):
        q = qmap("Can cold weather drain a car battery?")
        self.assertEqual(q["not_conclude"], "What should a viewer NOT conclude about whether cold weather can drain a car battery?")


if __name__ == "__main__":
    unittest.main()
