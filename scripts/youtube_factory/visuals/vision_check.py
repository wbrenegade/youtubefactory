"""Look at a stock picture before it is used (2026-11-17).

Stock search and the selector only read an asset's title and tags, so a red classic sports car tagged "sports car" could stand in for an
S550 Mustang. Before a downloaded stock image or clip becomes a scene's visual, one small vision call (the research model, low detail)
looks at the picture itself and answers: does it plainly show what the scene needs, and, for a video about a named model, is it THAT
model? A "no" moves the scene to its next candidate (then to AI/text). The check only ever REJECTS: it never adds a fact, never
approves rights, and when it cannot run (no key, budget spent, error) the tag-based choice stands exactly as before.

Verdicts are cached per scene and asset in visuals/vision_checks.json, so re-runs and offline re-selection never pay twice.
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

MAX_CHECKS_PER_VIDEO = 150    # ~25 scenes: up to 3 looks for the pick, then the extra shots (visuals/shots.py) need a positive look each
MAX_COST_USD = 0.60           # per video, on top of everything else (a low-detail check costs well under a cent; owner OK 2026-11-27)
THUMB_PX = 512
MAX_ERRORS = 3                # consecutive failed calls before the check switches itself off for the rest of the video
CACHE_NAME = "vision_checks.json"

SYSTEM = """You check stock pictures for a narrated explainer video before they are shown. You see ONE picture (a still, or a frame of a
clip). Judge only what is visible. Be strict: a picture that merely shares a category (any sports car, any building, any person) is NOT
the subject when the scene needs a specific thing. Return JSON only."""

PROMPT = """Video topic: {topic}
{named_line}Scene narration: {narration}
The picture should show: {subject}{broad_line}

Answer:
- "shows_subject": true if the picture plainly shows what the scene needs (or the acceptable wider subject), false if it shows something else
- "named_model_ok": {named_rule}
- "problems": short list of visible problems from: "watermark", "large text", "collage", "logo-dominated", "unrelated", "low quality" (empty if none)
- "reason": one short sentence

