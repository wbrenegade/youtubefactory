"""Edit Scene (2026-12-19): the customer changes scenes of a finished video, and it is rendered again.

The approved script, storyboard and the visual picks are never written. The customer's changes live in
project/scene_edits.json and are applied to the render content only (like visuals/attach.py), so the approval hashes and the
visual selection stay valid and every scene the customer did not touch renders exactly as before.

Per scene the customer can change:
  narration   what the narrator says (only the changed scenes are voiced again; the rest reuse their audio)
  headline    the title line shown on the scene
  card        the main text of a text card (visuals with a "statement": callouts, safety warnings)
  picture     "auto" FaceFree's pick | "none" text card only | "mine" the customer's own image (edits/<scene id>.<ext>)
  removed     the scene is left out (at least MIN_SCENES stay)

  scene_list(project, root)           what the editor shows: every scene with its current text, picture and timing
  merge_edits(project, changes)       validates changes and saves them; returns the full edit set
  apply_scene_edits(project, content) render time: applies the edit set to the render content
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .phase3.schemas import LIMITS

EDITS_FILE = "scene_edits.json"
EDITS_DIR = "edits"
PICTURES = ("auto", "none", "mine")
MIN_SCENES = 3
MAX_NARRATION_WORDS = 90
MAX_NARRATION_CHARS = 700
HEADLINE_MAX = LIMITS["headline"]
CARD_MAX = LIMITS["statement"]
IMAGE_EXTS = (".jpg", ".png", ".webp")


class EditError(ValueError):
    """A change the editor can't accept; the message is shown to the customer."""


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def load_edits(project: Any) -> dict[str, Any]:
    data = project.read(EDITS_FILE, None) or {}
    scenes = data.get("scenes") if isinstance(data.get("scenes"), dict) else {}
    return {"version": 1, "scenes": scenes}


def card_field(visual: dict[str, Any] | None) -> str | None:
    """The one text a card shows that the customer may rewrite, or None (diagrams, lists, charts keep their structure)."""
    return "statement" if isinstance(visual, dict) and isinstance(visual.get("statement"), str) else None


def _manifest(project: Any, root: Path) -> dict[str, Any]:
    p = Path(root) / "logs" / f"{project.video_id}_manifest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scene_list(project: Any, root: Path) -> list[dict[str, Any]]:
    """Every storyboard scene as the editor shows it, with the saved edits applied and the times from the last render."""
    board = project.read("storyboard.json") or {}
    edits = load_edits(project)["scenes"]
    timing = {s.get("id"): s for s in _manifest(project, root).get("scenes", [])}
    media = project.read("visuals/render_media.json", None) or {}
    pictured = set(media.get("attached") or []) | set((media.get("user_clips") or {}).get("attached") or [])
    out = []
    for n, sc in enumerate(board.get("scenes", []), start=1):
        sid = str(sc.get("id"))
        e = edits.get(sid) or {}
        field = card_field(sc.get("visual"))
        t = timing.get(sid) or {}
        start = t.get("start_seconds")
        out.append({
            "id": sid, "n": n, "chapter": str((sc.get("chapter") or {}).get("title") or ""),
            "headline": e.get("headline", str(sc.get("headline") or "")),
            "narration": e.get("narration", str(sc.get("narration") or "")),
            "card": e.get("card", str((sc.get("visual") or {}).get(field) or "")) if field else None,
            "cardEditable": field is not None, "visualType": str(sc.get("visual_type") or (sc.get("visual") or {}).get("type") or ""),
            "picture": e.get("picture", "auto"), "hasPicture": sid in pictured, "removed": bool(e.get("removed")),
            "edited": bool(e), "start": round(float(start), 2) if start is not None else None,
            "seconds": round(float(t["duration_seconds"]), 2) if t.get("duration_seconds") is not None else None,
        })
    return out


def _check_narration(text: str, sid: str) -> str:
    text = _clean(text)
    if not text:
        raise EditError(f"Scene {sid}: the narration can't be empty. Remove the scene instead.")
    if len(text) > MAX_NARRATION_CHARS or len(text.split()) > MAX_NARRATION_WORDS:
        raise EditError(f"Scene {sid}: the narration is too long (at most {MAX_NARRATION_WORDS} words). Split it or shorten it.")
    if not re.search(r"[A-Za-z0-9]", text):
        raise EditError(f"Scene {sid}: the narration needs words the narrator can read.")
    if text[-1] not in ".!?…\"'”’)":
        text += "."   # a sentence end, so the narrator pauses and the subtitles split correctly
    return text


