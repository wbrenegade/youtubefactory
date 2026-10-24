from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

from .errors import PipelineError


class SapiPowerShellTTS:
    """Temporary offline narration adapter using Windows System.Speech through PowerShell."""

    def __init__(
        self,
        *,
        script_path: Path,
        voice_name: str = "",
        rate: int = 0,
        volume: int = 100,
    ) -> None:
        self.script_path = script_path
        self.voice_name = voice_name
        self.rate = rate
        self.volume = volume
        self.powershell = shutil.which("powershell.exe") or shutil.which("powershell")

    def synthesize(self, *, text: str, output_path: Path, text_path: Path) -> float:
        if not self.powershell:
            raise PipelineError(
                "PowerShell was not found. Windows SAPI narration requires powershell.exe "
                "for this Phase 1 offline test."
            )
        if not self.script_path.exists():
            raise PipelineError(f"SAPI helper script not found: {self.script_path}")
        if not text.strip():
            raise PipelineError("Cannot synthesize empty narration.")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        text_path.parent.mkdir(parents=True, exist_ok=True)
        text_path.write_text(text.strip() + "\n", encoding="utf-8")

        args = [
            self.powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.script_path),
            "-TextPath",
            str(text_path),
            "-OutputPath",
            str(output_path),
            "-VoiceName",
            self.voice_name,
            "-Rate",
            str(self.rate),
            "-Volume",
            str(self.volume),
        ]

        completed = subprocess.run(args, text=True, capture_output=True, check=False)
        if completed.returncode != 0:
            stderr = completed.stderr.strip() or completed.stdout.strip()
            raise PipelineError(
                "PowerShell SAPI narration failed. Confirm Windows System.Speech is available "
                f"and try again.\n{stderr}"
            )

        if not output_path.exists() or output_path.stat().st_size <= 44:
            raise PipelineError(f"SAPI did not create a usable WAV file: {output_path}")

        return wav_duration_seconds(output_path)


def wav_duration_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wav_file:
            frames = wav_file.getnframes()
            rate = wav_file.getframerate()
            return frames / float(rate)
    except wave.Error as exc:
        raise PipelineError(f"Unable to read WAV duration for {path}: {exc}") from exc
