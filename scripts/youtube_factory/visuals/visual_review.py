"""Human visual review gate (Phase 10.1/10.3). Metadata cannot prove what an image or clip shows (a live run selected a photo titled
"White gloves rest on the steering wheel" that shows a deployed airbag in a wrecked car, and windmill "rotor blades" for brake
rotors). Every web or AI asset is selected as 'pending' and is attached to a render only after a human approved that exact file
(sha256). Local-library assets need no review. Rejected assets are never selected again.

Review material (all local, $0): visuals/review_sheet.png (one tile per scene, 3-frame strips for videos) and
visuals/review/asset_report.html (static page; local muted <video> players, no scripts, no remote content)."""

from __future__ import annotations

import html
import os
import subprocess
import textwrap
from pathlib import Path
from typing import Any

from .models import now, read_json, visuals_dir, write_json

WARN_FLAGS = ("PROMINENT_LOGO", "PROMINENT_BRAND", "ENDORSEMENT_RISK", "PRODUCT_SHOWCAR", "ERA_MISMATCH", "MODIFIED_RACING_PART", "VISIBLE_RUST",
              "VISIBLE_CORROSION", "VISIBLE_DAMAGE", "VISIBLE_EXTREME_WEAR", "POSSIBLE_RUST_COLOR", "REPEATED_COMPOSITION", "SAME_PHOTO_FAMILY",
              "SAME_CREATOR_AS_PREVIOUS", "PHOTO_FAMILY_OVERUSED")


def review_required(asset: dict[str, Any], policy: dict[str, Any]) -> bool:
    return bool(policy.get("review", {}).get("require_human_visual_review", True)) and asset.get("origin") != "local"


def load(project: Any) -> dict[str, Any]:
    return read_json(visuals_dir(project) / "visual_review.json", {"decisions": {}}) or {"decisions": {}}


def asset_key(a: dict[str, Any]) -> str:
    return f"{a.get('provider')}:{a.get('provider_asset_id')}"


def status_for(asset: dict[str, Any], review: dict[str, Any], policy: dict[str, Any]) -> str:
    if not review_required(asset, policy):
        return "not_required"
    if asset.get("sha256") and asset["sha256"] in review_rejected_hashes(review):
        return "rejected"  # the exact file was rejected (under any provider key): rejected forever
    d = review["decisions"].get(asset_key(asset))
    if not d or d.get("sha256") != asset.get("sha256"):
        return "pending"  # never reviewed, or a different file than the one reviewed
    return d["decision"]


def review_rejected_hashes(review: dict[str, Any]) -> set[str]:
    return {d["sha256"] for d in review.get("decisions", {}).values() if d.get("decision") == "rejected" and d.get("sha256")}


def rejected_keys(project: Any) -> set[str]:
    return {k for k, d in load(project)["decisions"].items() if d.get("decision") == "rejected"}


def rejected_hashes(project: Any) -> set[str]:
    return review_rejected_hashes(load(project))


NEEDS_REPLACEMENT = "NEEDS_REPLACEMENT"


def vacate(scene: dict[str, Any], decision: dict[str, Any] | None = None) -> bool:
    """Phase 10.4.1: a human-rejected asset leaves the active selection (kept in rejected_history for audit) and the scene becomes
    NEEDS_REPLACEMENT. It never counts toward coverage and never blocks an alternate."""
    a = scene.get("selected")
    if not a:
        return False
    scene.setdefault("rejected_history", []).append({**a, "rejected": {k: (decision or {}).get(k) for k in ("reviewer", "at", "note", "sha256")},
                                                     "vacated_at": now()})
    scene["selected"] = None
    scene["state"] = NEEDS_REPLACEMENT
    scene["fallback"] = "needs replacement (selected asset rejected by human review)"
    return True


