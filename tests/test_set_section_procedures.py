"""set-section validates procedure labels against the project's own writer mode ($0, no model).

Regression: the automotive_diagnostic writer emits labels such as professional_test and spec_check, but set_section only accepted
the frozen Phase 3.1 list (none / key_off / engine_running), so any edit to a section holding one of them was rejected."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.config import load_settings  # noqa: E402
from scripts.youtube_factory.phase3.evidence import add_claim, load_policy as load_vpolicy  # noqa: E402
from scripts.youtube_factory.phase3.multipass import PROCEDURES  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402
from scripts.youtube_factory.phase3.workflow import set_section  # noqa: E402
from scripts.youtube_factory.phase3.writer_modes import DIAG_PROCEDURES  # noqa: E402

QUOTE = "If the starter cranks when the solenoid is bypassed, the solenoid is the likely fault and the starter motor is not."


class SetSectionProcedureTests(unittest.TestCase):
    def _project(self, topic: dict) -> tuple[Project, str]:
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "profiles", self.tmp / "profiles")
        if (ROOT / "themes").is_dir():
            shutil.copytree(ROOT / "themes", self.tmp / "themes")
        pdir = self.tmp / "projects" / "x"
        (pdir / "sources").mkdir(parents=True)
        url = "https://www.aa1car.com/library/us1296.htm"
        (pdir / "sources" / "S5.txt").write_text(f"URL: {url}\nTITLE: t\n\n{QUOTE}", encoding="utf-8")
        (pdir / "evidence.json").write_text(json.dumps({"sources": [{
            "id": "S5", "url": url, "domain": "www.aa1car.com", "tier": 2, "status": "ok", "title": "t", "fetched_at": "now",
            "sha256": "x", "chars": len(QUOTE), "snapshot": "sources/S5.txt", "error": ""}], "claims": []}), encoding="utf-8")
        p = Project(self.tmp, "x")
        p.write("topic.json", topic)
        pack = p.evidence()
        c = add_claim(pack, p.dir, text=QUOTE, source_id="S5", quote=QUOTE, method="t", policy=load_vpolicy(ROOT), topic=topic["question"])
        self.assertEqual(c.status, "verified")
        pack.save(p.path("evidence.json"))
        p.write("script.json", {"targets": {"wpm": 150}, "sections": [{"id": "s8", "title": "Do Not Condemn the Starter", "scenes": [{"sentences": [
            {"text": "Do not buy a starter based on the click alone.", "type": "nontechnical", "claim_ids": [], "procedure": "none"},
            {"text": QUOTE, "type": "technical", "claim_ids": [c.id], "procedure": "professional_test"}]}]}]})
        return p, c.id

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _edit(self, p: Project, sentences: list[dict]) -> dict:
        f = p.dir / "edit_s8.json"
        f.write_text(json.dumps({"section": "s8", "sentences": sentences}), encoding="utf-8")
        return set_section(load_settings(self.tmp, env={}), p, f)

    def test_every_diagnostic_writer_label_is_accepted(self) -> None:
        p, cid = self._project({"question": "Car clicks but won't start: what it means", "idea": "Car clicks but won't start", "domain": "automotive"})
        for label in DIAG_PROCEDURES:
            res = self._edit(p, [{"text": "The solenoid, not the starter motor, is the likely fault.", "type": "technical", "claim_ids": [cid], "procedure": label}])
            self.assertEqual(res["after"], ["The solenoid, not the starter motor, is the likely fault."], label)
            st = p.read("script.json")["sections"][0]["scenes"][0]["sentences"][0]
            self.assertEqual((st["procedure"], st["claim_ids"]), (label, [cid]))
        self.assertEqual(len(p.read("script.json")["edit_log"]), len(DIAG_PROCEDURES))

    def test_unknown_label_is_still_rejected_with_the_allowed_list(self) -> None:
        p, cid = self._project({"question": "Car clicks but won't start: what it means", "idea": "Car clicks but won't start", "domain": "automotive"})
        before = p.read("script.json")
        with self.assertRaises(ApprovalError) as ctx:
            self._edit(p, [{"text": "The solenoid is the likely fault.", "type": "technical", "claim_ids": [cid], "procedure": "made_up"}])
        self.assertIn("professional_test", str(ctx.exception))
        self.assertEqual(p.read("script.json"), before)                           # nothing written on rejection

    def test_viewer_text_rules_are_unchanged(self) -> None:
        p, cid = self._project({"question": "Car clicks but won't start: what it means", "idea": "Car clicks but won't start", "domain": "automotive"})
        with self.assertRaises(ApprovalError) as ctx:
            self._edit(p, [{"text": "The evidence points to the solenoid.", "type": "technical", "claim_ids": [cid], "procedure": "professional_test"}])
        self.assertIn("evidence system", str(ctx.exception))

    def test_legacy_projects_keep_the_frozen_phase31_labels(self) -> None:
        p, cid = self._project({"question": "Why does my car battery keep dying overnight?"})   # no domain: legacy writer mode
        self._edit(p, [{"text": "The solenoid is the likely fault.", "type": "technical", "claim_ids": [cid], "procedure": PROCEDURES[0]}])
        with self.assertRaises(ApprovalError):
            self._edit(p, [{"text": "The solenoid is the likely fault.", "type": "technical", "claim_ids": [cid], "procedure": "professional_test"}])


if __name__ == "__main__":
    unittest.main()
