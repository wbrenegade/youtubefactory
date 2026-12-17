"""The customer's own clips in a normal video (2026-12-17), e.g. one clip per entry of a "Top 5" countdown.

Commentary videos (footage.py) narrate over the customer's recording from start to end. Here the video is researched and written as
usual, and the customer's clips are placed into it:

  prepare_clips(project, clips, mode)   project/footage/clips.json: each clip's file, label, length, sound and per-second activity
  attach_user_clips(project, content)   render time: each clip goes to the section (chapter) it matches, and that section's scenes
                                        play it full screen with the clip's own sound under the narration (footage.GAME_VOLUME)

Matching, per clip: a label (or, without one, the file name) that names a list entry ("#3", "3", or words from the entry's title or
narration) picks that section. Clips that match nothing fill the remaining entries (or sections) in the order they were added.

mode "both": FaceFree's own picks (stock, AI) stay on every section without a customer clip.
mode "mine": only the customer's clips; sections without one are shown as text cards (FaceFree's visual search is skipped).

Only files the customer uploaded are used; nothing is fetched from other sites.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from . import footage as FG

CLIPS_FILE = "footage/clips.json"
MODES = ("both", "mine")
MIN_ANALYSE_SECONDS = 40.0   # shorter clips play from the start: the customer already trimmed them
_STOP = {"the", "and", "for", "with", "from", "that", "this", "his", "her", "their", "was", "are", "clip", "video", "mp4", "mov", "final",
         "top", "best", "funniest", "part", "on", "of", "in", "at", "to", "a", "an"}
_ENTRY_NO = re.compile(r"^\s*#?\s*(\d{1,2})\b")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower().replace("’", "'")) if len(w) >= 3 and w not in _STOP and not w.isdigit()}


def clip_label(label: str | None, name: str) -> str:
    """The customer's label, or the file name without extension and separators ("fallon_freeman.mp4" -> "fallon freeman")."""
    if label and label.strip():
        return " ".join(label.split())[:120]
    return re.sub(r"[_\-.]+", " ", Path(str(name or "")).stem).strip()[:120]


def prepare_clips(project: Any, clips: list[dict[str, Any]], mode: str, *, progress: Callable[[str], None] = print) -> dict[str, Any] | None:
    """clips: [{"file", "label", "name"}] in upload order. Writes (or, with no clips, removes) footage/clips.json."""
    path = project.path(CLIPS_FILE)
    if not clips:
        if path.exists():
            path.unlink()
        return None
    mode = mode if mode in MODES else "both"
    old = project.read(CLIPS_FILE, None) or {}
    cached = {c["file"]: c for c in old.get("clips", []) if Path(c.get("file", "")).is_file()}
    out = []
    for c in clips:
        f = Path(c["file"])
        label = clip_label(c.get("label"), c.get("name") or f.name)
        prev = cached.get(str(f))
        if prev and prev.get("size") == f.stat().st_size:
            out.append({**prev, "label": label})
            continue
        try:
            info = FG.probe(f)
        except ValueError as exc:
            progress(f"  your clip {c.get('name') or f.name} can't be used ({exc})")
            continue
        scores = None
        if info["seconds"] >= MIN_ANALYSE_SECONDS:
            try:
                scores = [round(x, 3) for x in FG.activity(f, info["seconds"], info["has_audio"], project.dir / "footage" / "analysis")]
            except Exception as exc:  # noqa: BLE001 - without scores the clip plays from its start
                progress(f"  your clip {c.get('name') or f.name}: could not find its busiest part ({type(exc).__name__})")
        out.append({"file": str(f), "label": label, "seconds": info["seconds"], "has_audio": info["has_audio"], "size": f.stat().st_size,
                    "scores": scores})
    if not out:
        if path.exists():
            path.unlink()
        return None
    data = {"mode": mode, "clips": out}
    project.write(CLIPS_FILE, data)
    progress(f"Your clips: {len(out)} ready to place ({'with FaceFree picks for the rest' if mode == 'both' else 'only your clips'})")
    return data


# ---------------------------------------------------------------- render

def _sections(content: dict[str, Any]) -> list[dict[str, Any]]:
    """[{"index", "kind", "title", "scenes": [scene, ...], "text"}] in order; a video without chapters makes one section per scene."""
    out: dict[Any, dict[str, Any]] = {}
    for n, sc in enumerate(content.get("scenes", [])):
        ch = sc.get("chapter") or {}
        key = ch.get("index") if ch.get("index") is not None else f"scene{n}"
        sec = out.setdefault(key, {"index": key, "kind": ch.get("kind") or "", "title": ch.get("title") or sc.get("headline") or "",
                                   "scenes": [], "text": ""})
        sec["scenes"].append(sc)
        sec["text"] += " " + str(sc.get("narration") or "")
    return list(out.values())