def vacate_rejected(project: Any, selection: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    """Vacate every scene whose selected asset a human rejected (also repairs selections made before rejections vacated)."""
    review = load(project)
    out = []
    for s in selection["scenes"]:
        a = s.get("selected")
        if a and status_for(a, review, policy) == "rejected":
            d = review["decisions"].get(asset_key(a)) or next((x for x in review["decisions"].values() if x.get("sha256") == a.get("sha256")), None)
            vacate(s, d)
            out.append(s["scene_id"])
    return out


def decide(project: Any, selection: dict[str, Any], *, approve: list[str], reject: list[str], reviewer: str, note: str = "") -> dict[str, Any]:
    if not reviewer.strip():
        raise ValueError("--reviewer is required")
    review = load(project)
    by_scene = {s["scene_id"]: s for s in selection["scenes"]}
    for decision, scenes in (("approved", approve), ("rejected", reject)):
        for sid in scenes:
            a = (by_scene.get(sid) or {}).get("selected")
            if not a:
                raise ValueError(f"{sid} has no selected asset to review")
            review["decisions"][asset_key(a)] = {"decision": decision, "scene_id": sid, "sha256": a["sha256"], "title": a.get("title"),
                                                 "reviewer": reviewer.strip(), "at": now(), "note": note}
    write_json(visuals_dir(project) / "visual_review.json", review)
    vacated = [sid for sid in reject if vacate(by_scene[sid], review["decisions"][asset_key(by_scene[sid]["selected"])])]
    if vacated:  # the rejected file leaves the active selection immediately (audit copy in rejected_history)
        write_json(visuals_dir(project) / "selection_report.json", selection)
    return review


# ---------------------------------------------------------------- review material

def segment(a: dict[str, Any], scene_duration: float) -> tuple[float, float, float]:
    """(start, end, clip duration) of the part of a clip a scene would use (real speed, from the start)."""
    clip = float(a.get("original_duration") or a.get("duration") or 0.0)
    end = min(clip, scene_duration) if clip and scene_duration else (clip or scene_duration)
    return 0.0, round(end, 2), round(clip, 2)


def video_frames(a: dict[str, Any], scene_duration: float, out_dir: Path, width: int = 320) -> list[Path]:
    """3 frames at ~20/50/80% of the selected segment (cached by asset hash). Local FFmpeg only."""
    src = Path(a.get("selected_path", ""))
    if not src.exists():
        return []
    start, end, _clip = segment(a, scene_duration)
    span = max(0.1, end - start)
    out = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, frac in enumerate((0.2, 0.5, 0.8), start=1):
        f = out_dir / f"{a.get('sha256', 'x')[:12]}_{i}.jpg"
        if not f.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start + span * frac:.2f}", "-i", str(src), "-frames:v", "1", "-an", "-vf",
                            f"scale={width}:-2", "-q:v", "4", str(f)], capture_output=True)
        if f.exists():
            out.append(f)
    return out


