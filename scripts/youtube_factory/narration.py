"""Phase 2 narration: Kokoro neural TTS (local, CPU) with Windows SAPI fallback.

Each scene is synthesized sentence by sentence so the renderer knows exactly when
each sentence starts. Silence is trimmed from every sentence, then controlled pauses
are inserted between sentences and around sections, which keeps pacing consistent
regardless of which engine produced the audio.
"""

from __future__ import annotations

import os
import re
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .errors import PipelineError
from .tts import SapiPowerShellTTS


@dataclass(frozen=True)
class SentenceSpan:
    start: float
    end: float
    text: str


@dataclass
class SceneNarration:
    scene_id: str
    wav_path: Path
    duration: float
    sentences: list[SentenceSpan]
    engine: str
    stats: dict[str, float] = field(default_factory=dict)


class SentenceEngine(Protocol):
    name: str

    def synthesize(self, text: str) -> tuple[np.ndarray, int]: ...


_ESPEAK_LIB: Any = None  # the one in-place espeak library of this process (see load_espeak_in_place)


def load_espeak_in_place() -> None:
    """Make phonemizer load espeak from its installed (read-only) path instead of a copy in a fresh tempdir.

    phonemizer copies the .so into tempfile.mkdtemp() so several wrappers can coexist; the SaaS worker's /tmp is a
    noexec tmpfs, so loading the copy fails ("failed to map segment"). We only ever need one espeak per process, so the
    library is loaded and initialized once and shared, and never terminated (a later wrapper would lose its state).
    Windows keeps phonemizer's own behavior."""
    if os.name == "nt":
        return
    import ctypes
    from pathlib import Path as _Path

    from phonemizer.backend.espeak import api, wrapper

    if getattr(wrapper.EspeakAPI, "_ytf_in_place", False):
        return

    class InPlaceEspeakAPI(api.EspeakAPI):
        _ytf_in_place = True

        def __init__(self, library: Any, data_path: Any) -> None:  # noqa: D401 - mirrors api.EspeakAPI
            global _ESPEAK_LIB
            self._tempdir = None
            if _ESPEAK_LIB is None:
                lib = ctypes.cdll.LoadLibrary(str(library))
                data = str(data_path).encode("utf-8") if data_path is not None else None
                if lib.espeak_Initialize(0x02, 0, data, 0) <= 0:  # 0x02: AUDIO_OUTPUT_SYNCHRONOUS
                    raise RuntimeError("failed to initialize espeak shared library")
                _ESPEAK_LIB = lib
            self._library = _ESPEAK_LIB
            self._library_path = _Path(self._shared_library_path(_ESPEAK_LIB))

    wrapper.EspeakAPI = InPlaceEspeakAPI


class KokoroEngine:
    """Kokoro-82M via kokoro-onnx (ONNX Runtime, CPU). Apache-2.0 model weights."""

    name = "kokoro"

    def __init__(self, *, model_path: Path, voices_path: Path, voice: str, speed: float, lang: str) -> None:
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:
            raise PipelineError(
                "kokoro-onnx is not installed. Run: .\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt"
            ) from exc
        load_espeak_in_place()
        for path in (model_path, voices_path):
            if not path.exists():
                raise PipelineError(
                    f"Kokoro model file missing: {path}. Run: .\\.venv\\Scripts\\python.exe scripts\\download_kokoro_models.py"
                )
        if not 0.5 <= speed <= 2.0:
            raise PipelineError(f"Kokoro speed must be between 0.5 and 2.0, got {speed}.")
        self._kokoro = Kokoro(str(model_path), str(voices_path))
        if voice not in self._kokoro.get_voices():
            raise PipelineError(f"Kokoro voice '{voice}' not found in {voices_path.name}.")
        self.voice = voice
        self.speed = speed
        self.lang = lang

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        samples, sample_rate = self._kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        return np.asarray(samples, dtype=np.float32), int(sample_rate)