def _entry_number(title: str) -> int | None:
    m = _ENTRY_NO.match(str(title or ""))
    return int(m.group(1)) if m and str(title).lstrip().startswith("#") else None


def match_clips(clips: list[dict[str, Any]], sections: list[dict[str, Any]]) -> dict[int, int]:
    """clip index -> section position. Labels first (entry number, then title/narration words), then upload order."""
    entries = [i for i, s in enumerate(sections) if s["kind"] == "entry"]
    fill = entries or [i for i, s in enumerate(sections) if s["kind"] not in ("hook", "ending")] or list(range(len(sections)))
    taken: dict[int, int] = {}
    pairs = []
    for ci, c in enumerate(clips):
        label = str(c.get("label") or "")
        m = _ENTRY_NO.match(label)
        if m and (label.strip().startswith("#") or label.strip().isdigit()):
            for si, s in enumerate(sections):
                if _entry_number(s["title"]) == int(m.group(1)):
                    pairs.append((100.0, ci, si))
        lw = _words(label)
        if not lw:
            continue
        for si, s in enumerate(sections):
            score = 2.0 * len(lw & _words(s["title"])) + 1.0 * len(lw & _words(s["text"]))
            if score >= 2.0:
                pairs.append((score + (0.5 if si in entries else 0.0), ci, si))
    for _, ci, si in sorted(pairs, key=lambda p: (-p[0], p[1], p[2])):
        if ci not in taken and si not in taken.values():
            taken[ci] = si
    free = [si for si in fill if si not in taken.values()]
    for ci in range(len(clips)):
        if ci not in taken and free:
            taken[ci] = free.pop(0)
    return taken


def _need(scene: dict[str, Any]) -> float:
    return max(2.0, len(str(scene.get("narration") or "").split()) / 2.5)   # ~150 wpm with pauses (as footage.attach_footage)


def _start(clip: dict[str, Any], need: float) -> float:
    seconds = float(clip.get("seconds") or 0.0)
    scores = clip.get("scores")
    if not scores or seconds <= need + 3.0:
        return 0.0
    picked = FG.pick_segments(scores, 1, length=max(3.0, min(need, seconds - 3.0)))
    return float(picked[0][0]) if picked else 0.0


def attach_user_clips(project: Any, content: dict[str, Any]) -> dict[str, Any]:
    """Places the customer's clips; returns {"mode", "attached": [scene ids], "sections": {clip label: section title}, "unused": [...]}."""
    data = project.read(CLIPS_FILE, None) or {}
    clips = [c for c in data.get("clips", []) if Path(c.get("file", "")).is_file()]
    mode = data.get("mode") if data.get("mode") in MODES else "both"
    report: dict[str, Any] = {"mode": mode, "attached": [], "sections": {}, "unused": []}
    if not clips:
        return report
    sections = _sections(content)
    placed = match_clips(clips, sections)
    covered: set[int] = set()
    for ci, si in sorted(placed.items(), key=lambda kv: kv[1]):   # in video order
        clip, sec = clips[ci], sections[si]
        start0 = _start(clip, sum(_need(sc) for sc in sec["scenes"]))
        offset = 0.0
        for sc in sec["scenes"]:
            start = start0 + offset
            room = float(clip["seconds"]) - start - 0.2
            if room < 2.0 and mode == "both" and offset > 0:
                break        # the clip has played through: the rest of the section keeps FaceFree's own picks
            if room < 2.0:   # only the customer's clips: play it again from the chosen start
                start, offset = start0, 0.0
                room = float(clip["seconds"]) - start - 0.2
            offset += _need(sc)
            sc["media"] = {"kind": "video", "path": clip["file"], "start": round(start, 2), "clip_duration": round(max(2.0, room), 2),
                           "loop": False, "hold": "push_in", "sha256": f"userclip{ci}_{int(start * 10)}", "provider": "customer_upload",
                           "origin": "upload", "rights": "approved", "fullscreen": True, "game_audio": bool(clip.get("has_audio")),
                           "frames_root": str(project.dir / "footage" / "frames")}
            sc.pop("shots", None)
            covered.add(id(sc))
            report["attached"].append(str(sc.get("id")))
        report["sections"][clip["label"] or Path(clip["file"]).name] = sec["title"]
    report["unused"] = [clips[ci]["label"] or Path(clips[ci]["file"]).name for ci in range(len(clips)) if ci not in placed]
    if mode == "mine":   # only the customer's clips: any other media (e.g. picks left from an earlier run) is taken off
        for sc in content.get("scenes", []):
            if id(sc) not in covered:
                sc.pop("media", None)
                sc.pop("shots", None)
    return report
