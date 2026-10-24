"""Phase 8 domain render fixtures (fixtures/domain_render/<domain>/fixture.json): NON-PUBLISHABLE TEST material.

Each fixture is rendered through the same code production uses (cards -> checks -> storyboard -> theme ->
run_pipeline_v2 -> visual QC -> metadata -> ready_for_review packaging), but every output stays under
fixtures/domain_render/output/. Fixtures are never projects: they are invisible to the idea queue, topic
discovery and duplicate detection, and `factory.py publish` refuses them.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Callable

from ..phase3.evidence import Claim, EvidencePack, Source
from .branding import all_brand_labels, branding
from .metadata_generic import build_metadata
from .profiles import load_profile
from .themes import apply_theme

FIXTURE_DOMAINS = ("technology", "science", "history", "personal_finance", "general_education")
TEST_SOURCE_URL = "https://example.invalid/test-only"
NOTICE = "NON-PUBLISHABLE TEST FIXTURE: synthetic narration and TEST ONLY evidence; layout/render validation only."


def fixture_dir(root: Path) -> Path:
    return root / "fixtures" / "domain_render"


def output_dir(root: Path) -> Path:
    return fixture_dir(root) / "output"


def load_fixture(root: Path, domain: str) -> dict[str, Any]:
    return json.loads((fixture_dir(root) / domain / "fixture.json").read_text(encoding="utf-8"))


def build(root: Path, fx: dict[str, Any]) -> tuple[dict[str, Any], EvidencePack, dict[str, Any], dict[str, str]]:
    """Fixture -> (script, TEST ONLY evidence pack, cards, headlines). Every technical sentence cites its own TEST claim."""
    src = Source("S1", TEST_SOURCE_URL, "example.invalid", 1, "ok", "TEST ONLY FIXTURE SOURCE (not a real source)")
    claims: list[Claim] = []
    sections, cards, heads = [], {}, {}
    for sec in fx["sections"]:
        scenes = []
        for i, sc in enumerate(sec["scenes"], start=1):
            sents = []
            for st in sc["sentences"]:
                ids = []
                if st.get("t", True):
                    cid = f"C{len(claims) + 1}"
                    claims.append(Claim(cid, st["text"], "S1", st["text"], True, "verified", "TEST_ONLY_fixture", fx["idea"], ["TEST ONLY fixture claim"]))
                    ids = [cid]
                sents.append({"text": st["text"], "type": "technical" if ids else "nontechnical", "claim_ids": ids, "procedure": "none"})
            scenes.append({"narration": " ".join(s["text"] for s in sents), "claim_ids": sorted({c for s in sents for c in s["claim_ids"]}), "sentences": sents})
            key = f"{sec['id']}/scene{i}"
            cards[key] = sc["visual"]
            heads[key] = sc["headline"]
        sections.append({"id": sec["id"], "kind": sec["kind"], "title": sec["title"], "procedure_context": "none", "scenes": scenes})
    script = {"topic": fx["idea"], "domain": fx["profile"], "fixture": True, "sections": sections}
    return script, EvidencePack([src], claims), cards, heads


def prepare(root: Path, domain: str) -> dict[str, Any]:
    """Build and save the fixture's derived inputs (evidence, cards, storyboard, metadata, thumbnail) next to fixture.json."""
    from ..phase3.checks import run_checks
    from ..phase3.onscreen import GENERIC_SUBHEAD, apply_cards
    from ..phase3.storyboard import build_storyboard

    fx = load_fixture(root, domain)
    profile = load_profile(root, fx["profile"])
    script, pack, cards, heads = build(root, fx)
    subs = {k: v for k, v in fx.get('subheads', {}).items()}
    apply_cards(script, cards, heads, subheads=subs, kind_subheads=GENERIC_SUBHEAD, limit=72)
    flags = run_checks(script, pack, root, None)
    allowed = {"placeholder_visual"}  # TEST placeholders exist on purpose in fixture mode
    blocking = [f.to_json() for f in flags if f.severity == "block" and f.kind not in allowed]
    board = build_storyboard(script, 134.0)
    meta = build_metadata(idea=fx["idea"], profile=profile, script=script, sources=[{"title": "TEST ONLY FIXTURE SOURCE", "url": TEST_SOURCE_URL}], fixture=True)
    thumb = {"engine": "generic", "style": fx["thumbnail"].get("style") or branding(profile)["thumbnail_style"], **fx["thumbnail"]}
    meta["thumbnail"] = thumb
    d = fixture_dir(root) / domain
    for name, data in (("evidence.json", {"notice": NOTICE, **pack.to_json()}), ("cards.json", {"notice": NOTICE, "headlines": heads, "cards": cards}),
                       ("storyboard.json", {"notice": NOTICE, **board}), ("metadata.json", meta), ("thumbnail.json", {"notice": NOTICE, **thumb}),
                       ("checks.json", {"notice": NOTICE, "blocking": blocking, "flags": [f.to_json() for f in flags]})):
        (d / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"fixture": fx, "profile": profile, "script": script, "board": board, "meta": meta, "thumb": thumb, "blocking": blocking, "flags": flags}