class SapiEngine:
    """Wraps the original Phase 1 PowerShell System.Speech adapter, one sentence at a time."""

    name = "sapi_powershell"

    def __init__(self, *, script_path: Path, voice: str, rate: int, volume: int) -> None:
        self._tts = SapiPowerShellTTS(script_path=script_path, voice_name=voice, rate=rate, volume=volume)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        with tempfile.TemporaryDirectory(prefix="ytf_sapi_") as tmp:
            wav_path = Path(tmp) / "sentence.wav"
            self._tts.synthesize(text=text, output_path=wav_path, text_path=Path(tmp) / "sentence.txt")
            return read_wav_mono(wav_path)


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [part.strip() for part in parts if part.strip()]


def trim_silence(samples: np.ndarray, sample_rate: int, threshold_db: float = -45.0, pad_s: float = 0.04) -> np.ndarray:
    if samples.size == 0:
        return samples
    threshold = 10 ** (threshold_db / 20.0)
    loud = np.flatnonzero(np.abs(samples) > threshold)
    if loud.size == 0:
        return samples[:0]
    pad = int(pad_s * sample_rate)
    return samples[max(0, loud[0] - pad) : min(samples.size, loud[-1] + pad + 1)]


def longest_silence_seconds(samples: np.ndarray, sample_rate: int, threshold_db: float = -45.0, window_s: float = 0.02) -> float:
    window = max(1, int(window_s * sample_rate))
    usable = samples[: samples.size - samples.size % window]
    if usable.size == 0:
        return 0.0
    rms = np.sqrt(np.mean(usable.reshape(-1, window) ** 2, axis=1))
    quiet = rms < 10 ** (threshold_db / 20.0)
    longest = run = 0
    for is_quiet in quiet:
        run = run + 1 if is_quiet else 0
        longest = max(longest, run)
    return longest * window / sample_rate


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    try:
        with wave.open(str(path), "rb") as wav_file:
            channels = wav_file.getnchannels()
            width = wav_file.getsampwidth()
            rate = wav_file.getframerate()
            raw = wav_file.readframes(wav_file.getnframes())
    except wave.Error as exc:
        raise PipelineError(f"Unable to read WAV {path}: {exc}") from exc
    if width != 2:
        raise PipelineError(f"Expected 16-bit PCM WAV, got {width * 8}-bit: {path}")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def write_wav_mono(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm.tobytes())


