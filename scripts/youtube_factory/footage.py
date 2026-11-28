"""Commentary videos over the customer's own footage (2026-11-28), e.g. their gameplay recording.

  probe(path)                    duration / size / audio of an uploaded file (ffprobe)
  find_highlights(files, n)      the n most eventful stretches: 1-second bins scored by loudness (ebur128 momentary) and scene changes
                                 (ffmpeg scene score), smoothed over the segment length, picked best-first without overlaps, kept in order
  describe(...)                  one small vision call per highlight ("what is happening"), so the writer can talk about the footage
  prepare_commentary(...)        project/footage/highlights.json: the input the commentary writer and the renderer read
  attach_footage(...)            render-time: every scene plays its highlight's stretch of footage (full screen, with the game sound)
  mix_footage_audio(...)         the footage's own sound under the narration (fixed low level), for the final mix

Only files the customer uploaded are used; nothing is fetched from other sites.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

SEGMENT_SECONDS = 12.0
MIN_GAP = 4.0
EDGE = 1.5                 # skip the very start/end of a recording (menus, the stop-recording click)
GAME_VOLUME = 0.22         # about -13 dB: the game is heard, the narrator stays clear
MAX_HIGHLIGHTS = 10
HIGHLIGHTS_FILE = "footage/highlights.json"


def probe(path: Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise ValueError(f"not a readable video: {Path(path).name}")
    d = json.loads(r.stdout or "{}")
    streams = d.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError(f"no video picture in {Path(path).name}")
    return {"seconds": float((d.get("format") or {}).get("duration") or 0.0), "width": int(video.get("width") or 0),
            "height": int(video.get("height") or 0), "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


_PTS = re.compile(r"pts_time:([0-9.]+)")


def _parse_metadata(text: str, key: str) -> list[tuple[float, float]]:
    out, t = [], None
    for line in text.splitlines():
        m = _PTS.search(line)
        if m:
            t = float(m.group(1))
        elif t is not None and line.startswith(key + "="):
            try:
                out.append((t, float(line.split("=", 1)[1])))
            except ValueError:
                pass
    return out


def activity(path: Path, seconds: float, has_audio: bool, work: Path) -> list[float]:
    """Per-second activity of one file: z(loudness) + 0.7 * z(scene changes). One ffmpeg pass on a small, 4 fps copy of the picture."""
    work.mkdir(parents=True, exist_ok=True)
    vfile, afile = work / f"{Path(path).stem}.scene.txt", work / f"{Path(path).stem}.loud.txt"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(Path(path).resolve()), "-map", "0:v:0",
           "-vf", f"scale=160:-2,fps=4,select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file={vfile.name}", "-f", "null", "-"]
    if has_audio:   # a second output of the same pass: the sound's momentary loudness every 100 ms
        cmd += ["-map", "0:a:0", "-af", f"ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file={afile.name}", "-f", "null", "-"]
    # cwd=work: the metadata file names go into the filter graph, where a Windows drive letter's ':' would split the option
    subprocess.run(cmd, capture_output=True, timeout=max(120, int(seconds * 2)), check=False, cwd=str(work))
    n = max(1, int(seconds))
    scene, loud = [0.0] * n, [-70.0] * n
    counts = [0] * n
    if vfile.is_file():
        for t, v in _parse_metadata(vfile.read_text(encoding="utf-8", errors="replace"), "lavfi.scene_score"):
            if 0 <= int(t) < n and v >= 0.12:
                scene[int(t)] += v
    if afile.is_file():
        for t, v in _parse_metadata(afile.read_text(encoding="utf-8", errors="replace"), "lavfi.r128.M"):
            i = int(t)
            if 0 <= i < n and v > -120:
                loud[i] = (loud[i] * counts[i] + max(-70.0, v)) / (counts[i] + 1) if counts[i] else max(-70.0, v)
                counts[i] += 1

    def z(xs: list[float]) -> list[float]:
        mean = sum(xs) / len(xs)
        sd = (sum((x - mean) ** 2 for x in xs) / len(xs)) ** 0.5 or 1.0
        return [(x - mean) / sd for x in xs]

    zs, zl = z(scene), (z(loud) if has_audio and any(counts) else [0.0] * n)
    return [zl[i] + 0.7 * zs[i] for i in range(n)]


def pick_segments(score: list[float], count: int, length: float = SEGMENT_SECONDS, gap: float = MIN_GAP) -> list[tuple[float, float]]:
    """Best non-overlapping windows of `length` s (by mean activity), returned in time order as (start, score)."""
    n = len(score)
    L = max(1, min(int(length), n))
    edge = int(min(EDGE, max(0, (n - L) // 2)))
    sums = []
    for s in range(edge, max(edge, n - L - edge) + 1):
        sums.append((sum(score[s:s + L]) / L, s))
    chosen: list[tuple[float, float]] = []
    for value, s in sorted(sums, reverse=True):
        if len(chosen) >= count:
            break
        if all(abs(s - c) >= L + gap for c, _ in chosen):
            chosen.append((float(s), round(value, 3)))
    return sorted(chosen)


def find_highlights(files: list[Path], count: int, work: Path, length: float = SEGMENT_SECONDS) -> list[dict[str, Any]]:
    """Highlights across all files, spread by how long each file is; each {"file", "start", "length", "score", "seconds_in_file"}."""
    infos = [(Path(f), probe(Path(f))) for f in files]
    total = sum(i["seconds"] for _, i in infos) or 1.0
    out: list[dict[str, Any]] = []
    for f, info in infos:
        if info["seconds"] < 3:
            continue
        share = max(1, round(count * info["seconds"] / total))
        seg_len = min(length, max(3.0, info["seconds"] - 2 * EDGE))
        for start, sc in pick_segments(activity(f, info["seconds"], info["has_audio"], work), share, seg_len):
            out.append({"file": str(f), "start": start, "length": round(seg_len, 2), "score": sc, "seconds_in_file": info["seconds"],
                        "has_audio": info["has_audio"]})
    return out[:count]


def frame_uri(path: Path, at: float) -> str | None:
    import base64

    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, at):.2f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=512:-2", "-q:v", "4",
                        "-f", "image2", "-c:v", "mjpeg", "pipe:1"], capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode("ascii")


DESCRIBE_SYSTEM = ("You watch short stretches of a creator's own video recording (often gameplay) and say plainly what is happening, so a "
                   "narrator can comment on it. Describe only what is visible: the action, the setting, what changes. Do not guess names, "
                   "scores or facts you cannot see. Return JSON only.")


def describe(llm: Any, topic: str, highlights: list[dict[str, Any]], progress: Callable[[str], None] = print) -> None:
    """Fills highlight["what"] (one or two sentences) in place; leaves it empty when the vision model is not available."""
    for i, h in enumerate(highlights, start=1):
        if h.get("what") or llm is None:
            continue
        uris = [u for u in (frame_uri(Path(h["file"]), h["start"] + h["length"] * k) for k in (0.2, 0.5, 0.85)) if u]
        if not uris:
            continue
        try:
            d = llm.generate_json(DESCRIBE_SYSTEM, f"Video topic: {topic}\nThese are 3 frames from a {h['length']:.0f}-second stretch, in order. "
                                  'Return {"what": "one or two sentences: what happens in this stretch", "mood": "one word"}',
                                  purpose="footage_describe", max_tokens=400, images=uris,
                                  validator=lambda x: [] if isinstance(x, dict) and str(x.get("what", "")).strip() else ['need {"what": "..."}'], repairs=1)
            h["what"], h["mood"] = str(d["what"])[:300], str(d.get("mood") or "")[:30]
        except Exception as exc:  # noqa: BLE001 - the writer still gets timings and can comment generally
            progress(f"  highlight {i}: could not describe it ({type(exc).__name__})")
            if "refused" in str(exc).lower() or "cap" in str(exc).lower():
                return


def prepare_commentary(project: Any, files: list[Path], *, llm: Any = None, count: int = 8, progress: Callable[[str], None] = print) -> dict[str, Any]:
    """Finds and describes the highlights once (cached in footage/highlights.json)."""
    existing = project.read(HIGHLIGHTS_FILE, None)
    if existing and [h["file"] for h in existing.get("files", [])] == [str(f) for f in files] and existing.get("highlights"):
        return existing
    topic = str((project.read("topic.json") or {}).get("question") or "")
    highlights = find_highlights(files, min(MAX_HIGHLIGHTS, count), project.dir / "footage" / "analysis")
    if not highlights:
        raise ValueError("no usable footage (every file is shorter than 3 seconds or unreadable)")
    progress(f"footage: {len(highlights)} highlight(s) picked from {len(files)} file(s)")
    describe(llm, topic, highlights, progress)
    data = {"files": [{"file": str(f), **probe(f)} for f in files], "highlights": highlights}
    project.write(HIGHLIGHTS_FILE, data)
    return data


def highlights_block(data: dict[str, Any]) -> str:
    lines = []
    for i, h in enumerate(data.get("highlights") or [], start=1):
        lines.append(f"- H{i} ({h['length']:.0f} s): {h.get('what') or 'an eventful stretch of the footage (no description available)'}")
    return ("THE FOOTAGE (the customer's own recording; the video plays these highlights in this order while you talk):\n" + "\n".join(lines))


# ---------------------------------------------------------------- render

def _section_highlights(content: dict[str, Any], n: int) -> dict[int, int]:
    """chapter index -> highlight index: 'highlight' sections take H1..Hn in order; the hook shows the best one, the ending the last."""
    out: dict[int, int] = {}
    k = 0
    chapters = []
    for sc in content.get("scenes", []):
        ch = sc.get("chapter") or {}
        if ch.get("index") is not None and ch["index"] not in [c for c, _ in chapters]:
            chapters.append((ch["index"], ch.get("kind")))
    for idx, kind in chapters:
        if kind == "highlight":
            out[idx] = min(k, n - 1)
            k += 1
    for idx, kind in chapters:
        if idx not in out:
            out[idx] = 0 if kind == "hook" else n - 1
    return out


def attach_footage(project: Any, content: dict[str, Any]) -> list[str]:
    """Every scene plays its section's highlight: scenes of one section continue through the footage from where the last one stopped."""
    data = project.read(HIGHLIGHTS_FILE, None)
    hl = (data or {}).get("highlights") or []
    if not hl:
        return []
    by_chapter = _section_highlights(content, len(hl))
    used: dict[int, float] = {}
    attached = []
    for sc in content.get("scenes", []):
        ch = (sc.get("chapter") or {}).get("index")
        if ch is None or ch not in by_chapter:
            continue
        h = hl[by_chapter[ch]]
        offset = used.get(ch, 0.0)
        need = max(2.0, len(str(sc.get("narration") or "").split()) / 2.5)   # ~150 wpm with pauses: where the next scene picks up
        start = float(h["start"]) + offset
        room = float(h["seconds_in_file"]) - start - 0.2
        if room < 2.0:   # the section ran past the end of the file: start this scene earlier in the same highlight
            start, offset = float(h["start"]), 0.0
            room = float(h["seconds_in_file"]) - start - 0.2
        used[ch] = offset + need
        sc["media"] = {"kind": "video", "path": h["file"], "start": round(start, 2), "clip_duration": round(max(2.0, room), 2), "loop": False,
                       "hold": "push_in", "sha256": f"footage{by_chapter[ch]}_{int(start * 10)}", "provider": "customer_upload",
                       "origin": "upload", "rights": "approved", "fullscreen": True, "game_audio": bool(h.get("has_audio")),
                       "frames_root": str(project.dir / "footage" / "frames")}
        attached.append(str(sc.get("id")))
    return attached