Return {{"shows_subject": true|false, "named_model_ok": true|false|null, "problems": [], "reason": "..."}}"""

BLOCKING_PROBLEMS = {"watermark", "collage", "unrelated"}


def _thumb_uri(img: Any) -> str:
    img = img.convert("RGB")
    img.thumbnail((THUMB_PX, THUMB_PX))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def picture_uri(path: Path, media_type: str) -> str | None:
    """A small JPEG data URI of the image, or of a frame one second into the clip; None when it cannot be read."""
    from PIL import Image

    try:
        if media_type != "video":
            with Image.open(path) as im:
                return _thumb_uri(im)
        with tempfile.TemporaryDirectory() as tmp:
            frame = Path(tmp) / "frame.jpg"
            for at in ("1.0", "0"):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", at, "-i", str(path), "-frames:v", "1", "-an", str(frame)],
                               check=False, capture_output=True, timeout=60)
                if frame.is_file() and frame.stat().st_size:
                    with Image.open(frame) as im:
                        return _thumb_uri(im)
    except Exception:  # noqa: BLE001 - an unreadable file is "cannot check", never a crash
        return None
    return None


def validate(d: Any) -> list[str]:
    if not isinstance(d, dict) or not isinstance(d.get("shows_subject"), bool):
        return ['return {"shows_subject": true|false, "named_model_ok": true|false|null, "problems": [], "reason": "..."}']
    if d.get("named_model_ok") not in (True, False, None):
        return ["named_model_ok must be true, false or null"]
    return []


class VisionChecker:
    """verify(scene, candidate, info) -> {"ok": True|False|None, ...}. None means the check did not run (the tag choice stands)."""

    def __init__(self, settings: Any, project: Any, *, client: Any = None, offline: bool = False, topic: str = "",
                 max_checks: int = MAX_CHECKS_PER_VIDEO, max_cost: float = MAX_COST_USD) -> None:
        from .models import visuals_dir

        self.project, self.offline, self.topic = project, offline, topic
        self.cache_path = visuals_dir(project) / CACHE_NAME
        try:
            self.cache: dict[str, Any] = json.loads(self.cache_path.read_text(encoding="utf-8")) if self.cache_path.is_file() else {}
        except ValueError:
            self.cache = {}
        self.max_checks, self.checks, self.disabled, self.errors = max_checks, 0, "", 0
        self.budget = None
        self.llm = client
        if self.llm is None and not offline:
            from ..phase3.llm import LLMClient, RunBudget

            if settings.llm_provider in ("", "none") and settings.script_provider == "openai_compatible":   # SaaS: only the script model is set
                settings = replace(settings, llm_provider="openai_compatible", llm_model=settings.research_model)
            if settings.llm_provider != "openai_compatible":
                self.disabled = f"vision check needs an openai_compatible model (provider is {settings.llm_provider or 'none'})"
            else:
                self.budget = RunBudget(cap_usd=max_cost)
                self.llm = LLMClient(settings, audit_dir=project.dir / "logs", allow_paid=True, run_budget=self.budget)

    def _save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=2), encoding="utf-8")

    @property
    def spent_usd(self) -> float:
        return float(self.budget.spent_usd) if self.budget is not None else 0.0

    def __call__(self, scene: dict[str, Any], c: Any, info: dict[str, Any]) -> dict[str, Any]:
        key = f"{scene['scene_id']}|{c.provider}:{c.provider_asset_id}"
        if key in self.cache:
            return {**self.cache[key], "cached": True}
        if self.offline or self.llm is None or self.disabled:
            return {"ok": None, "reason": self.disabled or "not checked (offline or no vision model)"}
        if self.checks >= self.max_checks:
            return {"ok": None, "reason": f"not checked (limit of {self.max_checks} checks per video reached)"}
        uri = picture_uri(Path(info["path"]), c.media_type)
        if uri is None:
            return {"ok": None, "reason": "not checked (picture could not be read)"}
        named = str(scene.get("named_subject") or "")
        subject = ", ".join((scene.get("subjects") or [])[:2]) or str(scene.get("visual_goal") or "the scene's subject")
        broad = (scene.get("broad_subjects") or [])
        prompt = PROMPT.format(
            topic=self.topic or "(not given)", narration=str(scene.get("narration") or "")[:500], subject=subject,
            named_line=f"The whole video is about this specific model: {named}\n" if named else "",
            broad_line=f" (acceptable wider subject: {broad[0]})" if broad else "",
            named_rule=(f'true only if the vehicle/product shown is a {named} (false if it is a different make or model); null if none is visible'
                        if named else "null (the video is not about a named model)"))
        self.checks += 1
        try:
            d = self.llm.generate_json(SYSTEM, prompt, purpose="visual_vision_check", max_tokens=600, validator=validate, repairs=1, images=[uri])
        except Exception as exc:  # noqa: BLE001 - refused (budget), unavailable or invalid: the tag choice stands
            msg = str(exc)
            self.errors += 1
            if "refused" in msg.lower() or "cap" in msg.lower():
                self.disabled = "vision check budget used up"
            elif self.errors >= MAX_ERRORS:   # e.g. the model does not take images: stop instead of slowing every scene
                self.disabled = f"vision check off after {self.errors} failed calls ({msg[:100]})"
            return {"ok": None, "reason": f"not checked ({type(exc).__name__}: {msg[:120]})"}
        self.errors = 0
        problems = [str(p).lower() for p in d.get("problems") or []]
        ok = bool(d["shows_subject"]) and d.get("named_model_ok") is not False and not (set(problems) & BLOCKING_PROBLEMS)
        verdict = {"ok": ok, "shows_subject": d["shows_subject"], "named_model_ok": d.get("named_model_ok"), "problems": problems,
                   "reason": str(d.get("reason") or "")[:200]}
        self.cache[key] = verdict
        self._save()
        return verdict

    def summary(self) -> dict[str, Any]:
        verdicts = list(self.cache.values())
        return {"checked": len(verdicts), "rejected": sum(v.get("ok") is False for v in verdicts), "calls_this_run": self.checks,
                "usd_this_run": round(self.spent_usd, 6), "disabled": self.disabled}
