"""FFmpeg assembly keeps the lavalier soundtrack continuous across all video cuts."""
from __future__ import annotations

import math
from pathlib import Path
import subprocess
import tempfile

from .director import EditPlan, Shot
from .preflight import video_seek_origin
from .project import Project, Source, stream_duration


def video_filter(shot: Shot, *, width: int, height: int, fps: int) -> str:
    """Smooth side-angle reframe; stable main; noncropping full-screen slides."""
    if shot.kind == "slides":
        return (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
                f"setsar=1,fps={fps},format=yuv420p")
    if shot.crop_x is not None:
        # Crop after output-FPS sampling so the ease uses the rendered clock.
        # Spare width coordinates cannot leave the scaled image.
        zoom_width = round(width * 1.08 / 2) * 2
        zoom_height = round(height * 1.08 / 2) * 2
        a, b = shot.crop_x
        span = max(1, round((shot.end - shot.start) * fps) - 1)
        u = f"min(n/{span}\\,1)"
        x = f"(iw-ow)*({a:.5f}+({b-a:.5f})*({u})*({u})*(3-2*({u})))"
        return (f"scale={zoom_width}:{zoom_height}:force_original_aspect_ratio=increase,"
                f"setsar=1,fps={fps},crop={width}:{height}:{x}:(ih-oh)/2:exact=1,"
                f"format=yuv420p")
    if shot.gentle_pan:
        # Spare 8% space for a subtle horizontal digital camera move.
        zoom_width = round(width * 1.08 / 2) * 2
        zoom_height = round(height * 1.08 / 2) * 2
        return (f"scale={zoom_width}:{zoom_height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}:(iw-ow)*(0.5+0.13*sin(n/{fps * 5})):(ih-oh)/2,"
                f"setsar=1,fps={fps},format=yuv420p")
    return (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps},format=yuv420p")


def _run(command: list[str]) -> None:
    try:
        subprocess.run(command, check=True, capture_output=True)
    except FileNotFoundError as exc:
        raise RuntimeError("Install FFmpeg and ensure ffmpeg is on PATH") from exc
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.decode("utf-8", errors="replace")[-1800:] if exc.stderr else str(exc)
        raise RuntimeError(f"FFmpeg failed: {msg}") from exc


def render(project: Project, plan: EditPlan, output: str | Path, *,
           width: int = 1920, height: int = 1080, fps: int = 30,
           clean_audio: bool = True) -> Path:
    """Encode selected camera segments, then lay original master audio over once.

    Re-encoding video is necessary for cuts and camera pans; lav audio is *never*
    split at camera boundaries. Optional denoising/normalization cannot remove
    any words or pauses because there is no speech detection or time editing.
    """
    if min(width, height, fps) <= 0 or width % 2 or height % 2:
        raise ValueError("Dimensions must be positive even numbers; fps positive")
    plan.validate_project(project)
    # Quantize cut boundaries cumulatively so rounding does not accumulate.
    boundaries = [0, *(round(shot.end * fps) for shot in plan.shots[:-1]),
                  math.ceil(plan.duration * fps - 1e-8)]
    frames = [end - start for start, end in zip(boundaries, boundaries[1:])]
    if any(count <= 0 for count in frames):
        raise ValueError("A shot is shorter than one output frame; move the cut or raise the frame rate")
    dest = Path(output).expanduser().resolve()
    originals = {project.audio.resolve(), *(c.path.resolve() for c in project.cameras)}
    if project.slides:
        originals.add(project.slides.path.resolve())
    if dest in originals:
        raise ValueError("Refusing to overwrite a source recording")
    if dest.exists():
        raise FileExistsError(f"Output already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    sources: dict[str, Source] = {c.name: c for c in project.cameras}
    if project.slides:
        sources[project.slides.name] = project.slides
    seek_origins = {name: video_seek_origin(src.path) for name, src in sources.items()}
    with tempfile.TemporaryDirectory(prefix=".photo-finish-", dir=dest.parent) as work:
        scratch = Path(work)
        segment_names: list[Path] = []
        for index, shot in enumerate(plan.shots):
            source = sources[shot.source]
            scale = plan.time_scales.get(shot.source, 1.0)
            local_time = (shot.start - plan.offsets[shot.source]) / scale
            if local_time < -0.005:
                raise ValueError(f"Negative source time for {shot.source}")
            segment = scratch / f"segment-{index:05d}.mp4"
            command = [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", str(max(0.0, local_time) + seek_origins[shot.source]), "-i", str(source.path),
                "-an", "-map", "0:v:0", "-frames:v", str(frames[index]),
                "-vf", f"setpts=(PTS-STARTPTS)*{scale:.12f},"
                + video_filter(shot, width=width, height=height, fps=fps)
                + f",tpad=stop_mode=clone:stop_duration={2 / fps}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-r", str(fps), str(segment),
            ]
            _run(command)
            segment_duration = stream_duration(segment, "video")
            if abs(segment_duration - frames[index] / fps) > 0.5 / fps:
                raise RuntimeError(f"{shot.source}: could not render every frame of shot {index + 1}")
            segment_names.append(segment)
        concat_list = scratch / "segments.txt"
        # Paths are generated inside our temporary directory; no untrusted inputs.
        concat_list.write_text(
            "".join(f"file '{segment.name}'\n" for segment in segment_names),
            encoding="utf-8"
        )
        joined = scratch / "video.mp4"
        _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
              "-f", "concat", "-safe", "1", "-i", str(concat_list),
              "-c", "copy", "-an", str(joined)])
        final = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-n", "-i", str(joined), "-i", str(project.audio),
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                 "-c:a", "aac", "-b:a", "192k"]
        if clean_audio:
            final += ["-af", "highpass=f=80,afftdn=nf=-25,loudnorm=I=-16:TP=-1.5:LRA=11"]
        # Map the entire microphone stream. Never use -shortest or a cut-derived -t.
        candidate = scratch / "finished.mp4"
        final += ["-movflags", "+faststart", str(candidate)]
        _run(final)
        audio_length = stream_duration(candidate, "audio")
        video_length = stream_duration(candidate, "video")
        if abs(audio_length - plan.duration) > 0.025 or abs(video_length - plan.duration) > 1 / fps + 1e-6:
            raise RuntimeError(
                f"Rendered audio ({audio_length:.3f}s) or video ({video_length:.3f}s) "
                f"does not cover the complete microphone timeline ({plan.duration:.3f}s)"
            )
        dest.hardlink_to(candidate)
    return dest
