"""Decode a small, silent source still for a planned cut without writing files."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

from .director import EditPlan
from .preflight import video_seek_origin
from .project import Project


@dataclass(frozen=True)
class CutPreview:
    image: bytes
    source: str
    timeline_seconds: float
    source_seconds: float
    presenter: str | None


def preview_cut(project: Project, plan: EditPlan, index: int) -> CutPreview:
    if not 0 <= index < len(plan.shots):
        raise ValueError("Choose a cut that exists in the plan.")
    shot = plan.shots[index]
    sources = {camera.name: camera for camera in project.cameras}
    if project.slides:
        sources[project.slides.name] = project.slides
    if shot.source not in sources or Path(plan.audio).resolve() != project.audio:
        raise ValueError("Cut preview sources do not match the project.")
    source = sources[shot.source]
    seconds = (shot.start - plan.offsets[shot.source]) / plan.time_scales.get(shot.source, 1.0)
    if seconds < -0.005:
        raise ValueError("The selected source does not cover the cut start.")
    seconds = max(0.0, seconds)
    seek = seconds + video_seek_origin(source.path)
    try:
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", str(seek),
            "-i", str(source.path), "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", "scale=480:270:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=480:270:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
            "-frames:v", "1", "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1",
        ], capture_output=True, check=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Decoding the preview took too long.") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace")[-800:].strip()
        raise RuntimeError(f"Cannot decode preview: {message}") from exc
    if not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("No picture was decoded at the planned cut.")
    presenter = sources[shot.presenter_source].path.name if shot.presenter_source else None
    return CutPreview(result.stdout, source.path.name, shot.start, seconds, presenter)