def render_fixture(root: Path, domain: str, *, progress: Callable[[str], None] = print, workers: int | None = None) -> dict[str, Any]:
    from ..phase3.storyboard import to_render_content
    from ..pipeline_v2 import run_pipeline_v2
    from .pipeline import package_ready_for_review
    from .visual_qc import visual_qc

    prep = prepare(root, domain)
    fx, profile, meta = prep["fixture"], prep["profile"], prep["meta"]
    brand = branding(profile)
    out = output_dir(root)
    work = out / domain
    work.mkdir(parents=True, exist_ok=True)
    if prep["blocking"]:
        return {"domain": domain, "passed": False, "stopped": "fixture content has blocking check flags", "blocking": prep["blocking"]}
    video_id = f"fixture_{domain}"
    from .narration_config import render_audio_settings

    content = to_render_content(prep["board"], video_id=video_id, title=meta["titles"][0], thumbnail=prep["thumb"], series=brand["brand_label"], root=root,
                                audio_settings=render_audio_settings(root, profile))
    content.update({"fixture": True, "profile": profile["id"], "notice": NOTICE})
    content_path = work / "render_content.json"
    content_path.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
    theme = brand["visual_theme"]
    progress(f"[{domain}] rendering with theme {theme}, brand {brand['brand_label']}")
    with apply_theme(root, theme):
        result = run_pipeline_v2(project_root=root, content_path=content_path, workers=workers, output_root=out, fixture_mode=True)
    pipeline_qc = json.loads(Path(result.qc_path).read_text(encoding="utf-8"))
    qc = visual_qc(content, pipeline_qc, profile_id=profile["id"], brand_label=brand["brand_label"], all_brand_labels=all_brand_labels(root), fixture_mode=True)
    qc.update({"notice": NOTICE, "duration_seconds": round(result.duration_seconds, 2), "theme": theme, "narration_engine": result.engine,
               "scene_types": [sc["visual"]["type"] for sc in content["scenes"]]})
    duration_ok = 45.0 <= result.duration_seconds <= 75.0
    if not duration_ok:
        qc["warnings"].append(f"duration {result.duration_seconds:.1f}s is outside the 45-75s fixture target")
    (work / "qc.json").write_text(json.dumps(qc, indent=2, ensure_ascii=False), encoding="utf-8")
    manifest = json.loads((out / "logs" / f"{video_id}_manifest.json").read_text(encoding="utf-8"))
    chaps, seen = [], set()
    for sc, msc in zip(content["scenes"], manifest["scenes"]):
        title = (sc.get("chapter") or {}).get("title")
        if title and title not in seen:
            seen.add(title)
            chaps.append({"start_seconds": round(msc["start_seconds"]), "title": title})
    meta = build_metadata(idea=fx["idea"], profile=profile, script=prep["script"], sources=[{"title": "TEST ONLY FIXTURE SOURCE", "url": TEST_SOURCE_URL}],
                          manifest_chapters=chaps, fixture=True)
    meta["thumbnail"] = prep["thumb"]
    (work / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    narration = "\n\n".join(f"{sec['title'].upper()}\n\n" + " ".join(st["text"] for sc in sec["scenes"] for st in sc["sentences"]) for sec in prep["script"]["sections"])
    (work / "narration.txt").write_text(narration + "\n", encoding="utf-8")
    (work / "research_report.md").write_text(f"# TEST ONLY research report\n\n{NOTICE}\n\nAll evidence is synthetic (source: {TEST_SOURCE_URL}).\n", encoding="utf-8")
    (work / "coverage_matrix.md").write_text(f"# TEST ONLY coverage matrix\n\n{NOTICE}\n\nNot evaluated: fixture evidence is synthetic.\n", encoding="utf-8")
    frames = extract_frames(Path(result.video_path), manifest, work / "frames")
    package = package_ready_for_review(work / "ready_for_review", {
        "video": Path(result.video_path), "thumbnail": Path(result.thumbnail_path), "narration": work / "narration.txt",
        "research_report": work / "research_report.md", "coverage_matrix": work / "coverage_matrix.md", "metadata": work / "metadata.json", "qc": work / "qc.json"},
        fixture=True, publish_hint="(fixtures cannot be published)")
    return {"domain": domain, "passed": qc["passed"] and duration_ok, "video": str(result.video_path), "thumbnail": str(result.thumbnail_path),
            "qc": str(work / "qc.json"), "duration_seconds": round(result.duration_seconds, 2), "theme": theme, "brand": brand["brand_label"],
            "layout_diversity": qc["checks"]["layout_diversity"], "warnings": qc["warnings"], "errors": qc["errors"], "frames": frames,
            "package": package, "scene_types": qc["scene_types"]}


def extract_frames(video: Path, manifest: dict[str, Any], dest: Path) -> list[str]:
    """One frame per scene (70% through it, after reveals) for human inspection."""
    dest.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, sc in enumerate(manifest["scenes"]):
        t = sc["start_seconds"] + sc["duration_seconds"] * 0.7
        p = dest / f"scene_{i + 1:02d}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", str(p)], check=False)
        if p.exists():
            paths.append(str(p))
    return paths
