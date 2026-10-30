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


def build_engine(tts_config: dict[str, Any], project_root: Path, engine_name: str) -> SentenceEngine:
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
            return [
                _narrate_scene(engine, scene, index, len(video_spec["scenes"]), pauses, audio_dir, text_dir, log)
                for index, scene in enumerate(video_spec["scenes"])
            ]
        except PipelineError as exc:
            errors.append(f"{engine_name}: {exc}")
            log(f"WARNING: narration engine '{engine_name}' failed: {exc}")
    raise PipelineError("All narration engines failed:\n" + "\n".join(errors))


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
