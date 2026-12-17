"""Describe source timing before directing. Unknown alignment stays unknown."""
from pathlib import Path

from .project import Project, _selected_stream, has_audio as _has_scratch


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
    return meta


def video_seek_origin(path: Path) -> float:
    """FFmpeg input seeks are relative to the container, not always to video."""
    stream, _, container = _selected_stream(path, "video")
    try:
        delta = float(stream.get("start_time", 0)) - float(container.get("start_time", 0))
    except (ValueError, TypeError):
        return 0.0
    return max(0.0, delta) if delta < float("inf") else 0.0


def inspect_project(project: Project, offsets: dict[str, float] | None = None) -> dict:
    master = _media(project.audio, "audio")
    rows = []
    for source in (*project.cameras, *((project.slides,) if project.slides else ())):
        details = _media(source.path, "video")
        offset = offsets.get(source.name, source.offset_seconds) if offsets is not None else source.offset_seconds
        if source == project.slides and offset is None:
            offset = 0.0
        length = details["duration"]
        available = []
        if offset is not None:
            first = 0.0
            for a, b in (*source.unavailable, (length, length)):
                left, right = max(0.0, offset + first), min(master["duration"], offset + min(length, a))
                if left < right:
                    available.append([left, right])
                first = b
        rows.append(dict(details, name=source.name, label=source.label or source.name, role=source.role, offset_seconds=offset,
                         available=available if offset is not None else None,
                         source_unavailable=source.unavailable, scratch_audio=_has_scratch(source.path),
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
            "pending_alignment": [s["name"] for s in rows if s["available"] is None]}
