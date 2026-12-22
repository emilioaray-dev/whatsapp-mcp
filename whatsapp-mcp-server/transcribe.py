"""On-demand audio transcription using ffmpeg + whisper-cli (0 MiB idle RAM)."""

import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Tuple


def _resolve_model_path() -> str:
    env_model = os.environ.get("WHISPER_MODEL", "").strip()
    if env_model:
        return env_model
    candidates = [
        Path("/models/ggml-small-q5_1.bin"),
        Path.home() / ".local/share/whisper-models/ggml-small.bin",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return str(candidates[0])


def transcribe_audio_bytes(data: bytes, language: str = "auto") -> Tuple[str, int]:
    """Convert raw audio bytes (e.g. Opus/OGG) to 16kHz WAV and run whisper-cli.

    Returns (transcript_text, duration_ms). All temporary files are deleted on exit.
    """
    model_path = _resolve_model_path()
    if not Path(model_path).is_file():
        raise RuntimeError(f"whisper model not found at {model_path}")

    whisper_bin = os.environ.get("WHISPER_CLI", "whisper-cli")
    threads = str(max(1, min(8, int(os.environ.get("WHISPER_THREADS", "2")))))
    lang = (language or "auto").strip()
    if not lang.isalpha() and lang != "auto":
        lang = "auto"

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="wa-stt-") as tmpdir:
        in_path = Path(tmpdir) / "input.ogg"
        wav_path = Path(tmpdir) / "audio.wav"
        in_path.write_bytes(data)

        ff = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-i",
                str(in_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if ff.returncode != 0 or not wav_path.is_file():
            raise RuntimeError("ffmpeg failed to decode audio")

        cmd = [
            whisper_bin,
            "-m",
            model_path,
            "-t",
            threads,
            "-l",
            lang,
            "--no-timestamps",
            "-nt",
            "-f",
            str(wav_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            raise RuntimeError(f"whisper-cli failed (rc={res.returncode})")

        lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        text = " ".join(lines).strip()
        duration_ms = int((time.monotonic() - t0) * 1000)
        return text, duration_ms
