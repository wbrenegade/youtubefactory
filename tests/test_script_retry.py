"""A script step that only needed a new label is accepted, and a retry never pays twice for finished passes (2026-12-27)."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from scripts.youtube_factory.core.classify import resolve_domain
from scripts.youtube_factory.phase3 import multipass as M
from tests.test_phase31 import TARGETS, FakeWriter, draft_fixture, pack_fixture, plan_fixture


def quiet(*_):
    pass


class RelabelTests(unittest.TestCase):
    def setUp(self):
        self.pack = pack_fixture()
        self.verified = {c.id for c in self.pack.verified_claims()}
        self.after = draft_fixture()
        self.target = next(s for _, s in M._sentences(self.after) if s["type"] == "technical")
        self.before = copy.deepcopy(self.after)
        b = next(s for _, s in M._sentences(self.before) if s["text"] == self.target["text"])
        b["type"], b["claim_ids"] = "nontechnical", []

    def errors(self, correction, after=None, action="fixed", before=True):
        f = [{"id": "R1", "severity": "minor", "category": 2, "sentence": self.target["text"], "correction": correction}]
        revised = dict(after or self.after, resolutions=[{"finding_id": "R1", "action": action, "note": "x"}])
        errs = M.validate_revision(revised, plan_fixture(), self.verified, TARGETS, f, before=self.before if before else None)
        return [e for e in errs if "verbatim" in e]

    def test_a_requested_relabel_is_a_fix(self):
        for ask in ("Relabel as technical and cite C1, C2, C7.", "Relabel as technical and cite C16 and C17.", "Cite C1.", "Mark as technical."):
            self.assertEqual(self.errors(ask), [], ask)

    def test_relabel_or_remove_accepts_the_relabel(self):
        """2026-12-31, "top 5 fastest cars": a good rewrite was refused because the finding also offered removal."""
        for ask in ("Retag and cite C22 and C23, or remove.", "Relabel as technical, or remove the sentence.", "Cite C1; or delete it."):
            self.assertEqual(self.errors(ask), [], ask)

    def test_everything_else_stays_strict(self):
        self.assertTrue(self.errors("Relabel as technical and cite C1.", after=self.before))           # label not changed
        self.assertTrue(self.errors("Relabel as nontechnical."))                                        # changed to the wrong label
        self.assertTrue(self.errors("A video shared by Elon Musk drew over 150 million views."))        # new wording was asked for
        self.assertTrue(self.errors("Relabel as technical, or remove the sentence.", after=self.before))  # neither was done
        self.assertTrue(self.errors("Relabel as technical, or rewrite it without the number."))
        self.assertTrue(self.errors("Retag and cite C1, or remove.", action="removed"))                   # says removed, still there
        self.assertTrue(self.errors("Cite C1 and rewrite the claim about surges."))
        self.assertTrue(self.errors("Relabel as technical and cite C1.", action="removed"))
        self.assertTrue(self.errors("Relabel as technical and cite C1.", before=False))


class RevisionLengthTests(unittest.TestCase):
    def length_errors(self, words_over_min):
        script = draft_fixture()
        verified = {c.id for c in pack_fixture().verified_claims()}
        n = M.script_words(script)
        targets = dict(TARGETS, min=round(n / words_over_min), max=n * 3)
        revised = dict(script, resolutions=[])
        pick = lambda errs: [e for e in errs if "narration is" in e]  # noqa: E731
        return pick(M.validate_revision(revised, plan_fixture(), verified, targets, [])), pick(M.validate_script(script, plan_fixture(), verified, targets))

    def test_a_rewrite_may_be_a_little_short_but_not_gutted(self):
        revision, first_draft = self.length_errors(0.916)   # the real case: 1030 of 1124 words
        self.assertEqual(revision, [])
        self.assertTrue(first_draft)                        # the first draft keeps the full minimum
        self.assertTrue(self.length_errors(0.75)[0])


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "multipass" / "unfinished.json"
        self.pack = pack_fixture()
        self.draft = draft_fixture(bad=True)
        surge = self.draft["sections"][3]["sentences"][0]["text"]
        self.review = {"findings": [{"severity": "blocking", "category": 5, "sentence": surge, "explanation": "x", "claim_ids": ["C3"], "correction": "remove the reason"}]}
        self.good = dict(draft_fixture(), resolutions=[{"finding_id": "R1", "action": "fixed", "note": "ok"}])

    def run_it(self, responses, topic="Why does my battery die?"):
        fake = FakeWriter(responses)
        try:
            return fake, M.run_multipass(fake, topic, self.pack, TARGETS, progress=quiet, checkpoint=self.path)
        except ValueError:
            return fake, None

    def fail_once(self):
        fake, res = self.run_it([plan_fixture(), self.draft, self.review, dict(self.draft, resolutions=[])])
        self.assertIsNone(res)
        self.assertEqual(fake.purposes[-1], "p31:revise")

    def test_retry_pays_only_for_the_failed_pass_then_starts_clean(self):
        self.fail_once()
        fake, res = self.run_it([self.good])
        self.assertEqual(fake.purposes, ["p31:revise"])
        self.assertEqual(res["review"]["findings"][0]["id"], "R1")
        self.assertFalse(self.path.exists())   # finished: a later rewrite is a new script

    def test_changed_topic_or_damaged_file_starts_over(self):
        self.fail_once()
        fake, _ = self.run_it([plan_fixture(), self.draft, self.review, self.good], topic="Another question?")
        self.assertEqual(len(fake.purposes), 4)
        self.path.write_text("{broken", encoding="utf-8")
        fake, _ = self.run_it([plan_fixture(), self.draft, self.review, self.good])
        self.assertEqual(len(fake.purposes), 4)


class StreetRacingTests(unittest.TestCase):
    def test_type(self):
        for t in ("top street racing clips", "Craziest street takeovers in Los Angeles"):
            self.assertEqual(resolve_domain("general_education", t), "real_events", t)
        for t in ("How does street racing damage tires?", "Best street racing games", "Top street racing movies"):
            self.assertNotEqual(resolve_domain("general_education", t), "real_events", t)


if __name__ == "__main__":
    unittest.main()