def rows_for(project: Any, selection: dict[str, Any], policy: dict[str, Any], plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    review = load(project)
    pscenes = {s["scene_id"]: s for s in (plan or {}).get("scenes", [])}
    rows = []
    for s in selection["scenes"]:
        ps = pscenes.get(s["scene_id"], {})
        a = s.get("selected")
        row = {"scene_id": s["scene_id"], "purpose": s.get("purpose"), "narration": ps.get("narration", ""), "visual_goal": s.get("visual_goal") or ps.get("visual_goal", ""),
               "duration": float(ps.get("duration") or 0.0), "fallback": s.get("fallback"), "ai_candidate": bool(s.get("ai_fallback_candidate"))}
        if a:
            flags = [f for f in a.get("flags", []) if f in WARN_FLAGS]
            if a.get("origin") == "ai_generated":
                flags = ["AI_TECHNICAL_REVIEW_REQUIRED"] + flags
            elif (a.get("score_parts") or {}).get("action_match") == 0.0:
                flags.append("WEAK_NARRATION_MATCH")
            st = status_for(a, review, policy)
            row.update(kind=("REAL VIDEO" if a["media_type"] == "video" else ("AI IMAGE" if a.get("origin") == "ai_generated" else "REAL IMAGE")) + f" — {st.upper()}",
                       checklist=a.get("review_checklist") or [], status=st, title=a.get("title", ""), provider=a.get("provider", ""), creator=a.get("creator", ""),
                       source=a.get("source_page_url", ""), license=a.get("license_name", ""), rights=a["rights"]["status"], path=a.get("selected_path"),
                       media_type=a["media_type"], flags=flags, score=a.get("score"), asset=a, high_quality=a.get("high_quality"))
        else:
            row.update(kind="TEXT / MOTION FALLBACK", status="-", flags=[], media_type=None, checklist=[])
        rows.append(row)
    return rows


def contact_sheet(project: Any, selection: dict[str, Any], policy: dict[str, Any], plan: dict[str, Any] | None = None) -> tuple[Path | None, list[dict[str, Any]]]:
    """visuals/review_sheet.png: one tile per scene; videos show a 3-frame strip of the segment they would use."""
    from PIL import Image, ImageDraw

    plan = plan or read_json(visuals_dir(project) / "visual_plan.json")
    rows = rows_for(project, selection, policy, plan)
    if not rows:
        return None, rows
    vdir = visuals_dir(project)
    tw, mh, th, cols = 600, 300, 132, 3
    sheet = Image.new("RGB", (cols * tw, ((len(rows) + cols - 1) // cols) * (mh + th)), (18, 22, 30))
    d = ImageDraw.Draw(sheet)
    for i, r in enumerate(rows):
        x, y = (i % cols) * tw, (i // cols) * (mh + th)
        d.rectangle((x + 2, y + 2, x + tw - 3, y + mh + th - 3), outline=(48, 56, 70))
        try:
            if r["media_type"] == "image":
                im = Image.open(r["path"]).convert("RGB")
                im.thumbnail((tw - 12, mh - 12))
                sheet.paste(im, (x + (tw - im.width) // 2, y + (mh - im.height) // 2))
            elif r["media_type"] == "video":
                frames = video_frames(r["asset"], r["duration"], vdir / "review" / "frames")
                fw = (tw - 16) // 3
                for k, fpath in enumerate(frames):
                    fi = Image.open(fpath).convert("RGB")
                    fi.thumbnail((fw, mh - 40))
                    sheet.paste(fi, (x + 6 + k * (fw + 2), y + (mh - fi.height) // 2))
                s0, s1, clip = segment(r["asset"], r["duration"])
                d.text((x + 8, y + mh - 22), f"frames at 20/50/80% of {s0:.0f}-{s1:.0f}s (clip {clip:.0f}s)", fill=(200, 200, 200))
                if not frames:
                    d.text((x + 12, y + mh // 2), "video frames could not be extracted", fill=(255, 120, 120))
            else:
                d.text((x + 12, y + mh // 2 - 10), r.get("fallback") or "text card", fill=(170, 170, 170))
                if r["ai_candidate"]:
                    d.text((x + 12, y + mh // 2 + 12), "AI_FALLBACK_CANDIDATE", fill=(240, 170, 80))
        except Exception:  # noqa: BLE001
            d.text((x + 12, y + mh // 2), "unreadable file", fill=(255, 120, 120))
        color = {"approved": (90, 200, 120), "rejected": (230, 90, 90), "pending": (240, 200, 80)}.get(r["status"], (170, 170, 170))
        ty = y + mh + 4
        d.text((x + 8, ty), f"{r['scene_id']}  {r['kind']}  {r['purpose']}", fill=color)
        goal = r.get("visual_goal") or ""
        d.text((x + 8, ty + 18), ("goal: " + goal)[:92], fill=(150, 200, 255))
        for k, line in enumerate(textwrap.wrap(r["narration"], 92)[:2]):
            d.text((x + 8, ty + 36 + k * 16), line, fill=(215, 215, 215))
        if r["media_type"]:
            d.text((x + 8, ty + 72), f"{r['provider']} · {r['creator'][:24]} · {r['license'][:26]} · score {r.get('score')}", fill=(160, 160, 160))
            d.text((x + 8, ty + 90), f"{r['title'][:90]}", fill=(190, 190, 190))
        if r["flags"]:
            d.text((x + 8, ty + 108), ("WARN: " + ", ".join(r["flags"]))[:96], fill=(255, 140, 90))
    out = vdir / "review_sheet.png"
    sheet.save(out)
    return out, rows


def asset_report(project: Any, selection: dict[str, Any], policy: dict[str, Any], plan: dict[str, Any] | None = None) -> Path:
    """visuals/review/asset_report.html: static, local-only page; videos use muted <video controls> without autoplay."""
    plan = plan or read_json(visuals_dir(project) / "visual_plan.json")
    rows = rows_for(project, selection, policy, plan)
    out_dir = visuals_dir(project) / "review"
    out_dir.mkdir(parents=True, exist_ok=True)
    e = html.escape
    cards = []
    for r in rows:
        media = f"<div class='none'>{e(r.get('fallback') or 'text card')}" + (" · <b>AI_FALLBACK_CANDIDATE</b>" if r["ai_candidate"] else "") + "</div>"
        meta = ""
        if r["media_type"]:
            rel = os.path.relpath(r["path"], out_dir).replace("\\", "/")
            if r["media_type"] == "video":
                s0, s1, clip = segment(r["asset"], r["duration"])
                media = f"<video src='{e(rel)}' controls muted preload='metadata' width='480'></video><div class='small'>selected range {s0:.1f}-{s1:.1f}s of a {clip:.1f}s clip (muted in production)</div>"
            else:
                media = f"<img src='{e(rel)}' width='480' alt='{e(r['title'])}'>"
            src = f"<a href='{e(r['source'])}' rel='noopener noreferrer'>{e(r['source'])}</a>" if r["source"].startswith("https://") else e(r["source"])
            meta = (f"<tr><th>Provider</th><td>{e(r['provider'])}</td></tr><tr><th>Creator</th><td>{e(r['creator'])}</td></tr>"
                    f"<tr><th>Source</th><td>{src}</td></tr><tr><th>License</th><td>{e(r['license'])} — eligibility: {e(r['rights'])}</td></tr>"
                    f"<tr><th>Title/tags</th><td>{e(r['title'])}</td></tr><tr><th>Score</th><td>{e(str(r.get('score')))}"
                    f"{' (high quality)' if r.get('high_quality') else ''}</td></tr>"
                    f"<tr><th>Warnings</th><td class='warn'>{e(', '.join(r['flags']) or '-')}</td></tr>")
        cards.append(f"<section class='{e(str(r['status']))}'><h2>{e(r['scene_id'])} · {e(r['kind'])} · <span>{e(str(r['status']).upper())}</span></h2>"
                     f"<p class='small'>{e(str(r['purpose']))} · goal: {e(r.get('visual_goal') or '-')}</p><p>{e(r['narration'])}</p>{media}<table>{meta}</table></section>")
    doc = ("<!doctype html><html><head><meta charset='utf-8'><title>Visual review</title><style>"
           "body{font-family:system-ui,sans-serif;background:#12161e;color:#ddd;margin:24px}section{border:1px solid #333c4a;padding:12px;margin:12px 0}"
           "section.approved{border-color:#5ac878}section.rejected{border-color:#e65a5a}section.pending{border-color:#f0c850}h2{font-size:16px}"
           ".small{color:#9aa;font-size:12px}.warn{color:#ff8c5a}th{text-align:left;padding-right:12px;color:#9aa;font-weight:normal}a{color:#8cf}.none{color:#aaa}"
           "</style></head><body>"
           f"<h1>Visual review: {e(project.slug)}</h1><p class='small'>Generated {e(now())}. Local files only; videos are muted and only play when you press play. "
           "Approve with: factory.py visual-review &lt;slug&gt; --approve scene_00X ... --reject scene_00Y --reviewer &quot;&lt;name&gt;&quot;</p>"
           + "".join(cards) + "</body></html>")
    path = out_dir / "asset_report.html"
    path.write_text(doc, encoding="utf-8")
    return path
