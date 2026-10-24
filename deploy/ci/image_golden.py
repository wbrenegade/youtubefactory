"""Deterministic image artifacts for dependency upgrades (e.g. Pillow): render fixed frames + thumbnails from EXISTING render inputs
(fixture render_content + narration timing manifests, and one real project), read-only, into OUT_DIR. No TTS, no network, no paid calls.

    python deploy/ci/image_golden.py OUT_DIR                 # render with the current interpreter's Pillow
    python deploy/ci/image_golden.py --compare DIR_A DIR_B   # pixel comparison report (JSON)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "fixtures" / "domain_render" / "output"
CASES = [(d, FIXTURES / d / "render_content.json", FIXTURES / "logs" / f"fixture_{d}_manifest.json")
         for d in ("general_education", "history", "personal_finance", "science", "technology")]
CASES.append(("automotive_brake", ROOT / "projects" / "why_does_my_car_shake_when_braking" / "render_content.json",
              ROOT / "logs" / "p3_why_does_my_car_shake_when_braking_manifest.json"))
FRACTIONS = (0.05, 0.25, 0.5, 0.75, 0.95)


def render(out: Path) -> dict:
    import PIL

    from scripts.youtube_factory.content import load_video_spec
    from scripts.youtube_factory.core.profiles import load_profile
    from scripts.youtube_factory.core.themes import apply_theme
    from scripts.youtube_factory.renderer_v2 import VideoRenderer

    out.mkdir(parents=True, exist_ok=True)
    report = {"pillow": PIL.__version__, "cases": {}}
    for name, content, manifest in CASES:
        if not content.is_file() or not manifest.is_file():
            report["cases"][name] = "skipped (inputs missing)"
            continue
        spec = load_video_spec(content)
        man = json.loads(manifest.read_text(encoding="utf-8"))
        job = {"video_spec": spec, "fps": int(spec["fps"]),
               "scenes": [{"id": s["id"], "duration": s["duration_seconds"], "sentences": [(x["start"], x["end"], x["text"]) for x in s["sentences"]]}
                          for s in man["scenes"]]}
        profile_id = spec.get("profile") or ("automotive" if name.startswith("automotive") else name)
        try:
            theme = (load_profile(ROOT, profile_id).get("branding") or {}).get("visual_theme") or load_profile(ROOT, profile_id).get("default_theme")
        except Exception:  # noqa: BLE001
            theme = None
        files = []
        ctx = apply_theme(ROOT, theme) if theme else _null()
        with ctx:
            r = VideoRenderer(job)
            for f in FRACTIONS:
                idx = min(r.frame_count - 1, int(r.frame_count * f))
                p = out / f"{name}_frame_{idx:06d}.png"
                r.render_frame(idx).convert("RGB").save(p, optimize=False)
                files.append(p.name)
            thumb = out / f"{name}_thumbnail.png"
            if (spec.get("thumbnail") or {}).get("engine") == "generic":
                from scripts.youtube_factory.thumbnail_generic import render_thumbnail_generic

                render_thumbnail_generic(spec, thumb)
            else:
                from scripts.youtube_factory.thumbnail_v2 import render_thumbnail_v2

                render_thumbnail_v2(spec, thumb)
            files.append(thumb.name)
        report["cases"][name] = {"theme": theme, "frames": r.frame_count, "files": files}
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


class _null:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


def compare(a: Path, b: Path) -> dict:
    import numpy as np
    from PIL import Image

    rows, worst = [], 0.0
    for fa in sorted(a.glob("*.png")):
        fb = b / fa.name
        if not fb.is_file():
            rows.append({"file": fa.name, "status": "missing in B"})
            continue
        x = np.asarray(Image.open(fa).convert("RGB"), dtype=np.int16)
        y = np.asarray(Image.open(fb).convert("RGB"), dtype=np.int16)
        if x.shape != y.shape:
            rows.append({"file": fa.name, "status": f"size differs {x.shape} vs {y.shape}"})
            worst = 255.0
            continue
        d = np.abs(x - y)
        changed = float((d.max(axis=2) > 0).mean() * 100)
        visible = float((d.max(axis=2) > 8).mean() * 100)
        worst = max(worst, float(d.max()))
        rows.append({"file": fa.name, "identical": bool(d.max() == 0), "maxDiff": int(d.max()), "meanDiff": round(float(d.mean()), 4),
                     "pctPixelsChanged": round(changed, 4), "pctPixelsChangedOver8": round(visible, 4)})
    return {"files": len(rows), "identical": sum(1 for r in rows if r.get("identical")), "worstMaxDiff": worst, "rows": rows}


if __name__ == "__main__":
    if sys.argv[1] == "--compare":
        print(json.dumps(compare(Path(sys.argv[2]), Path(sys.argv[3])), indent=1))
    else:
        print(json.dumps(render(Path(sys.argv[1])), indent=1))