def mix_footage_audio(scenes: list[dict[str, Any]], starts: list[float], durations: list[float], narration: Path, out: Path, ffmpeg: str = "ffmpeg") -> Path | None:
    """The narration track with each footage scene's own sound underneath, at GAME_VOLUME; None when no scene has footage sound."""
    pieces = []
    for sc, t0, dur in zip(scenes, starts, durations):
        m = sc.get("media") or {}
        if m.get("game_audio") and m.get("path"):
            pieces.append((m["path"], float(m.get("start", 0.0)), min(dur, float(m.get("clip_duration") or dur)), t0))
    if not pieces:
        return None
    args = [ffmpeg, "-v", "error", "-y", "-i", str(narration)]
    chains, labels = [], []
    for k, (path, start, dur, t0) in enumerate(pieces, start=1):
        args += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(path)]
        ms = int(round(t0 * 1000))
        chains.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,volume={GAME_VOLUME},afade=t=in:d=0.3,"
                      f"afade=t=out:st={max(0.0, dur - 0.4):.3f}:d=0.4,adelay={ms}|{ms}[g{k}]")
        labels.append(f"[g{k}]")
    chains.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo[n];[n]{''.join(labels)}amix=inputs={len(pieces) + 1}:duration=first:normalize=0[out]")
    args += ["-filter_complex", ";".join(chains), "-map", "[out]", "-c:a", "pcm_s16le", str(out)]
    r = subprocess.run(args, capture_output=True, timeout=600)
    return out if r.returncode == 0 and out.is_file() else None
