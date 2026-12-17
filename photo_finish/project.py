"""Typed project manifests and ffprobe inspection (no transcription)."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess


ROLES = {"auto", "main", "side", "wide", "closeup"}


@dataclass(frozen=True)
class CameraGrade:
    luma: float = 0.0
    cb: float = 0.0
    cr: float = 0.0
    contrast: float = 1.0


@dataclass(frozen=True)
class Source:
    name: str
    path: Path
    role: str = "auto"
    offset_seconds: float | None = None
    unavailable: tuple[tuple[float, float], ...] = ()
    label: str | None = None
    time_scale: float = 1.0
    grade: CameraGrade | None = None


@dataclass(frozen=True)
class Project:
    audio: Path
    cameras: tuple[Source, ...]
    slides: Source | None = None


def _source(item: object, base: Path, index: int, *, slides: bool = False) -> Source:
    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
        raise ValueError("Each source must be an object containing a path")
    path = (base / item["path"]).resolve()
    if not path.is_file():
        raise ValueError(f"Source does not exist: {path}")
    name = item.get("name", "slides" if slides else f"camera-{index + 1}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Source name must be a nonempty string")
    role = item.get("role", "wide" if slides else "auto")
    if role not in ({"wide"} if slides else ROLES):
        raise ValueError(f"Unsupported camera role: {role}")
    offset = item.get("offset_seconds", 0.0 if slides else None)
    if offset is not None:
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ValueError("offset_seconds must be a number or null")
        offset = float(offset)
        if not math.isfinite(offset):
            raise ValueError("offset_seconds must be finite")
    windows = item.get("unavailable", [])
    if not isinstance(windows, list):
        raise ValueError(f"{name}: unavailable must be an array of [start, end] pairs")
    unavailable = []
    for window in windows:
        if (not isinstance(window, list) or len(window) != 2
                or any(type(value) not in (int, float) or not 0 <= value < math.inf for value in window)
                or window[1] <= window[0] or (unavailable and window[0] < unavailable[-1][1])):
            raise ValueError(f"{name}: unavailable intervals must be finite, ordered and nonoverlapping")
        unavailable.append(tuple(window))
    label = item.get("label", name)
    if not isinstance(label, str) or not label.strip():
        raise ValueError(f"{name}: label must be a nonempty string")
    scale = item.get("time_scale", 1)
    if type(scale) not in (int, float) or not 0.995 <= scale <= 1.005:
        raise ValueError(f"{name}: time_scale must be a number between 0.995 and 1.005")
    if scale != 1 and (offset is None or slides):
        raise ValueError(f"{name}: manual time_scale requires a camera with offset_seconds")
    grade = None
    if "grade" in item:
        if slides:
            raise ValueError(f"{name}: grade is available for cameras only")
        settings = item["grade"]
        ranges = {"luma": (-24, 24), "cb": (-16, 16), "cr": (-16, 16), "contrast": (0.8, 1.2)}
        if (not isinstance(settings, dict) or settings.keys() - ranges.keys()
                or any(type(value) not in (int, float)
                       or not ranges[key][0] <= value <= ranges[key][1]
                       for key, value in settings.items())):
            raise ValueError(f"{name}: invalid SDR camera grade; see README for supported fields and bounds")
        grade = CameraGrade(**settings)
    return Source(name, path, role, offset, tuple(unavailable), label, scale, grade)


def load_project(manifest: str | Path) -> Project:
    manifest = Path(manifest).expanduser().resolve()
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Project manifest must be a JSON object")
    audio_path = data.get("audio")
    if not isinstance(audio_path, str):
        raise ValueError("audio must be a path to the separate microphone recording")
    audio = (manifest.parent / audio_path).resolve()
    if not audio.is_file():
        raise ValueError(f"Microphone recording does not exist: {audio}")
    cameras_data = data.get("cameras")
    if not isinstance(cameras_data, list) or not cameras_data:
        raise ValueError("Provide one or more cameras; there is no fixed camera limit")
    cameras = tuple(_source(item, manifest.parent, i) for i, item in enumerate(cameras_data))
    if len({cam.name for cam in cameras}) != len(cameras):
        raise ValueError("Camera names must be unique")
    slides = _source(data["slides"], manifest.parent, 0, slides=True) if data.get("slides") is not None else None
    if slides and slides.name in {camera.name for camera in cameras}:
        raise ValueError("Slides source name must differ from camera names")
    return Project(audio, cameras, slides)


def probe(path: Path) -> dict:
    """Return ffprobe JSON metadata, failing clearly if FFmpeg is absent."""
    try:
        process = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format",
             "-of", "json", str(path)],
            capture_output=True, text=True, check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Install FFmpeg and ensure ffprobe is on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"Cannot inspect {path}: {exc.stderr.strip()}") from exc
    return json.loads(process.stdout)


def duration(path: Path) -> float:
    info = probe(path)
    value = info.get("format", {}).get("duration")
    if value is None:
        raise ValueError(f"Could not determine recording duration: {path}")
    return float(value)


def stream_duration(path: Path, kind: str) -> float:
    """Inspect the same first stream that the renderer maps."""
    return _selected_stream(path, kind)[1]


def _selected_stream(path: Path, kind: str) -> tuple[dict, float, dict]:
    info = probe(path)
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == kind), None)
    if stream is None or (kind == "video" and stream.get("disposition", {}).get("attached_pic")):
        raise ValueError(f"{path}: no usable {kind} stream")
    value = stream.get("duration")
    ticks, scale = stream.get("duration_ts"), stream.get("time_base")
    try:
        if ticks is not None and scale:
            result = float(int(ticks) * Fraction(scale))
        else:
            if value in (None, "N/A"):
                value = stream.get("tags", {}).get("DURATION")
                if value and ":" in value:
                    hours, minutes, seconds = value.split(":")
                    value = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                elif len(info.get("streams", [])) == 1:
                    value = info.get("format", {}).get("duration")
            result = float(value)
    except (ValueError, TypeError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError(f"{path}: unknown {kind} stream duration") from exc
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{path}: invalid {kind} stream duration")
    return stream, result, info.get("format", {})


def has_audio(path: Path) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe(path).get("streams", []))
