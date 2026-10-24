"""Phase 8.2.2 tests: scope-aware numeric conflicts, human conflict resolutions, failure clearing with history,
and the wrong-interpreter guard. No network, no paid calls."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack, Source, flag_conflicts, load_policy as load_vpolicy  # noqa: E402
from scripts.youtube_factory.phase5.conflicts import apply_numeric_scope, classify_pair  # noqa: E402
from scripts.youtube_factory.phase5.run import postprocess  # noqa: E402

TECH_SC = load_profile(ROOT, "technology")["specific_context"]
C21 = "During peak periods, the majority of tested ISPs provided actual speeds generally 80 percent or better than advertised rates."
C26 = "Hughes customers experienced a drop in the ratio of median download speed to advertised speed from 243% during off-peak hours to 166% during peak hours."


def verdict(a, b):
    return classify_pair(a, b, TECH_SC)


class ScopeAwareConflictTests(unittest.TestCase):
    def test_aggregate_vs_provider_is_compatible(self):
        v = verdict("Most tested ISPs delivered at least 80% of advertised speed.", "Hughes customers saw 60% of advertised speed during peak hours.")
        self.assertEqual((v["verdict"], v["reason"]), ("compatible", "different_scope"))
        v = verdict(C21, C26)
        self.assertEqual((v["verdict"], v["reason"]), ("compatible", "different_scope"))

    def test_national_aggregate_vs_subgroup_is_compatible(self):
        v = verdict("Average latency was 30 ms nationally.", "Provider X averaged 55 ms.")
        self.assertEqual(v["verdict"], "compatible")
        self.assertEqual(v["reason"], "different_scope")

    def test_same_entity_metric_period_different_values_is_conflict(self):
        v = verdict("Provider X averaged 30 ms during the same test period.", "Provider X averaged 55 ms during the same test period.")
        self.assertEqual(v["verdict"], "conflict")
        v = verdict("The boiling point under these stated conditions was 100°C.", "The boiling point under the same stated conditions was 90°C.")
        self.assertEqual(v["verdict"], "conflict")

    def test_units_are_normalized_or_held(self):
        same = verdict("Provider X averaged 30 ms latency during the test period.", "Provider X averaged 0.03 seconds latency during the test period.")
        self.assertEqual((same["verdict"], same["reason"]), ("compatible", "same_value"))
        diff = verdict("Provider X averaged 30 ms latency during the test period.", "Provider X averaged 0.055 seconds latency during the test period.")
        self.assertEqual(diff["verdict"], "conflict")
        unknown = verdict("Speeds reached 20 furlongs in tests of the router.", "Speeds reached 30 furlongs in tests of the router.")
        self.assertEqual((unknown["verdict"], unknown["reason"]), ("needs_review", "unknown_units"))
        kinds = verdict("Router throughput was 300 Mbps in the lab.", "Router latency was 30 ms in the lab.")
        self.assertEqual(kinds["reason"], "different_metrics")

    def test_unresolved_scope_is_needs_review(self):
        v = verdict("Comcast and Verizon customers averaged 40 ms during peak hours.", "Comcast customers averaged 70 ms during peak hours.")
        self.assertEqual(v["verdict"], "needs_review")

    def test_different_periods_and_bounds(self):
        self.assertEqual(verdict("Provider X averaged 30 ms during off-peak hours.", "Provider X averaged 55 ms during peak hours.")["reason"], "different_period")
        self.assertEqual(verdict("Provider X delivered 80 percent or better of advertised speed.", "Provider X delivered 60 percent of advertised speed.")["reason"],
                         "bound_not_value")
        self.assertNotEqual(verdict("The value under the same conditions was 100°C.", "The value under the same conditions was 90°C.")["reason"], "bound_not_value")

    def test_shared_values_and_generic_words_are_not_subjects(self):
        v = verdict("Some wireless devices can broadcast and receive both 2.4 GHz and 5 GHz signals.",
                    "Some WiFi devices like smart speakers use the 2.4 GHz band to transfer real-time audio.")
        self.assertEqual(v["verdict"], "compatible")


def _pack(texts, tier=1):
    src = Source("S1", "https://x.gov/r", "x.gov", tier, "ok")
    return EvidencePack([src], [Claim(f"C{i + 1}", t, "S1", t, True, "verified", "paid_grounded_p51") for i, t in enumerate(texts)])


class HumanResolutionTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _ann(self, generic):
        return {"specific_context": dict(TECH_SC) if generic else None, "claims": {"C1": {}, "C2": {}}, "sources_meta": {"S1": {"tier": "A"}}}

    def test_human_reviewed_false_positive_stays_resolved(self):
        a = "Provider X averaged 30 ms latency during the measured test period in the report."
        b = "Provider X averaged 55 ms latency during the measured test period in the report."
        (self.dir / "conflict_resolutions.json").write_text(json.dumps({"resolutions": [
            {"a": "C1", "b": "C2", "status": "resolved_compatible", "reason": "different_scope", "reviewer": "human", "decided_at": "2026-10-10"}]}), encoding="utf-8")
        pack, ann = _pack([a, b]), self._ann(True)
        vpolicy = load_vpolicy(ROOT)
        for _ in range(2):  # stays resolved on every rerun
            postprocess(pack, ann, vpolicy, self.dir)
            self.assertEqual([c.status for c in pack.claims], ["verified", "verified"])
        self.assertTrue(any(n.startswith("human-reviewed conflict with C2: resolved_compatible") for n in pack.claim("C1").notes))
        self.assertEqual(sum(1 for n in pack.claim("C1").notes if n.startswith("human-reviewed")), 1)  # no note pile-up
        audit = ann["numeric_conflict_review"][0]
        self.assertEqual(audit["verdict"], "conflict")  # the detector's own verdict is preserved in the audit trail
        self.assertEqual(audit["human_resolution"]["status"], "resolved_compatible")

    def test_without_resolution_a_real_conflict_stays_disputed(self):
        a = "Provider X averaged 30 ms latency during the measured test period in the report."
        b = "Provider X averaged 55 ms latency during the measured test period in the report."
        pack, ann = _pack([a, b]), self._ann(True)
        postprocess(pack, ann, load_vpolicy(ROOT), self.dir)
        self.assertEqual([c.status for c in pack.claims], ["disputed", "disputed"])

    def test_automotive_detection_unchanged(self):
        a = "A fully charged battery reads 12.6 volts at rest after the surface charge is removed."
        b = "A fully charged battery reads 12.4 volts at rest after the surface charge is removed."
        ref = _pack([a, b])
        flag_conflicts(ref)
        pack, ann = _pack([a, b]), self._ann(False)
        postprocess(pack, ann, load_vpolicy(ROOT), self.dir)
        self.assertEqual([c.status for c in pack.claims], [c.status for c in ref.claims])
        self.assertEqual([c.status for c in pack.claims], ["disputed", "disputed"])
        stats = apply_numeric_scope(pack, ann, load_vpolicy(ROOT), self.dir, generic=False)
        self.assertEqual(stats["pairs_checked"], 0)

    def test_wifi_project_resolution_recorded(self):
        path = ROOT / "projects" / "why_does_wi_fi_get_slower_at_night" / "conflict_resolutions.json"
        if not path.exists():
            self.skipTest("Wi-Fi project not present")
        r = json.loads(path.read_text(encoding="utf-8"))["resolutions"][0]
        self.assertEqual((r["a"], r["b"], r["status"], r["reason"]), ("C21", "C26", "resolved_compatible", "different_scope"))
        self.assertTrue(r["reviewer"].startswith("human"))
        self.assertTrue(r["original_detection"]["notes"])


class FailureClearingTests(unittest.TestCase):
    def test_clear_failure_keeps_history(self):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.phase3.project import Project
        root = Path(tempfile.mkdtemp())
        try:
            (root / "projects" / "p").mkdir(parents=True)
            p = Project(root, "p")
            S.init(p, "idea")
            S.advance(p, "classified")
            S.advance(p, "researching")
            S.fail(p, "research", "ModuleNotFoundError: No module named 'PIL'")
            S.clear_failure(p, "environment error")
            pipe = S.pipeline(p)
            self.assertEqual(pipe["state"], "researching")
            self.assertIsNone(pipe["failed"])
            self.assertTrue(any(h.get("state") == "failed" for h in pipe["history"]))
            self.assertEqual(pipe["cleared_failures"][0]["error"], "ModuleNotFoundError: No module named 'PIL'")
            with self.assertRaises(S.StateError):
                S.clear_failure(p, "not failed")
        finally:
            shutil.rmtree(root, ignore_errors=True)


class EnvCheckTests(unittest.TestCase):
    def test_wrong_interpreter_message(self):
        from scripts.youtube_factory.envcheck import environment_problem
        root = Path(tempfile.mkdtemp())
        try:
            (root / ".venv" / "Scripts").mkdir(parents=True)
            (root / ".venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
            msg = environment_problem(root, find_spec=lambda m: None if m == "PIL" else object(), executable="C:/Python313/python.exe")
            self.assertIn("outside its project virtual environment", msg)
            self.assertIn(".venv\\Scripts\\python.exe factory.py", msg)
            self.assertIsNone(environment_problem(root, find_spec=lambda m: object(), executable="C:/Python313/python.exe"))  # packages present: fine
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_no_venv_suggests_install(self):
        from scripts.youtube_factory.envcheck import environment_problem
        root = Path(tempfile.mkdtemp())
        try:
            msg = environment_problem(root, find_spec=lambda m: None, executable="/usr/bin/python3")
            self.assertIn("pip install -r requirements.txt", msg)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
