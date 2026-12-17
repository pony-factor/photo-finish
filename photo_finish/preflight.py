"""Describe source timing before directing. Unknown alignment stays unknown."""
from fractions import Fraction
from pathlib import Path
import subprocess

from .project import Project, _selected_stream, has_audio, probe


def _media(path: Path, kind: str) -> dict:
    stream, length, container = _selected_stream(path, kind)
    meta = {key: stream.get(key) for key in (
        "index", "codec_name", "time_base", "start_pts", "start_time",
        "duration_ts", "avg_frame_rate", "r_frame_rate", "width", "height",
        "sample_aspect_ratio", "color_space", "color_range", "color_primaries",
        "color_transfer", "sample_rate")}
    side = stream.get("side_data_list", [])
    meta["rotation_degrees"] = next((x["rotation"] for x in side if "rotation" in x),
                                    stream.get("tags", {}).get("rotate", 0))
    meta.update(path=str(path), duration=length, container_start_time=container.get("start_time"))
    if kind == "video":
        meta["seek_origin_seconds"] = _relative_stream_start(stream, container)
    return meta


def _relative_stream_start(stream: dict, container: dict) -> float:
    try:
        base = Fraction(container.get("start_time", 0))
        pts, scale = stream.get("start_pts"), stream.get("time_base")
        stream_start = (Fraction(pts) * Fraction(scale) if pts is not None and scale
                        else Fraction(stream.get("start_time", 0)))
        return max(0.0, float(stream_start - base))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return 0.0


def stream_seek_origin(path: Path, kind: str) -> float:
    """FFmpeg input seeks are relative to the container, not always to video."""
    stream, _, container = _selected_stream(path, kind)
    return _relative_stream_start(stream, container)


def video_seek_origin(path: Path) -> float:
    return stream_seek_origin(path, "video")


def scratch_to_video_offset(path: Path) -> float:
    """Translate a camera's decoded scratch-audio offset to its first video frame."""
    info = probe(path)
    streams = info.get("streams", [])
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if audio is None or video is None:
        raise ValueError(f"{path}: scratch alignment requires audio and video streams")
    container = info.get("format", {})
    return _relative_stream_start(video, container) - _relative_stream_start(audio, container)


def verify_source_decode(path: Path, kind: str, stream_index: int) -> None:
    """Scan one selected stream without creating or buffering decoded media."""
    media_filter = ["-af", "anull"] if kind == "audio" else ["-vf", "null"]
    try:
        subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-abort_on", "empty_output",
            "-err_detect", "explode", "-i", str(path), "-map", f"0:{stream_index}",
            *media_filter, "-f", "null", "-",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
           stderr=subprocess.PIPE, text=True, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError("Install FFmpeg and ensure ffmpeg is on PATH") from exc
    except subprocess.CalledProcessError as exc:
        reason = (exc.stderr or "the decoder reported an error").strip().splitlines()[-1]
        raise ValueError(f"{path}: cannot decode {kind} stream {stream_index}: {reason[:500]}") from exc


def inspect_project(project: Project, offsets: dict[str, float] | None = None,
                    *, verify_decode: bool = False) -> dict:
    master = _media(project.audio, "audio")
    if verify_decode:
        verify_source_decode(project.audio, "audio", master["index"])
    decoded = set()
    rows = []
    for source in (*project.cameras, *((project.slides,) if project.slides else ())):
        details = _media(source.path, "video")
        key = (source.path, details["index"])
        if verify_decode and key not in decoded:
            verify_source_decode(source.path, "video", details["index"])
            decoded.add(key)
        offset = offsets.get(source.name, source.offset_seconds) if offsets is not None else source.offset_seconds
        if source == project.slides and offset is None:
            offset = 0.0
        length = details["duration"]
        scale = source.time_scale
        available = []
        if offset is not None:
            first = 0.0
            for a, b in (*source.unavailable, (length, length)):
                left, right = max(0.0, offset + first * scale), min(master["duration"], offset + min(length, a) * scale)
                if left < right:
                    available.append([left, right])
                first = b
        rows.append(dict(details, name=source.name, label=source.label or source.name, role=source.role, offset_seconds=offset,
                         available=available if offset is not None else None,
                         source_unavailable=source.unavailable, time_scale=scale, scratch_audio=has_audio(source.path),
                         slides=source == project.slides))
    gaps = []
    tail = 0.0
    for left, right in sorted(x for s in rows if not s["slides"] for x in (s["available"] or [])):
        if left > tail + 1e-6:
            gaps.append([tail, left])
        tail = max(tail, right)
    if tail < master["duration"] - 1e-6:
        gaps.append([tail, master["duration"]])
    return {"audio": master, "sources": rows, "uncovered_by_aligned_cameras": gaps,
            "decode_verified": verify_decode,
            "pending_alignment": [s["name"] for s in rows if s["available"] is None]}
