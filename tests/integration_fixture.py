"""Phase 3 end-to-end integration test with a clearly labeled FIXTURE project.

The script and metadata below are HUMAN-AUTHORED TEST DATA, not AI output. Evidence comes from
short excerpts of real pages (fetched 2026-10-04) stored in tests/fixtures/sources/, and every
claim's quote is verified mechanically against those excerpts.

It exercises: project creation with dedupe override, evidence + claim verification, script
checks, storyboard, review packet, approval gate (render refused before approval and after
tampering), render through Kokoro + the Phase 2 renderer, chapters, and ffprobe validation.

Run:  .\\.venv\\Scripts\\python.exe tests\\integration_fixture.py
Output: videos/p3_fixture_battery_drain_demo.mp4 (never touches video_001 / video_001_v2)
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.config import load_settings  # noqa: E402
from scripts.youtube_factory.phase3.evidence import EvidencePack, fetch_sources, load_policy  # noqa: E402
from scripts.youtube_factory.phase3.metadata import cited_sources, compose_description  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402
from scripts.youtube_factory.phase3.workflow import add_manual_claim, check_and_storyboard, create_project, render  # noqa: E402

SLUG = "fixture_battery_drain_demo"
FIX = ROOT / "tests" / "fixtures" / "sources"
SOURCES = {
    "https://www.fluke.com/en-us/learn/blog/digital-multimeters/how-to-find-parasitic-battery-drain-with-a-multimeter": "fluke_parasitic_drain.txt",
    "https://www.optimabatteries.com/experience/blog/time-to-check-your-battery-voltage!": "optima_battery_voltage.txt",
    "https://www.optimabatteries.com/experience/blog/how-do-you-know-if-your-car-battery-is-bad": "optima_bad_battery.txt",
}
CLAIMS = [
    ("S1", "A parasitic drain occurs when a vehicle continues drawing current from the battery after the engine is off.", "A parasitic drain is current drawn from the battery after the engine is off."),
    ("S3", "try to fully-charge your battery to at least 12.6 volts and have it load-tested", "Charge the battery to at least 12.6 volts and have it load tested."),
    ("S3", "Partially or fully-discharged batteries may not provide accurate test results", "Partially discharged batteries may not give accurate test results."),
    ("S1", "Let the vehicle sit for 10–45 minutes so modules can enter sleep mode.", "Let the vehicle sit 10 to 45 minutes so modules can enter sleep mode."),
    ("S1", "Do not crank the engine or operate high-current devices while the multimeter is in current mode.", "Do not crank the engine while the multimeter is in current mode."),
    ("S1", "Disconnect the negative battery cable. Connect the red lead to the battery post, and the black lead to the cable you removed.", "The meter goes in series between the negative post and the removed negative cable."),
    ("S2", "Whenever any lead-acid battery is discharged below 12.4 volts and is allowed to sit in that state, sulfation begins to form in the battery", "Below 12.4 volts, sulfation begins to form in a lead-acid battery."),
]


def scene(narration, headline, subhead, captions, visual, claim_ids=(), key_points=()):
    return {"narration": narration, "headline": headline, "subhead": subhead, "captions": list(captions), "visual": visual, "claim_ids": list(claim_ids), "key_points": list(key_points)}


SCRIPT_SECTIONS = [
    ("hook", "The Dead-Battery Morning", [
        scene("Your car was fine last night. This morning it will not start. Before you buy a new battery, find out why it went flat.",
              "Dead Again This Morning?", "Find the cause before buying parts.", ["Find out why it went flat before buying parts."], {"type": "overnight_failure"}),
    ]),
    ("cause", "What a Parasitic Drain Is", [
        scene("One common cause is a parasitic drain. That is current drawn from the battery after the engine is off, so the battery slowly empties while the car sits.",
              "Parasitic Drain", "Current that flows with the engine off.", ["Current keeps flowing after the engine is off."],
              {"type": "callout", "statement": "Current keeps flowing after the engine is off.", "detail": "The battery slowly empties while the car sits.", "icon": "battery", "tone": "warn"}, ["C1"],
              [{"text": "Happens with the engine off", "cue": "engine is off"}]),
    ]),
    ("diagnosis", "Test Before You Replace", [
        scene("Start with the battery itself. Charge it to at least 12.6 volts and have it load tested, because a partially discharged battery may not give accurate test results.",
              "Charge, Then Load Test", "A flat battery can fail a test it would pass.", ["Charge to at least 12.6 volts, then load test."],
              {"type": "checklist", "steps": [{"title": "Charge fully", "detail": "At least 12.6 volts", "cue": "Charge it"}, {"title": "Load test", "detail": "Load or conductance tester", "cue": "load tested"}, {"title": "Then check draw", "detail": "Only after the battery passes", "cue": "accurate test"}]},
              ["C2", "C3"], [{"text": "Charge before testing", "cue": "Charge it"}]),
        scene("To measure the drain, the meter goes in series between the negative post and the removed negative cable. Then let the car sit 10 to 45 minutes so the modules can go to sleep.",
              "Measure Key-Off Draw", "Meter in series, modules asleep.", ["Meter in series, then wait for modules to sleep."],
              {"type": "flow", "nodes": [{"text": "Meter in series on negative", "cue": "in series"}, {"text": "Wait 10 to 45 minutes", "cue": "let the car sit"}, {"text": "Read the sleeping draw", "cue": "go to sleep"}]},
              ["C6", "C4"]),
    ]),
    ("safety", "Protect Yourself and the Meter", [
        scene("Wear eye protection around the battery, and disconnect the negative cable first. Do not crank the engine while the multimeter is in current mode.",
              "Safety First", "Eye protection, negative cable first.", ["Never crank with the meter in current mode."],
              {"type": "safety_warning", "statement": "Never crank with the meter in current mode", "detail": "Wear eye protection and disconnect the negative cable first."}, ["C5"]),
    ]),
    ("mistakes", "Why Guessing Costs More", [
        scene("Do not just swap the battery. If it keeps going flat and sits below 12.4 volts, sulfation begins to form, and the new battery can be damaged too.",
              "Guessing vs Testing", "A new battery will not fix a drain.", ["A new battery will not fix a drain."],
              {"type": "comparison", "left": {"title": "Guessing", "tone": "bad", "items": ["Buy a new battery", "Problem comes back"]}, "right": {"title": "Testing", "tone": "good", "items": ["Charge and load test", "Measure key-off draw"]}}, ["C7"]),
    ]),
    ("ending", "The Answer", [
        scene("So why does the battery keep dying? Test the battery first, then measure the key-off draw, and fix the circuit that stays awake.",
              "Test, Then Fix", "Replace only what fails.", ["Test first. Replace only what fails."],
              {"type": "bullet_list", "items": [{"text": "Test the battery", "icon": "battery", "cue": "Test the battery"}, {"text": "Measure key-off draw", "icon": "gauge", "cue": "key-off draw"}, {"text": "Fix the awake circuit", "icon": "wrench", "cue": "fix the circuit"}]}),
    ]),
]


def main() -> int:
    settings = load_settings(ROOT)
    proj = Project(ROOT, SLUG)
    if proj.dir.exists():
        shutil.rmtree(proj.dir)  # fixture is fully regenerated each run
    proj = create_project(settings, "Why does my car battery keep dying? (pipeline fixture)", slug=SLUG, fixture=True,
                          allow_related="FIXTURE: integration test of the Phase 3 pipeline; not for publication")

    pack = EvidencePack()
    pages = {url: ("text/html", f"<html><head><title>{name}</title></head><body><p>{(FIX / name).read_text(encoding='utf-8')}</p></body></html>".encode("utf-8")) for url, name in SOURCES.items()}
    fetch_sources(pack, list(SOURCES), proj.dir / "sources", load_policy(ROOT), fetcher=lambda u: (200, {"content-type": pages[u][0]}, pages[u][1]))
    pack.save(proj.path("evidence.json"))
    for sid, quote, text in CLAIMS:
        claim = add_manual_claim(settings, proj, source_id=sid, quote=quote, text=text)
        assert claim.status == "verified", (claim.id, claim.status, claim.notes)
    print(f"evidence: {len(CLAIMS)} human claims, all quotes verified against source excerpts")

    script = {
        "topic": "Why does my car battery keep dying?",
        "generated_by": "FIXTURE: human-authored test script (not AI-generated)",
        "targets": {"min": 100, "max": 400, "target": 200, "wpm": 161.0, "wpm_source": "fixture", "minutes": [0.6, 2.5]},
        "sections": [{"id": f"s{i}", "kind": k, "title": t, "goal": "fixture", "scenes": sc} for i, (k, t, sc) in enumerate(SCRIPT_SECTIONS, start=1)],
    }
    script["word_count"] = sum(len(s["narration"].split()) for sec in script["sections"] for s in sec["scenes"])
    script["estimated_minutes"] = round(script["word_count"] / 161.0, 2)
    proj.write("script.json", script)
    summary = check_and_storyboard(settings, proj)
    print(f"checks: {summary}")
    for f in proj.flags():
        print(f"  flag {f.id} [{f.severity}/{f.kind}] {f.where}: {f.message}")
    assert summary["blocking"] == 0, "fixture script must not contain blocking issues"

    try:
        render(settings, proj)
        raise AssertionError("render must be refused before approval")
    except ApprovalError as exc:
        print(f"OK render refused before approval: {str(exc)[:90]}...")

    for f in proj.unresolved():
        proj.resolve(f.id, "fixture-test", "Fixture run: flag reviewed by the integration test harness.")
    proj.approve("fixture-test", confirm_reviewed=True)

    tampered = proj.read("script.json")
    original = json.dumps(tampered)
    tampered["sections"][0]["scenes"][0]["narration"] += " Tampered."
    proj.write("script.json", tampered)
    try:
        proj.check_render_allowed()
        raise AssertionError("render must be refused after post-approval edits")
    except ApprovalError as exc:
        print(f"OK stale approval detected: {str(exc)[:80]}...")
    proj.path("script.json").write_text(original, encoding="utf-8")
    proj.write("script.json", json.loads(original))
    proj.check_render_allowed()

    meta = {
        "titles": ["Why Your Car Battery Keeps Dying (Fixture)", "Battery Drain Test Basics (Fixture)", "Test Before You Replace (Fixture)"],
        "thumbnail_headlines": [{"line_1": "BATTERY DEAD", "line_2": "AGAIN?", "tagline": "PIPELINE FIXTURE"}] * 3,
        "description": "FIXTURE VIDEO for testing the YouTubeFactory Phase 3 pipeline. Human-authored test script covering parasitic drain basics, charging and load testing the battery, measuring key-off draw with the meter in series, and the safety rule about cranking. Not for publication.",
        "affiliate_categories": ["digital multimeter", "battery charger", "battery load tester"],
        "generated_by": "FIXTURE: human-authored",
        "selected": {"title": 0, "thumbnail": 0},
    }
    meta["sources"] = cited_sources(proj.read("script.json"), proj.evidence())
    meta["description_full"] = compose_description(meta, [], meta["sources"])
    proj.write("metadata.json", meta)

    report = render(settings, proj)
    video = Path(report["video"])
    assert video.name == "p3_fixture_battery_drain_demo.mp4", video
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)], capture_output=True, text=True, check=True).stdout)
    v = next(s for s in probe["streams"] if s["codec_type"] == "video")
    a = next(s for s in probe["streams"] if s["codec_type"] == "audio")
    assert (v["codec_name"], v["width"], v["height"]) == ("h264", 1920, 1080), v
    assert a["codec_name"] == "aac", a
    assert report["qc_passed"], report
    print(f"OK rendered {video} ({float(probe['format']['duration']):.2f}s, {v['codec_name']} {v['width']}x{v['height']}, {a['codec_name']} {a['sample_rate']} Hz)")
    print(f"chapters: {report['chapters']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
