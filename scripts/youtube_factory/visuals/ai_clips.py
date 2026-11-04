"""AI video clips: animate approved AI stills into short clips with an image-to-video model on fal.ai (Kling or Seedance).

Clips are made only from AI stills the visual gate already approved, so the clip starts from a reviewed frame (and keeps a
customer's character). The clip is stored next to the still as `selected["animation"]`; the still's review decision is unchanged and
attach.py plays the clip, then holds its last frame for the rest of the scene. Every submitted request is recorded in
visuals/ai_clip_spend.json at its full price BEFORE polling (fail closed: a request that may have run counts as charged), and a
failed or slow clip only leaves that scene on its still.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

from .models import load_policy, now, read_json, visuals_dir, write_json

log = logging.getLogger("ytf.visuals.ai_clips")

QUEUE = "https://queue.fal.run/"
SPEND_FILE = "ai_clip_spend.json"
MAX_CLIPS_PER_VIDEO = 12
MOTION_RULES = ("Slow, smooth cinematic camera motion with gentle natural movement in the scene. Keep the subject, framing and art style of "
                "the image. No text, captions, logos or new people.")


class ClipsRefused(RuntimeError):
    pass


def clip_cfg(policy: dict[str, Any]) -> dict[str, Any]:
    return dict((policy.get("providers") or {}).get("ai_video") or {})


def model_cfg(policy: dict[str, Any], key: str) -> dict[str, Any]:
    models = clip_cfg(policy).get("models") or {}
    if key not in models:
        raise ClipsRefused(f"unknown clip model {key!r} (known: {', '.join(models) or 'none'})")
    return dict(models[key])


def clip_cost(m: dict[str, Any]) -> float:
    return round(float(m["usd_per_second"]) * float(m["duration"]), 4)


def _spread(rows: list[Any], n: int) -> list[Any]:
    """n rows spread evenly through the video, always starting with the first (the hook)."""
    if n >= len(rows):
        return list(rows)
    if n <= 0:
        return []
    if n == 1:
        return rows[:1]
    step = (len(rows) - 1) / (n - 1)
    return [rows[round(i * step)] for i in range(n)]


def interleave(rows: list[Any]) -> list[Any]:
    """rows reordered so any prefix is spread through the video: 12 rows -> 0, 8, 4, 2, 10, 6, 1, 9, 5, 3, 11, 7 (bit-reversed index)."""
    bits = max(1, (len(rows) - 1).bit_length())
    return [rows[i] for i in sorted(range(len(rows)), key=lambda i: (int(f"{i:0{bits}b}"[::-1], 2), i))]


def is_balance_lock(msg: str) -> bool:
    """fal locks an account below an unpublished balance threshold, which can happen with queued work outstanding."""
    low = msg.lower()
    return "exhausted balance" in low or "user is locked" in low


def candidates(project: Any, policy: dict[str, Any]) -> list[dict[str, Any]]:
    """Scenes whose selected asset is an approved AI still with no clip yet, in video order."""
    from .visual_review import load as load_review, status_for

    selection = read_json(visuals_dir(project) / "selection_report.json") or {"scenes": []}
    review = load_review(project)
    out = []
    for sc in selection["scenes"]:
        a = sc.get("selected")
        if not a or a.get("origin") != "ai_generated" or a.get("media_type") != "image" or a.get("animation"):
            continue
        if status_for(a, review, policy) not in ("approved", "not_required") or not Path(a.get("selected_path") or "").is_file():
            continue
        out.append(sc)
    return out


def motion_prompt(asset: dict[str, Any]) -> str:
    idea = str(asset.get("ai_prompt") or asset.get("description") or "").split("\n")[0][:400]
    return f"{idea.rstrip('.')}. {MOTION_RULES}" if idea else MOTION_RULES


def image_data_uri(path: Path) -> str:
    """The still as a JPEG data URI (a 1536x1024 PNG is ~3 MB; JPEG q90 is ~0.4 MB and looks the same as a first frame)."""
    from PIL import Image

    with Image.open(path) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class FalClient:
    """fal.ai queue API: submit, poll status_url, fetch response_url, download the file. `transport` is net.http_request's shape."""

    def __init__(self, key: str, transport: Any = None):
        if transport is None:
            from ..phase3.net import http_request

            transport = http_request
        self.key, self.http = key, transport

    def _json(self, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        import json

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        hdrs = {"Authorization": f"Key {self.key}", "Accept": "application/json", **({"Content-Type": "application/json"} if data else {})}
        status, _h, body = self.http(url, data=data, headers=hdrs, timeout=60.0, retries=0 if data else 2)  # a submit is never retried
        if int(status) >= 300:
            raise RuntimeError(f"HTTP {status}: {body[:200]!r}")
        return json.loads(body.decode("utf-8"))

    def submit(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._json(QUEUE + endpoint.strip("/"), payload)

    def status(self, req: dict[str, Any]) -> dict[str, Any]:
        return self._json(req["status_url"])

    def result(self, req: dict[str, Any]) -> dict[str, Any]:
        return self._json(req["response_url"])

    def download(self, url: str, dest: Path) -> None:
        status, _h, body = self.http(url, headers={"Accept": "video/*"}, timeout=180.0, retries=2)   # fal's CDN: no API key sent
        if int(status) >= 300 or len(body) < 1000:
            raise RuntimeError(f"clip download failed: HTTP {status}, {len(body)} bytes")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)


def animate(settings: Any, project: Any, *, model: str, max_clips: int, budget: float, client: Any = None, progress: Callable[[str], None] = print,
            sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Animate up to max_clips approved AI stills with `model` ("kling" | "seedance") within `budget` USD.
    Returns {"clips": [scene ids], "spent": usd, "units": allowance units used, "failed": [...]}. Never raises for a single clip."""
    from .downloader import sha256_file
    from .manifest import write_manifest

    def say(msg: str) -> None:   # job log lines live only in memory: the server log keeps the clip outcome for the operator
        log.info("%s: %s", project.slug, msg.strip())
        progress(msg)

    policy = load_policy(settings.root)
    cfg = clip_cfg(policy)
    if not cfg.get("enabled"):
        raise ClipsRefused("providers.ai_video is disabled")
    decl = cfg.get("license_declaration") or {}
    if not decl.get("license_name") or decl.get("commercial_use_status") != "allowed":
        raise ClipsRefused("providers.ai_video.license_declaration is not set: the owner must record the clip provider's output terms first")
    m = model_cfg(policy, model)
    key = os.environ.get(cfg.get("api_key_env", "FAL_KEY"), "").strip()
    if client is None:
        if not key or key == "FILL_IN":
            raise ClipsRefused(f"{cfg.get('api_key_env', 'FAL_KEY')} is not set")
        client = FalClient(key)
    vdir = visuals_dir(project)
    spend = read_json(vdir / SPEND_FILE, {"total_usd": 0.0, "units": 0, "clips": []}) or {"total_usd": 0.0, "units": 0, "clips": []}
    price, units_each = clip_cost(m), int(m.get("units_per_clip", 1))
    room = int((budget - float(spend["total_usd"]) + 1e-9) // price) if price > 0 else 0
    chosen = _spread(candidates(project, policy), max(0, min(max_clips, MAX_CLIPS_PER_VIDEO, room)))
    result: dict[str, Any] = {"clips": [], "spent": 0.0, "units": 0, "failed": [], "model": model}
    if not chosen:
        say(f"AI clips: nothing to animate ({len(candidates(project, policy))} approved AI still(s), room for {room} clip(s) at ${price:.2f})")
        return result

    def save() -> None:
        write_json(vdir / SPEND_FILE, spend)

    selection = read_json(vdir / "selection_report.json")
    by_id = {s["scene_id"]: s for s in selection["scenes"]}
    todo = interleave(chosen)   # submission order: a batch cut short still has clips spread through the video
    pending: dict[str, dict[str, Any]] = {}
    in_flight = max(1, int(cfg.get("max_in_flight", 2)))   # fal runs one clip at a time per account; a long queue can lock the account
    refusals = 0
    deadline = clock() + float(cfg.get("wait_seconds", 2400))
    while (todo or pending) and clock() < deadline:
        while todo and len(pending) < in_flight:
            sc = todo[0]
            sid, a = sc["scene_id"], sc["selected"]
            payload = {**(m.get("params") or {}), "prompt": motion_prompt(a), m.get("image_field", "image_url"): image_data_uri(Path(a["selected_path"]))}
            try:
                req = client.submit(m["endpoint"], payload)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)[:200]
                if msg.startswith("HTTP 4"):    # refused (balance, auth, content policy): not billed
                    spend["refused"] = {"scene_id": sid, "at": now(), "model": model, "reason": msg}   # e.g. fal's "Exhausted balance": kept for the operator
                    if is_balance_lock(msg) and pending:
                        say(f"  {sid}: fal refused for balance while {len(pending)} clip(s) run; trying again after they finish")
                        break
                    todo.pop(0)
                    result["failed"].append(f"{sid}: refused ({msg})")
                    refusals += 1
                    if is_balance_lock(msg) or refusals >= 2:
                        say(f"  {sid}: clip request refused ({msg}); stopping the batch")
                        todo.clear()
                    else:
                        say(f"  {sid}: clip request refused ({msg}); the scene keeps its still")
                    continue
                todo.clear()
                charged = {"scene_id": sid, "at": now(), "status": "submit_failed_possibly_charged", "model": model, "cost_usd": price, "units": units_each}
                spend["clips"].append(charged)
                spend["total_usd"], spend["units"] = round(float(spend["total_usd"]) + price, 6), int(spend["units"]) + units_each
                result["spent"], result["units"] = round(result["spent"] + price, 6), result["units"] + units_each
                save()
                result["failed"].append(f"{sid}: submit failed ({msg})")
                say(f"  {sid}: clip submit failed ({msg}); ${price:.2f} recorded as possibly charged; stopping the batch")
                break
            todo.pop(0)
            refusals = 0
            row = {"scene_id": sid, "at": now(), "status": "submitted", "model": model, "endpoint": m["endpoint"], "request_id": req.get("request_id"),
                   "cost_usd": price, "cost_basis": "configured price per second", "units": units_each}
            spend["clips"].append(row)
            spend["total_usd"], spend["units"] = round(float(spend["total_usd"]) + price, 6), int(spend["units"]) + units_each
            save()
            pending[sid] = {"req": req, "row": row, "scene": sc}
            result["spent"] = round(result["spent"] + price, 6)
            result["units"] += units_each
            say(f"  {sid}: {model} clip submitted (${result['spent']:.2f} so far)")
        for sid in list(pending):
            p = pending[sid]
            try:
                st = client.status(p["req"])
                if st.get("error"):
                    raise RuntimeError(str(st.get("error"))[:200])
                if st.get("status") != "COMPLETED":
                    continue
                out = client.result(p["req"])
                url = ((out.get("video") or {}).get("url")) or ""
                if not url.startswith("https://"):
                    raise RuntimeError("no video url in the result")
                dest = vdir / "generated" / sid / f"{sid}_clip_{model}.mp4"
                client.download(url, dest)
            except Exception as exc:  # noqa: BLE001 - this scene keeps its still
                p["row"]["status"] = "failed"
                p["row"]["error"] = str(exc)[:200]
                result["failed"].append(f"{sid}: {exc}"[:200])
                say(f"  {sid}: clip failed ({str(exc)[:160]}); the scene keeps its still")
                del pending[sid]
                save()
                continue
            p["row"].update(status="generated", generated_at=now(), sha256=sha256_file(dest))
            by_id[sid]["selected"]["animation"] = {"path": str(dest), "sha256": p["row"]["sha256"], "duration": float(m["duration"]), "model": model,
                                                   "endpoint": m["endpoint"], "request_id": p["row"]["request_id"], "cost_usd": price,
                                                   "prompt": motion_prompt(by_id[sid]["selected"]), "generated_at": p["row"]["generated_at"],
                                                   "license": dict(decl), "source_image_sha256": by_id[sid]["selected"].get("sha256")}
            result["clips"].append(sid)
            say(f"  {sid}: AI clip ready ({model}, {m['duration']} s)")
            del pending[sid]
            save()
            write_json(vdir / "selection_report.json", selection)
        if pending or todo:
            sleep(float(cfg.get("poll_seconds", 10)))
    for sc in todo:   # never submitted before the deadline: not charged, the scene keeps its still
        result["failed"].append(f"{sc['scene_id']}: not started in time")
    for sid, p in pending.items():   # still running at the deadline: counted as charged, the scene keeps its still
        p["row"]["status"] = "timed_out"
        result["failed"].append(f"{sid}: not finished in time")
    save()
    write_json(vdir / "selection_report.json", selection)
    write_manifest(project, selection)
    say(f"AI clips: {len(result['clips'])} ready, {len(result['failed'])} failed or late (${result['spent']:.2f} recorded)")
    if spend.get("refused") and len(result["clips"]) < len(chosen):
        result["refused"] = spend["refused"]
    return result


def spent(project: Any) -> tuple[float, int]:
    """(USD, allowance units) recorded for this project's clips, wherever visuals/ ended up."""
    usd, units = 0.0, 0
    for d in ("visuals", "visuals_unused"):
        f = project.dir / d / SPEND_FILE
        data = read_json(f) if f.is_file() else None
        if data:
            usd += float(data.get("total_usd") or 0)
            units += int(data.get("units") or 0)
    return round(usd, 6), units