def merge_edits(project: Any, changes: list[dict[str, Any]], *, images: dict[str, Path] | None = None) -> dict[str, Any]:
    """Applies the customer's changes on top of the saved ones and writes scene_edits.json.

    A change is {"id", and any of "narration", "headline", "card", "picture", "removed", "reset"}. A value equal to the original
    drops that edit, so a scene put back the way it was renders as before. `images` maps scene id -> an image file already copied
    into project/edits/ for picture "mine"."""
    board = project.read("storyboard.json") or {}
    by_id = {str(s.get("id")): s for s in board.get("scenes", [])}
    if not by_id:
        raise EditError("This video's scenes can't be found, so it can't be edited.")
    saved = load_edits(project)["scenes"]
    images = images or {}
    for ch in changes:
        sid = str(ch.get("id") or "")
        sc = by_id.get(sid)
        if sc is None:
            raise EditError(f"There is no scene {sid or '(blank)'} in this video.")
        if ch.get("reset"):
            saved.pop(sid, None)
            continue
        e = dict(saved.get(sid) or {})
        if "narration" in ch and ch["narration"] is not None:
            text = _check_narration(ch["narration"], sid)
            if text == _clean(sc.get("narration")) or text.rstrip(".") == _clean(sc.get("narration")).rstrip("."):
                e.pop("narration", None)
            else:
                e["narration"] = text
        if "headline" in ch and ch["headline"] is not None:
            text = _clean(ch["headline"])
            if len(text) > HEADLINE_MAX:
                raise EditError(f"Scene {sid}: the headline is too long (at most {HEADLINE_MAX} characters).")
            if text == _clean(sc.get("headline")):
                e.pop("headline", None)
            else:
                e["headline"] = text
        if "card" in ch and ch["card"] is not None:
            field = card_field(sc.get("visual"))
            if field is None:
                raise EditError(f"Scene {sid} shows a diagram, not a text card, so its text can't be changed. You can use your own picture instead.")
            text = _clean(ch["card"])
            if not text:
                raise EditError(f"Scene {sid}: the card text can't be empty.")
            if len(text) > CARD_MAX:
                raise EditError(f"Scene {sid}: the card text is too long (at most {CARD_MAX} characters).")
            if text == _clean((sc.get("visual") or {}).get(field)):
                e.pop("card", None)
            else:
                e["card"] = text
        if "picture" in ch and ch["picture"] is not None:
            pic = str(ch["picture"])
            if pic not in PICTURES:
                raise EditError(f"Scene {sid}: unknown picture choice {pic!r}.")
            if pic == "auto":
                e.pop("picture", None)
                e.pop("image", None)
            elif pic == "none":
                e["picture"] = "none"
                e.pop("image", None)
            else:
                img = images.get(sid)
                if img is not None:
                    e["image"] = Path(img).relative_to(project.dir).as_posix()
                if not e.get("image") or not project.path(e["image"]).is_file():
                    raise EditError(f"Scene {sid}: upload the picture you want to use.")
                e["picture"] = "mine"
        if "removed" in ch and ch["removed"] is not None:
            if ch["removed"]:
                e["removed"] = True
            else:
                e.pop("removed", None)
        if e:
            saved[sid] = e
        else:
            saved.pop(sid, None)
    kept = [sid for sid in by_id if not (saved.get(sid) or {}).get("removed")]
    if len(kept) < MIN_SCENES:
        raise EditError(f"A video needs at least {MIN_SCENES} scenes. Keep more scenes.")
    data = {"version": 1, "scenes": {sid: saved[sid] for sid in by_id if sid in saved}}
    project.write(EDITS_FILE, data)
    return data


def narration_captions(text: str, limit: int = LIMITS["caption"]) -> list[str]:
    """On-screen caption lines for an edited narration: its sentences, long ones cut at word boundaries (at most `limit` chars)."""
    out: list[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", _clean(text)):
        line = ""
        for word in sent.split():
            if line and len(line) + 1 + len(word) > limit:
                out.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        if line:
            out.append(line[:limit])
    return out or [_clean(text)[:limit]]


def apply_scene_edits(project: Any, content: dict[str, Any]) -> list[str]:
    """Render time: the saved edits go onto the render content (after the media is attached, so a picture choice wins).
    Returns the ids of the scenes changed."""
    edits = load_edits(project)["scenes"]
    if not edits:
        return []
    changed, kept = [], []
    for sc in content.get("scenes", []):
        e = edits.get(str(sc.get("id"))) or {}
        if e.get("removed"):
            changed.append(str(sc.get("id")))
            continue
        kept.append(sc)
        if not e:
            continue
        changed.append(str(sc.get("id")))
        if e.get("narration"):
            sc["narration"] = e["narration"]
            sc["captions"] = narration_captions(e["narration"])   # the old caption lines described the old words
        if e.get("headline") is not None:
            sc["headline"] = e["headline"]
        field = card_field(sc.get("visual"))
        if e.get("card") and field:
            sc["visual"] = {**sc["visual"], field: e["card"]}
        if e.get("picture") == "none":
            sc.pop("media", None)
        elif e.get("picture") == "mine" and e.get("image") and project.path(e["image"]).is_file():
            path = project.path(e["image"])
            sc["media"] = {"kind": "image", "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "motion": "push_in",
                           "provider": "customer_upload", "origin": "upload", "rights": "approved"}
    if len(kept) >= MIN_SCENES:
        content["scenes"] = kept
        for i, sc in enumerate(kept):   # as to_render_content: a removed first scene of a section moves the section start along
            title = (sc.get("chapter") or {}).get("title")
            if i and title != (kept[i - 1].get("chapter") or {}).get("title"):
                sc["section_start"] = True
            else:
                sc.pop("section_start", None)
    return changed
