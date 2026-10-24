"""Freeze pre-Phase-7 automotive behavior as regression fixtures (run once BEFORE the Phase 7 refactor).

Writes tests/fixtures/p7_automotive_baseline.json with: the exact multipass prompts (system + user) for
passes 1-4 on a fixed fake input, the P0420 research policy, and check results for the battery and P0420 projects.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3 import multipass as M  # noqa: E402
from scripts.youtube_factory.phase3.checks import run_checks  # noqa: E402
from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack, Source  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402


class Capture:
    def __init__(self):
        self.calls = []

    def generate_json(self, system, prompt, *, purpose, **kw):
        self.calls.append({"purpose": purpose, "system": system, "prompt": prompt})
        return {"findings": [], "summary": "", "sections": []}


def fake_inputs():
    pack = EvidencePack([Source("S1", "https://example.org/a", "example.org", 1, "ok", "A")],
                        [Claim(f"C{i}", f"Fact number {i} about the topic.", "S1", f"exact quote number {i} about the topic here", True, "verified", "m") for i in range(1, 7)])
    targets = {"wpm": 134.0, "min": 937, "max": 1205, "target": 1071, "minutes": [7.0, 9.0]}
    plan = {"sections": [{"id": "s1", "kind": "hook", "title": "Hook", "claim_ids": ["C1"], "target_words": 100}]}
    script = {"sections": [{"id": "s1", "kind": "hook", "title": "Hook", "sentences": [{"text": "A sentence.", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]}]}
    review = {"findings": [{"id": "R1", "severity": "major", "category": 9, "sentence": "A sentence.", "explanation": "x", "claim_ids": ["C1"], "correction": "y"}]}
    return pack, targets, plan, script, review


def capture_prompts(ctx=None):
    pack, targets, plan, script, review = fake_inputs()
    cap = Capture()
    kw = {} if ctx is None else {"ctx": ctx}
    M.pass1_plan(cap, "Why does my car battery keep dying?", pack, targets, **kw)
    M.pass2_write(cap, "Why does my car battery keep dying?", pack, plan, targets, **kw)
    M.pass3_review(cap, "Why does my car battery keep dying?", pack, plan, script, **kw)
    M.pass4_revise(cap, "Why does my car battery keep dying?", pack, plan, script, review, targets, **kw)
    return cap.calls


def check_summary(slug: str) -> dict:
    p = Project(ROOT, slug)
    script = p.read("script.json")
    targets = script.get("targets") or {"min": 937, "max": 1205}
    flags = run_checks(script, p.evidence(), ROOT, (targets["min"], targets["max"]))
    return {"flags": sorted([f.severity, f.kind, f.where, f.message] for f in flags)}


def main() -> None:
    from scripts.youtube_factory.phase5.policy import load_policy

    p = Project(ROOT, "code_p0420")
    pol = load_policy(ROOT, p.read("topic.json"), p.dir)
    pol.pop("layers", None)
    out = {
        "multipass_prompts": capture_prompts(),
        "p0420_policy_sha": hashlib.sha256(json.dumps(pol, sort_keys=True).encode()).hexdigest(),
        "p0420_questions": [q["id"] for q in pol["questions"]],
        "checks": {slug: check_summary(slug) for slug in ("battery_keeps_dying_longform", "code_p0420")},
    }
    path = ROOT / "tests" / "fixtures" / "p7_automotive_baseline.json"
    path.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print("wrote", path, {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in out.items()})


if __name__ == "__main__":
    main()
