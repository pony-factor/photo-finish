"""FFmpeg assembly keeps the lavalier soundtrack continuous across all video cuts."""
from __future__ import annotations

import math
from pathlib import Path
import subprocess
import tempfile
from typing import Callable

from .director import EditPlan, Shot
from .mastering import AUDIO_PROFILES, measure_audio
from .preflight import video_seek_origin
from .project import CameraGrade, Project, Source, probe, stream_duration


def _grade_filter(source: Source) -> str:
    grade = source.grade
    if grade is None or grade == CameraGrade():
        return ""
    stream = next((s for s in probe(source.path).get("streams", [])
                   if s.get("codec_type") == "video"), {})
    required = {"color_transfer": "bt709", "color_primaries": "bt709",
                "color_space": "bt709", "color_range": "tv"}
    if any(stream.get(key) != value for key, value in required.items()):
        raise ValueError(f"{source.name}: camera grade requires explicitly tagged limited-range Rec.709 SDR")
    # Adjust 8-bit limited-range code values; do not change transfer or tone map.
    return ("format=yuv420p,lutyuv="
            f"y='clip((val-126)*{grade.contrast:.6f}+126+{grade.luma:.6f},16,235)':"
            f"u='clip(val+{grade.cb:.6f},16,240)':v='clip(val+{grade.cr:.6f},16,240)',")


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


def composition_filter(layout: str, *, width: int, height: int, fps: int,
                       camera_clock: float, camera_grade: str = "") -> str:
    """Fit both inputs, without cropping slide content or stretching either one."""
    if min(width, height) < 16:
        raise ValueError("Slide compositions require a canvas of at least 16 by 16 pixels")

    def fit(w: int, h: int, scale: float, grade: str = "") -> str:
        return (f"setpts=(PTS-STARTPTS)*{scale:.12f},fps={fps}," + grade +
                "scale=max(2\\,round(iw*sar/2)*2):ih,setsar=1,"
                f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p,"
                f"tpad=stop_mode=clone:stop_duration={2 / fps}")

    if layout == "split":
        slide_width = round(width / 3) * 2
        return (f"[0:v]{fit(slide_width, height, 1)}[slide];"
                f"[1:v]{fit(width-slide_width, height, camera_clock, camera_grade)}[camera];"
                "[slide][camera]hstack=shortest=1[v]")
    inset_w, inset_h = round(width / 8) * 2, round(height / 8) * 2
    margin = max(2, (min(width, height) // 50) // 2 * 2)
    return (f"[0:v]{fit(width, height, 1)}[slide];"
            f"[1:v]{fit(inset_w, inset_h, camera_clock, camera_grade)}[camera];"
            f"[slide][camera]overlay=W-w-{margin}:H-h-{margin}:shortest=1[v]")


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
           clean_audio: bool = True, audio_profile: str | None = None,
           on_audio_report: Callable[[dict], None] | None = None) -> Path:
    """Encode selected camera segments, then lay original master audio over once.

    Re-encoding video is necessary for cuts and camera pans; lav audio is *never*
    split at camera boundaries. Optional denoising/normalization cannot remove
    any words or pauses because there is no speech detection or time editing.
    """
    if min(width, height, fps) <= 0 or width % 2 or height % 2:
        raise ValueError("Dimensions must be positive even numbers; fps positive")
    profile = audio_profile if audio_profile is not None else ("standard" if clean_audio else "off")
    if profile not in AUDIO_PROFILES:
        raise ValueError("Unknown microphone cleanup profile")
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
    active = {shot.source for shot in plan.shots} | {shot.presenter_source for shot in plan.shots}
    grades = {name: _grade_filter(src) for name, src in sources.items() if name in active}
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
            command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                       "-ss", str(max(0.0, local_time) + seek_origins[shot.source]), "-i", str(source.path)]
            if shot.presenter_source:
                presenter = shot.presenter_source
                camera_clock = plan.time_scales.get(presenter, 1.0)
                camera_time = (shot.start - plan.offsets[presenter]) / camera_clock
                command += ["-ss", str(max(0., camera_time) + seek_origins[presenter]),
                            "-i", str(sources[presenter].path), "-filter_complex_threads", "1",
                            "-filter_complex", composition_filter(shot.slide_layout, width=width,
                                                                  height=height, fps=fps, camera_clock=camera_clock,
                                                                  camera_grade=grades[presenter]),
                            "-map", "[v]"]
            else:
                command += ["-map", "0:v:0",
                            "-vf", f"setpts=(PTS-STARTPTS)*{scale:.12f},"
                            + grades[shot.source] + video_filter(shot, width=width, height=height, fps=fps)
                            + f",tpad=stop_mode=clone:stop_duration={2 / fps}"]
            command += ["-an", "-frames:v", str(frames[index]),
                        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-r", str(fps), str(segment)]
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
        filters = AUDIO_PROFILES[profile]
        if filters:
            final += ["-af", filters]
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
        report = None
        if on_audio_report:
            source = measure_audio(project.audio)
            peak = source["true_peak_dbtp"]
            report = {"profile": profile, "source": source, "output": measure_audio(candidate),
                      "warning": ("Source true peak is at or above 0 dBTP; listen for clipping. "
                                  "Cleanup cannot recover already clipped samples.")
                      if peak is not None and peak >= 0 else None}
        dest.hardlink_to(candidate)
        if report is not None and on_audio_report is not None:
            on_audio_report(report)
    return dest
