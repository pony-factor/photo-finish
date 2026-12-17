"""Align camera scratch audio to a continuous lavalier master by signal similarity.

The audio is never transcribed or edited to find a sync point.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import numpy as np

from .alignment import Alignment, measure_alignment
from .preflight import scratch_to_video_offset, stream_seek_origin
from .project import Project, has_audio, stream_duration


SAMPLE_RATE = 8000
HOP_SECONDS = 0.08


def decode_audio(path: Path, *, start: float = 0.0, seconds: float | None = None, rate: int = SAMPLE_RATE) -> np.ndarray:
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(path)]
    if seconds is not None:
        cmd += ["-t", str(seconds)]
    cmd += ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(rate), "-f", "f32le", "pipe:1"]
    try:
        result = subprocess.run(cmd, capture_output=True, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError("Install FFmpeg and ensure ffmpeg is on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"Cannot decode sound from {path}: {exc.stderr.decode(errors='replace')}") from exc
    return np.frombuffer(result.stdout, dtype="<f4").copy()


def energy_envelope(samples: np.ndarray, *, rate: int = SAMPLE_RATE) -> np.ndarray:
    """Slow amplitude modulation follows the same speech across microphones."""
    hop = max(1, round(rate * HOP_SECONDS))
    count = len(samples) // hop
    if not count:
        raise ValueError("Audio is too short to synchronize")
    frames = samples[:count * hop].reshape(count, hop).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    # Compress microphone-level differences; emphasize phrase onsets.
    compressed = np.log1p(40 * rms)
    smooth = np.convolve(compressed, np.ones(5) / 5, mode="same")
    return np.diff(smooth, prepend=smooth[0])


def estimate_offset(master: np.ndarray, camera: np.ndarray, *, max_lag_seconds: float = 60) -> tuple[float, float]:
    """Return camera start relative to master, and correlation quality.

    Positive offset means the camera recording begins later than microphone
    audio; frame at global time t is camera-local time t - offset.
    """
    if max_lag_seconds < 0:
        raise ValueError("max_lag_seconds cannot be negative")
    max_bins = round(max_lag_seconds / HOP_SECONDS)
    best_score, best_lag = -2.0, 0
    for lag in range(-max_bins, max_bins + 1):
        if lag >= 0:
            a, b = master[lag:], camera
        else:
            a, b = master, camera[-lag:]
        size = min(len(a), len(b))
        if size < round(8 / HOP_SECONDS):
            continue
        a, b = a[:size], b[:size]
        a, b = a - a.mean(), b - b.mean()
        denominator = np.linalg.norm(a) * np.linalg.norm(b)
        if denominator < 1e-10:
            continue
        score = float(np.dot(a, b) / denominator)
        if score > best_score:
            best_score, best_lag = score, lag
    if best_score < 0.25:
        raise ValueError(
            f"Audio alignment is uncertain (similarity {best_score:.2f}). "
            "Set an explicit offset_seconds for this camera."
        )
    return round(best_lag * HOP_SECONDS, 3), round(best_score, 3)


def synchronize_maps(project: Project, *, max_lag_seconds: float = 60) -> dict[str, Alignment]:
    """Derive audio-clock maps; never resample or alter the master recording."""
    result = {}
    for camera in project.cameras:
        if camera.offset_seconds is not None:
            result[camera.name] = Alignment(camera.offset_seconds, camera.time_scale, None, 0)
            continue
        if not has_audio(camera.path):
            raise ValueError(f"{camera.name}: no scratch audio; supply offset_seconds in the manifest")
        try:
            camera_origin = stream_seek_origin(camera.path, "audio")
            master_origin = stream_seek_origin(project.audio, "audio")
            measured = measure_alignment(
                lambda start, count: decode_audio(camera.path, start=camera_origin + start, seconds=count),
                lambda start, count: decode_audio(project.audio, start=master_origin + start, seconds=count),
                stream_duration(camera.path, "audio"), stream_duration(project.audio, "audio"),
                SAMPLE_RATE, max_lag_seconds,
            )
        except ValueError as exc:
            raise ValueError(f"{camera.name}: {exc}") from exc
        result[camera.name] = Alignment(
            measured.offset + scratch_to_video_offset(camera.path) * measured.scale,
            measured.scale, measured.confidence, measured.windows, measured.warning,
        )
    return result


def synchronize(project: Project, *, max_lag_seconds: float = 60) -> dict[str, float]:
    """Return source starts for callers that only consume constant offsets."""
    return {name: value.offset for name, value in
            synchronize_maps(project, max_lag_seconds=max_lag_seconds).items()}
