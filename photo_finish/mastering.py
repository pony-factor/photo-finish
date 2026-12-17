"""Optional continuous, whole-recording microphone processing and measurement."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import subprocess

AUDIO_PROFILES = {
    "off": None,
    "gentle": "highpass=f=60,afftdn=nr=6:nf=-45,loudnorm=I=-16:TP=-1.5:LRA=11",
    "standard": "highpass=f=80,afftdn=nf=-25,loudnorm=I=-16:TP=-1.5:LRA=11",
}


def measure_audio(path: Path) -> dict:
    """Measure the mapped first audio stream's integrated loudness and true peak."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path),
             "-map", "0:a:0", "-af", "loudnorm=print_format=json", "-f", "null", "-"],
            check=True, capture_output=True, text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Install FFmpeg and ensure ffmpeg is on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"FFmpeg loudness measurement failed: {exc.stderr[-1000:]}") from exc
    blocks = re.findall(r'\{\s*"input_i"\s*:[^}]*\}', result.stderr)
    if not blocks:
        raise RuntimeError("FFmpeg did not return loudness measurements")
    values = json.loads(blocks[-1])

    def finite(name: str) -> float | None:
        value = float(values[name])
        return value if math.isfinite(value) else None

    return {"integrated_lufs": finite("input_i"), "true_peak_dbtp": finite("input_tp")}