def scale_internal_pauses(
    samples: np.ndarray,
    sample_rate: int,
    multiplier: float = 1.0,
    min_pause_s: float = 0.30,
    threshold_db: float = -45.0,
) -> np.ndarray:
    if multiplier >= 1.0 or samples.size == 0:
        return samples
    threshold = 10 ** (threshold_db / 20.0)
    quiet = np.abs(samples) <= threshold
    edges = np.diff(np.concatenate(([0], quiet.view(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    out: list[np.ndarray] = []
    cursor = 0
    for i0, i1 in zip(starts, ends):
        dur = (i1 - i0) / sample_rate
        if dur >= min_pause_s:
            new_len = int(round(max(min_pause_s, dur * multiplier) * sample_rate))
            if new_len < (i1 - i0):
                left = new_len // 2
                right = new_len - left
                out.append(samples[cursor : i0 + left])
                cursor = i1 - right
    out.append(samples[cursor:])
    return np.concatenate(out) if out else samples


@dataclass(frozen=True)
class PauseConfig:
    lead_in: float = 0.30
    sentence: float = 0.32
    tail: float = 0.55
    first_lead_in: float = 0.55
    last_tail: float = 1.10
    section: float | None = None  # Phase 8.1: optional pause before a scene marked section_start (None = lead_in, the original behavior)
    multiplier: float = 1.0


def decode_audio(data: bytes, *, rate: int = 24000, tempo: float = 1.0) -> np.ndarray:
    """Any audio file -> mono float32 at `rate` via ffmpeg (stdin/stdout only), optionally sped up without changing pitch."""
    import subprocess

    filters = [f"atempo={tempo:.3f}"] if abs(tempo - 1.0) > 0.005 else []
    cmd = ["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0", *(["-af", ",".join(filters)] if filters else []),
           "-ac", "1", "-ar", str(rate), "-f", "f32le", "pipe:1"]
    proc = subprocess.run(cmd, input=data, capture_output=True, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        raise PipelineError(f"could not decode narration audio: {proc.stderr[:200]!r}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


class FalChatterboxEngine:
    """The customer's own voice (FaceFree, 2026-11-28): Chatterbox zero-shot voice cloning on fal.ai ($0.025 per 1000 characters).

    The reference sample goes inline as a base64 data URI (never a public link). Every sentence of the video is requested up front in
    parallel (`prepare`), and its cost is written to `spend_file` BEFORE the request is sent (fail closed, like the AI clips). Chatterbox
    has no speed setting, so the pace is applied with ffmpeg's atempo (same pitch)."""

    name = "fal_chatterbox"
    ENDPOINT = "fal-ai/chatterbox/text-to-speech"
    USD_PER_1K_CHARS = 0.025
    RATE = 24000
    POLL_SECONDS = 1.5
    MAX_WAIT = 240.0

    def __init__(self, *, sample: Path, speed: float, spend_file: Path | None, key: str, client: Any = None, workers: int = 4) -> None:
        if not key:
            raise PipelineError("FAL_KEY is not set: the cloned voice can't be used")
        sample = Path(sample)
        if not sample.is_file():
            raise PipelineError("the voice sample for this cloned voice is missing")
        import base64

        mime = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg"}.get(sample.suffix.lower(), "audio/mpeg")
        self.reference = f"data:{mime};base64," + base64.b64encode(sample.read_bytes()).decode("ascii")
        if client is None:
            from .visuals.ai_clips import FalClient

            client = FalClient(key)
        self.client, self.speed, self.spend_file, self.workers = client, float(speed), spend_file, max(1, int(workers))
        self._cache: dict[str, np.ndarray] = {}
        self._context: dict[str, tuple[str, str]] = {}

    def _record(self, chars: int) -> None:
        if self.spend_file is None:
            return
        import json
        import threading

        lock = getattr(FalChatterboxEngine, "_lock", None) or threading.Lock()
        FalChatterboxEngine._lock = lock
        with lock:
            path = Path(self.spend_file)
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"total_usd": 0.0, "characters": 0, "requests": 0}
            data["characters"] = int(data["characters"]) + chars
            data["requests"] = int(data["requests"]) + 1
            data["total_usd"] = round(float(data["total_usd"]) + chars / 1000 * self.USD_PER_1K_CHARS, 6)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    LABEL = "cloned voice"

    def payload(self, text: str) -> dict[str, Any]:
        return {"text": text, "audio_url": self.reference, "exaggeration": 0.35, "temperature": 0.6, "cfg": 0.5, "seed": 11}

    def tempo(self) -> float:
        return self.speed

    def _fetch(self, text: str) -> np.ndarray:
        try:
            return self._fetch_once(text)
        except PipelineError:
            raise
        except Exception as exc:   # network/HTTP errors (e.g. fal's 422 content-policy refusal) must reach the whole-video fallback
            raise PipelineError(f"{self.LABEL} request failed: {exc}") from exc

    def _fetch_once(self, text: str) -> np.ndarray:
        import time

        self._record(len(text))   # counted as charged before submitting: a request that may have run is never free
        req = self.client.submit(self.ENDPOINT, self.payload(text))
        waited = 0.0
        while True:
            st = str(self.client.status(req).get("status", "")).upper()
            if st == "COMPLETED":
                break
            if st in ("FAILED", "ERROR", "CANCELLED") or waited > self.MAX_WAIT:
                raise PipelineError(f"{self.LABEL} request {st.lower() or 'timed out'}")
            time.sleep(self.POLL_SECONDS)
            waited += self.POLL_SECONDS
        url = ((self.client.result(req) or {}).get("audio") or {}).get("url")
        if not url:
            raise PipelineError(f"{self.LABEL} returned no audio")
        status, _h, body = self.client.http(url, headers={"Accept": "audio/*"}, timeout=120.0, retries=2)
        if int(status) >= 300 or len(body) < 1000:
            raise PipelineError(f"{self.LABEL} download failed: HTTP {status}")
        return decode_audio(body, rate=self.RATE, tempo=self.tempo())

    def prepare(self, sentences: list[str]) -> None:
        from concurrent.futures import ThreadPoolExecutor

        for i, text in enumerate(sentences):   # neighbours, so a remote voice keeps one flowing intonation across sentences
            self._context.setdefault(text, (sentences[i - 1] if i else "", sentences[i + 1] if i + 1 < len(sentences) else ""))
        todo = list(dict.fromkeys(s for s in sentences if s not in self._cache))
        with ThreadPoolExecutor(self.workers) as pool:
            for text, audio in zip(todo, pool.map(self._fetch, todo)):
                self._cache[text] = audio

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        if text not in self._cache:
            self._cache[text] = self._fetch(text)
        return self._cache[text], self.RATE


class FalElevenLabsEngine(FalChatterboxEngine):
    """Premium narrators (FaceFree, 2026-12-07): ElevenLabs Multilingual v2 stock voices on fal.ai, $0.10 per 1000 characters.
    Same parallel fetch, fail-closed spend record and whole-video Kokoro fallback as the cloned voice; the pace is ElevenLabs' own
    speed setting (0.7-1.2), and each sentence is sent with its neighbours so the delivery flows."""

    name = "fal_elevenlabs"
    ENDPOINT = "fal-ai/elevenlabs/tts/multilingual-v2"
    USD_PER_1K_CHARS = 0.10
    LABEL = "premium voice"

    def __init__(self, *, voice: str, speed: float, spend_file: Path | None, key: str, client: Any = None, workers: int = 4) -> None:
        if not key:
            raise PipelineError("FAL_KEY is not set: the premium voice can't be used")
        if client is None:
            from .visuals.ai_clips import FalClient

            client = FalClient(key)
        self.voice = str(voice)
        self.client, self.speed, self.spend_file, self.workers = client, max(0.7, min(1.2, float(speed))), spend_file, max(1, int(workers))
        self._cache: dict[str, np.ndarray] = {}
        self._context: dict[str, tuple[str, str]] = {}

    def payload(self, text: str) -> dict[str, Any]:
        prev, nxt = self._context.get(text, ("", ""))
        body: dict[str, Any] = {"text": text, "voice": self.voice, "stability": 0.45, "similarity_boost": 0.75, "style": 0.15,
                                "speed": self.speed, "apply_text_normalization": "auto"}
        if prev:
            body["previous_text"] = prev[-400:]
        if nxt:
            body["next_text"] = nxt[:400]
        return body

    def tempo(self) -> float:
        return 1.0   # speed is applied by ElevenLabs itself


def build_engine(tts_config: dict[str, Any], project_root: Path, engine_name: str) -> SentenceEngine:
    if engine_name == "fal_elevenlabs":
        cfg = tts_config.get("fal_elevenlabs", {})
        spend = cfg.get("spend_file")
        return FalElevenLabsEngine(voice=str(cfg.get("voice", "Brian")), speed=float(cfg.get("speed", 1.0)),
                                   spend_file=Path(spend) if spend else None, key=os.environ.get("FAL_KEY", "").strip())
    if engine_name == "fal_chatterbox":
        cfg = tts_config.get("fal_chatterbox", {})
        spend = cfg.get("spend_file")
        return FalChatterboxEngine(sample=Path(str(cfg.get("sample", ""))), speed=float(cfg.get("speed", 1.0)),
                                   spend_file=Path(spend) if spend else None, key=os.environ.get("FAL_KEY", "").strip())
    if engine_name == "kokoro":
        kokoro_cfg = tts_config.get("kokoro", {})
        model_path = project_root / kokoro_cfg.get("model_path", "models/kokoro/kokoro-v1.0.onnx")
        voices_path = project_root / kokoro_cfg.get("voices_path", "models/kokoro/voices-v1.0.bin")
        shared = os.environ.get("YTF_KOKORO_DIR")   # SaaS image: one read-only copy shared by every tenant work directory
        if shared:
            model_path, voices_path = Path(shared) / model_path.name, Path(shared) / voices_path.name
        return KokoroEngine(
            model_path=model_path,
            voices_path=voices_path,
            voice=str(kokoro_cfg.get("voice", "am_michael")),
            speed=float(kokoro_cfg.get("speed", 1.0)),
            lang=str(kokoro_cfg.get("lang", "en-us")),
        )
    if engine_name == "sapi_powershell":
        sapi_cfg = tts_config.get("sapi", {})
        return SapiEngine(
            script_path=project_root / "scripts" / "sapi_speak.ps1",
            voice=str(sapi_cfg.get("voice", "")),
            rate=int(sapi_cfg.get("rate", 0)),
            volume=int(sapi_cfg.get("volume", 100)),
        )
    raise PipelineError(f"Unknown TTS engine: {engine_name}")


def narrate_scenes(
    *,
    video_spec: dict[str, Any],
    project_root: Path,
    audio_dir: Path,
    text_dir: Path,
    log: Any = print,
) -> list[SceneNarration]:
    """Synthesize every scene with the primary engine; on any failure, redo all scenes with the fallback.

    Falling back for the whole video (rather than per scene) keeps one consistent narrator.
    """
    tts_config = video_spec.get("tts", {})
    primary = str(tts_config.get("engine", "kokoro"))
    fallback = tts_config.get("fallback_engine", "sapi_powershell")
    pause_cfg = tts_config.get("pauses", {})
    pauses = PauseConfig(**{k: float(v) for k, v in pause_cfg.items() if k in PauseConfig.__dataclass_fields__})

    order = [primary] + ([fallback] if fallback and fallback != primary else [])
    errors: list[str] = []
    for engine_name in order:
        try:
            engine = build_engine(tts_config, project_root, engine_name)
            log(f"Narration engine: {engine_name}")
            if hasattr(engine, "prepare"):   # remote engines fetch every sentence of the video up front, in parallel
                engine.prepare([s for scene in video_spec["scenes"] for s in split_sentences(scene["narration"])])
            return [
                _narrate_scene(engine, scene, index, len(video_spec["scenes"]), pauses, audio_dir, text_dir, log)
                for index, scene in enumerate(video_spec["scenes"])
            ]
        except PipelineError as exc:
            errors.append(f"{engine_name}: {exc}")
            log(f"WARNING: narration engine '{engine_name}' failed: {exc}")
    raise PipelineError("All narration engines failed:\n" + "\n".join(errors))


def narrate_changed_scenes(*, video_spec: dict[str, Any], project_root: Path, audio_dir: Path, text_dir: Path, manifest_path: Path,
                           log: Any = print) -> list[SceneNarration]:
    """Edit Scene (2026-12-19): reuse each scene's audio from the previous render when its id, its sentences and its place (first,
    last) are unchanged and the narrator is the same; voice only the other scenes. Anything that can't be matched for certain falls
    back to voicing the whole video (narrate_scenes), so new words are never paired with old audio."""
    import json
    import shutil

    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    primary = str((video_spec.get("tts") or {}).get("engine", "kokoro"))
    old = manifest.get("scenes") or []
    if not old or str(manifest.get("narration_engine", "")) != primary:
        return narrate_scenes(video_spec=video_spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir, log=log)
    scenes = video_spec["scenes"]
    by_id = {s["id"]: (i, s) for i, s in enumerate(old)}

    def reusable(index: int, scene: dict[str, Any]) -> dict[str, Any] | None:
        hit = by_id.get(scene["id"])
        if hit is None:
            return None
        oi, src = hit
        same_place = (oi == 0) == (index == 0) and (oi == len(old) - 1) == (index == len(scenes) - 1)
        if not same_place or split_sentences(scene["narration"]) != [x["text"] for x in src.get("sentences", [])]:
            return None
        wav = Path(src.get("audio_path") or "")
        if not wav.is_file():
            return None
        audio, rate = read_wav_mono(wav)
        return src if abs(audio.size / rate - float(src.get("duration_seconds") or -1)) <= 0.002 else None

    plan = [reusable(i, sc) for i, sc in enumerate(scenes)]
    todo = [i for i, src in enumerate(plan) if src is None]
    if len(todo) == len(scenes):
        return narrate_scenes(video_spec=video_spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir, log=log)
    tts_config = video_spec.get("tts", {})
    pauses = PauseConfig(**{k: float(v) for k, v in tts_config.get("pauses", {}).items() if k in PauseConfig.__dataclass_fields__})
    audio_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    log(f"Narration: {len(scenes) - len(todo)} scene(s) keep their audio, {len(todo)} voiced again with {primary}")
    engine = None
    if todo:
        try:
            engine = build_engine(tts_config, project_root, primary)
            if hasattr(engine, "prepare"):
                engine.prepare([s for i in todo for s in split_sentences(scenes[i]["narration"])])
        except PipelineError as exc:
            log(f"WARNING: narration engine '{primary}' failed ({exc}); voicing the whole video again")
            return narrate_scenes(video_spec=video_spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir, log=log)
    out: list[SceneNarration] = []
    for i, (scene, src) in enumerate(zip(scenes, plan)):
        if src is None:
            try:
                out.append(_narrate_scene(engine, scene, i, len(scenes), pauses, audio_dir, text_dir, log))
            except PipelineError as exc:   # the same narrator must speak every scene: start over with the normal fallback chain
                log(f"WARNING: narration engine '{primary}' failed ({exc}); voicing the whole video again")
                return narrate_scenes(video_spec=video_spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir, log=log)
            continue
        wav_path = audio_dir / f"{scene['id']}.wav"
        if Path(src["audio_path"]).resolve() != wav_path.resolve():
            shutil.copy2(src["audio_path"], wav_path)
        audio, rate = read_wav_mono(wav_path)
        spans = [SentenceSpan(float(x["start"]), float(x["end"]), x["text"]) for x in src["sentences"]]
        (text_dir / f"{scene['id']}.txt").write_text("\n".join(x.text for x in spans) + "\n", encoding="utf-8")
        speech_only = np.concatenate([audio[int(x.start * rate) : int(x.end * rate)] for x in spans])
        stats = {"sample_rate": float(rate), "rms_dbfs": round(20 * np.log10(max(1e-9, float(np.sqrt(np.mean(speech_only**2))))), 2),
                 "longest_internal_silence_s": round(longest_silence_seconds(speech_only, rate), 3),
                 "words_per_minute": round(len(scene["narration"].split()) / max(0.1, sum(x.end - x.start for x in spans)) * 60.0, 1)}
        out.append(SceneNarration(scene["id"], wav_path, audio.size / rate, spans, primary, stats))
    return out


def reuse_narration(*, manifest_path: Path, video_spec: dict[str, Any], audio_dir: Path, text_dir: Path, log: Any = print) -> list[SceneNarration]:
    """Reuse a previous render's per-scene WAVs and sentence timings unchanged (no TTS).

    Refuses unless every scene id and every narration sentence matches the source render exactly,
    so a visual-only re-render can never pair new wording with old audio."""
    import json
    import shutil

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    scenes = video_spec["scenes"]
    if len(manifest["scenes"]) != len(scenes):
        raise PipelineError(f"Cannot reuse narration: source has {len(manifest['scenes'])} scenes, this render has {len(scenes)}.")
    audio_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    engine = str(manifest.get("narration_engine", "kokoro"))
    log(f"Narration: reusing {engine} audio from {manifest['video_id']} (no synthesis)")
    out: list[SceneNarration] = []
    for scene, src in zip(scenes, manifest["scenes"]):
        sentences = split_sentences(scene["narration"])
        if scene["id"] != src["id"] or sentences != [s["text"] for s in src["sentences"]]:
            raise PipelineError(f"Cannot reuse narration: {scene['id']} text differs from the source render.")
        wav_path = audio_dir / f"{scene['id']}.wav"
        shutil.copy2(src["audio_path"], wav_path)
        audio, rate = read_wav_mono(wav_path)
        duration = audio.size / rate
        if abs(duration - float(src["duration_seconds"])) > 0.002:
            raise PipelineError(f"Cannot reuse narration: {scene['id']} audio length changed ({duration:.3f}s vs {src['duration_seconds']}s).")
        spans = [SentenceSpan(float(s["start"]), float(s["end"]), s["text"]) for s in src["sentences"]]
        (text_dir / f"{scene['id']}.txt").write_text("\n".join(sentences) + "\n", encoding="utf-8")
        speech_only = np.concatenate([audio[int(s.start * rate) : int(s.end * rate)] for s in spans])
        stats = {
            "sample_rate": float(rate),
            "rms_dbfs": round(20 * np.log10(max(1e-9, float(np.sqrt(np.mean(speech_only**2))))), 2),
            "longest_internal_silence_s": round(longest_silence_seconds(speech_only, rate), 3),
            "words_per_minute": round(len(scene["narration"].split()) / max(0.1, sum(s.end - s.start for s in spans)) * 60.0, 1),
        }
        out.append(SceneNarration(scene["id"], wav_path, duration, spans, engine, stats))
    return out


def _narrate_scene(
    engine: SentenceEngine,
    scene: dict[str, Any],
    index: int,
    scene_count: int,
    pauses: PauseConfig,
    audio_dir: Path,
    text_dir: Path,
    log: Any,
) -> SceneNarration:
    scene_id = scene["id"]
    sentences = split_sentences(scene["narration"])
    if not sentences:
        raise PipelineError(f"{scene_id}: narration has no sentences.")
    text_dir.mkdir(parents=True, exist_ok=True)
    (text_dir / f"{scene_id}.txt").write_text("\n".join(sentences) + "\n", encoding="utf-8")

    lead = pauses.first_lead_in if index == 0 else (pauses.section if pauses.section is not None and scene.get("section_start") else pauses.lead_in)
    tail = pauses.last_tail if index == scene_count - 1 else pauses.tail

    chunks: list[np.ndarray] = []
    spans: list[SentenceSpan] = []
    sample_rate = 0
    cursor = 0
    for sentence_index, sentence in enumerate(sentences):
        samples, rate = engine.synthesize(sentence)
        if sample_rate and rate != sample_rate:
            raise PipelineError(f"{scene_id}: engine changed sample rate mid-scene ({sample_rate} -> {rate}).")
        sample_rate = rate
        if sentence_index == 0:
            chunks.append(np.zeros(int(lead * rate), dtype=np.float32))
            cursor += chunks[-1].size
        else:
            chunks.append(np.zeros(int(pauses.sentence * rate), dtype=np.float32))
            cursor += chunks[-1].size
        speech = scale_internal_pauses(trim_silence(samples, rate), rate, pauses.multiplier)
        if speech.size < rate * 0.2:
            raise PipelineError(f"{scene_id}: sentence {sentence_index + 1} produced no audible speech.")
        spans.append(SentenceSpan(cursor / rate, (cursor + speech.size) / rate, sentence))
        chunks.append(speech)
        cursor += speech.size
    chunks.append(np.zeros(int(tail * sample_rate), dtype=np.float32))
    audio = np.concatenate(chunks)

    peak = float(np.abs(audio).max())
    if peak > 0:
        audio = audio * min(4.0, 0.89 / peak)  # peak-normalize to about -1 dBFS; loudness is set later
    wav_path = audio_dir / f"{scene_id}.wav"
    write_wav_mono(wav_path, audio, sample_rate)

    speech_only = np.concatenate([audio[int(s.start * sample_rate) : int(s.end * sample_rate)] for s in spans])
    stats = {
        "sample_rate": float(sample_rate),
        "rms_dbfs": round(20 * np.log10(max(1e-9, float(np.sqrt(np.mean(speech_only**2))))), 2),
        "longest_internal_silence_s": round(longest_silence_seconds(speech_only, sample_rate), 3),
        "words_per_minute": round(
            len(scene["narration"].split()) / max(0.1, sum(s.end - s.start for s in spans)) * 60.0, 1
        ),
    }
    duration = audio.size / sample_rate
    log(f"  {scene_id}: {duration:5.2f}s, {len(spans)} sentences, {stats['words_per_minute']} wpm")
    return SceneNarration(scene_id, wav_path, duration, spans, engine.name, stats)
