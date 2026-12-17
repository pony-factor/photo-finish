"""Plan cuts with local audio prosody and visual framing, without rewriting speech."""
from __future__ import annotations

from bisect import bisect_right
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Callable, Protocol

from .analysis import AudioMoment, VisualMoment, VisualSampler, analyze_voice, choose_main
from .project import ROLES, Project, Source, stream_duration
from .sync import decode_audio


@dataclass(frozen=True)
class Shot:
    start: float
    end: float
    source: str
    kind: str
    gentle_pan: bool = False
    reason: str | None = None
    crop_x: tuple[float, float] | list[float] | None = None
    slide_layout: str | None = None
    presenter_source: str | None = None


@dataclass
class EditPlan:
    duration: float
    audio: str
    main_camera: str
    offsets: dict[str, float]
    roles: dict[str, str]
    shots: list[Shot]
    time_scales: dict[str, float] = field(default_factory=dict)

    @classmethod
    def load(cls, filename: str | Path) -> "EditPlan":
        """Load a user-editable cut plan for re-rendering."""
        return cls.from_data(json.loads(Path(filename).read_text(encoding="utf-8")))

    @classmethod
    def from_data(cls, data: object) -> "EditPlan":
        """Validate an editable cut plan from parsed JSON."""
        fields = {"duration", "audio", "main_camera", "offsets", "roles", "shots"}
        if not isinstance(data, dict) or not fields <= data.keys() <= fields | {"time_scales"}:
            raise ValueError("Edit plan is missing required fields or uses an unknown schema")
        if not isinstance(data["shots"], list):
            raise ValueError("Edit plan shots must be an array")
        try:
            shots = [Shot(**item) for item in data["shots"]]
        except TypeError as exc:
            raise ValueError("Each edit plan shot must use the documented fields") from exc
        plan = cls(data["duration"], data["audio"], data["main_camera"],
                   data["offsets"], data["roles"], shots, data.get("time_scales", {}))
        plan.validate_structure()
        return plan

    def validate_structure(self) -> None:
        validate_shots(self.shots, self.duration)
        for value in (self.audio, self.main_camera):
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError("Invalid microphone path or main camera in edit plan")
        if (not isinstance(self.roles, dict)
                or self.main_camera not in self.roles
                or any(not isinstance(name, str) or not name.strip()
                       or not isinstance(role, str) or role not in ROLES - {"auto"}
                       for name, role in self.roles.items())):
            raise ValueError("Invalid camera roles in edit plan")
        if (not isinstance(self.offsets, dict) or not self.roles.keys() <= self.offsets.keys()
                or any(not isinstance(name, str) or not name.strip() or not _finite(offset)
                       for name, offset in self.offsets.items())):
            raise ValueError("Edit plan requires finite numeric offsets for all sources")
        if (not isinstance(self.time_scales, dict) or not self.time_scales.keys() <= self.roles.keys()
                or any(not _finite(scale) or not 0.995 <= scale <= 1.005
                       for scale in self.time_scales.values())):
            raise ValueError("Invalid camera clock scale in edit plan")
        for shot in self.shots:
            if shot.source not in self.offsets or (
                    shot.kind == "slides" and shot.source in self.roles) or (
                    shot.kind != "slides" and self.roles.get(shot.source) != shot.kind):
                raise ValueError(f"Invalid shot source or role: {shot.source}")

    def validate_project(self, project: Project) -> None:
        """Reject edited timelines before any encoding subprocess can start."""
        self.validate_structure()
        names = {cam.name for cam in project.cameras}
        sources = {cam.name: cam for cam in project.cameras}
        if project.slides:
            sources[project.slides.name] = project.slides
        if len(sources) != len(project.cameras) + bool(project.slides):
            raise ValueError("Project source names must be unique")
        if names != self.roles.keys() or sources.keys() != self.offsets.keys():
            raise ValueError("Edit plan sources do not match this project")
        for shot in self.shots:
            if shot.presenter_source is not None and shot.presenter_source not in names:
                raise ValueError("Slide composition presenter must be a project camera")
        if Path(self.audio).resolve() != project.audio.resolve():
            raise ValueError("Edit plan audio does not match this project's microphone")
        end = stream_duration(project.audio, "audio")
        if not _same_time(end, self.duration):
            raise ValueError("Edit plan duration must preserve the complete microphone recording")
        lengths = {name: stream_duration(source.path, "video") for name, source in sources.items()}
        for shot in self.shots:
            if not _source_available(sources[shot.source], self.offsets, lengths, shot.start, shot.end, self.time_scales):
                raise ValueError(f"{shot.source}: video does not cover {shot.start:g}–{shot.end:g}s")
            if shot.presenter_source and not _source_available(sources[shot.presenter_source], self.offsets,
                    lengths, shot.start, shot.end, self.time_scales):
                raise ValueError(f"{shot.presenter_source}: presenter video does not cover the slide shot")

    def save(self, filename: str | Path) -> None:
        payload = {
            "duration": self.duration,
            "audio": self.audio,
            "main_camera": self.main_camera,
            "offsets": self.offsets,
            "roles": self.roles,
            "time_scales": self.time_scales,
            "shots": [asdict(shot) for shot in self.shots],
        }
        Path(filename).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def assess_camera_roles(project: Project, main: str,
                        snapshots: dict[str, list[VisualMoment]]) -> tuple[dict[str, str], dict[str, dict]]:
    """Decide once from multiple samples; never infer a person’s identity."""
    roles = {}
    evidence = {}
    for camera in project.cameras:
        frames = snapshots.get(camera.name, [])
        visible = [frame for frame in frames if frame.face_visible]
        frontal = sum(frame.view == "front" for frame in visible)
        profiles = sum(frame.view == "profile" for frame in visible)
        fraction = sorted(f.face_fraction for f in visible)
        typical = fraction[len(fraction) // 2] if fraction else 0
        divisor = max(3, len(frames))
        if camera.role != "auto":
            role, confidence, rationale = camera.role, None, "Explicit manifest role"
        elif camera.name == main:
            role, confidence, rationale = "main", frontal / divisor, "Selected primary feed; confidence is frontal evidence"
        elif profiles >= 2 and profiles > frontal:
            role, confidence, rationale = "side", profiles / divisor, "Repeated profile detection"
        elif len(visible) >= 2 and typical >= .11:
            role, confidence, rationale = "closeup", len(visible) / divisor, "Repeated large face within frame"
        elif len(visible) >= 2 and typical < .017:
            role, confidence, rationale = "wide", len(visible) / divisor, "Repeated small face within frame"
        else:
            role, confidence, rationale = "side", None, "Fallback alternate feed; role uncertain"
        roles[camera.name] = role
        evidence[camera.name] = dict(role=role, confidence=confidence, reason=rationale,
                                     frames=len(frames), frontal=frontal, profile=profiles)
    return roles, evidence


def camera_roles(project: Project, main: str,
                 snapshots: dict[str, list[VisualMoment]]) -> dict[str, str]:
    return assess_camera_roles(project, main, snapshots)[0]


def _source_available(source: Source, offsets: dict[str, float],
                      lengths: dict[str, float], start: float, end: float,
                      time_scales: dict[str, float]) -> bool:
    offset = offsets[source.name]
    scale = time_scales.get(source.name, 1.0)
    tail = offset + lengths[source.name] * scale
    return ((start >= offset or _same_time(start, offset))
            and (end <= tail or _same_time(end, tail))
            and not any(start < offset + right * scale - 1e-6 and end > offset + left * scale + 1e-6
                        for left, right in source.unavailable))


def _finite(value: object) -> bool:
    return type(value) in (int, float) and -math.inf < value < math.inf


def _same_time(left: float, right: float) -> bool:
    # A microsecond accommodates media metadata precision, not omitted frames.
    return math.isclose(left, right, rel_tol=0, abs_tol=0.000001)


def validate_shots(shots: list[Shot], end: float) -> None:
    """Guard against missing, overlapping or deleted content."""
    if not _finite(end) or end <= 0:
        raise ValueError("Invalid microphone duration")
    for shot in shots:
        if (not _finite(shot.start) or not _finite(shot.end) or shot.start < 0
                or shot.end <= shot.start):
            raise ValueError("Edit contains an invalid or nonpositive shot")
        if (not isinstance(shot.source, str) or not shot.source.strip()
                or not isinstance(shot.kind, str) or shot.kind not in ROLES - {"auto"} | {"slides"}
                or type(shot.gentle_pan) is not bool
                or (shot.reason is not None and not isinstance(shot.reason, str))):
            raise ValueError("Edit contains an invalid shot source, role or pan")
        if shot.slide_layout is not None or shot.presenter_source is not None:
            if (shot.kind != "slides" or shot.slide_layout not in ("pip", "split")
                    or not isinstance(shot.presenter_source, str) or not shot.presenter_source.strip()
                    or shot.presenter_source == shot.source):
                raise ValueError("A slide composition requires pip or split and a separate presenter camera")
        path = shot.crop_x
        if path is not None and (shot.kind not in {"side", "closeup"} or shot.gentle_pan
                or shot.end - shot.start < 5 or not isinstance(path, (list, tuple))
                or len(path) != 2 or not all(_finite(x) and .25 <= x <= .75 for x in path)):
            raise ValueError("Crop path requires a side or close-up shot of at least five seconds and two positions from 0.25 to 0.75")
    if not shots or shots[0].start != 0 or not _same_time(shots[-1].end, end):
        raise ValueError("Edit would omit part of the microphone recording")
    for first, second in zip(shots, shots[1:]):
        if not _same_time(first.end, second.start):
            raise ValueError("Edit has a gap or overlap")


def side_crop(start_view: VisualMoment | None, end_view: VisualMoment | None,
              duration: float) -> tuple[float, float] | None:
    """Plan a single restrained move only when both samples support it."""
    if duration < 5 or start_view is None or end_view is None:
        return None
    a, b = start_view.safe_face_x, end_view.safe_face_x
    if a is None or b is None or not .025 <= abs(b - a) <= .12:
        return None

    def into_spare_width(x: float) -> float:
        return round(max(.25, min(.75, .5 + (x - .5) * 2.5)), 4)
    left, right = into_spare_width(a), into_spare_width(b)
    if abs(right - left) < .06:
        return None
    return left, right


class CameraVision(Protocol):
    """Local, read-only visual observations on input/source time."""
    def snapshot(self, path: Path, second: float) -> VisualMoment | None: ...
    def slide_changed(self, slide: Source, current: float, previous: float) -> bool: ...


def make_plan(project: Project, offsets: dict[str, float], *,
              time_scales: dict[str, float] | None = None,
              step: float = 2.0, min_shot: float = 4.0, side_max: float = 12.0,
              slide_layout: str = "full",
              on_progress: Callable[[str], None] | None = None,
              on_roles: Callable[[dict[str, dict]], None] | None = None,
              on_prosody: Callable[[list[AudioMoment]], None] | None = None,
              on_motion: Callable[[list[dict]], None] | None = None,
              on_cuts: Callable[[list[dict]], None] | None = None,
              vision_factory: Callable[[], AbstractContextManager[CameraVision]] | None = None) -> EditPlan:
    """Use the main angle for emphasis/movement and side angles for steady delivery.

    Preserve every millisecond of the separate microphone recording. Visual-only
    cuts do not affect speech, silence, fillers, or delivery.
    """
    if slide_layout not in ("full", "pip", "split", "off"):
        raise ValueError("Invalid slide layout")
    if step <= 0 or min_shot <= 0 or side_max < min_shot:
        raise ValueError("Invalid cut timing parameters")
    scales = {c.name: c.time_scale for c in project.cameras} if time_scales is None else time_scales
    end = stream_duration(project.audio, "audio")
    lengths = {camera.name: stream_duration(camera.path, "video") for camera in project.cameras}
    if project.slides:
        lengths[project.slides.name] = stream_duration(project.slides.path, "video")
    moments = analyze_voice(decode_audio(project.audio), step=step)
    if on_prosody:
        on_prosody(moments)
    with (vision_factory or VisualSampler)() as sampler:
        if on_progress:
            on_progress("Classifying cameras from their opening frames")
        initial: dict[str, list[VisualMoment]] = {}
        for camera in project.cameras:
            start = max(0., offsets[camera.name])
            stop = min(end, offsets[camera.name] + lengths[camera.name] * scales.get(camera.name, 1.0))
            opening = min(stop - start, 15.)
            frames = [sampler.snapshot(camera.path, (start + opening * fraction - offsets[camera.name])
                                       / scales.get(camera.name, 1.0))
                      for fraction in (.10, .27, .44, .61, .78) if opening > 0]
            initial[camera.name] = [frame for frame in frames if frame is not None]
        main = choose_main(project.cameras, initial)
        roles, evidence = assess_camera_roles(project, main, initial)
        if on_roles:
            on_roles(evidence)
        sources = {c.name: c for c in project.cameras}
        if project.slides:
            sources[project.slides.name] = project.slides
        time_offsets = {**offsets}
        if project.slides:
            time_offsets[project.slides.name] = project.slides.offset_seconds or 0.0

        shots: list[Shot] = []
        active: str | None = None
        start = 0.0
        steady_for = 0.0
        slide_until = -1.0
        last_seen: dict[str, float] = {}
        motion_trace: list[dict] = []
        cut_trace: list[dict] = []
        reason = "opening_main"
        future_main: dict[int, VisualMoment | None] = {}

        def append(until: float) -> None:
            if active is not None and until > start:
                kind = "slides" if project.slides and active == project.slides.name else roles[active]
                crop = None
                duration = until - start
                if kind in {"side", "closeup"} and duration >= 5:
                    camera = sources[active]
                    def sample_face(fraction: float) -> VisualMoment | None:
                        local = (start + duration * fraction - offsets[active]) / scales.get(active, 1.)
                        return sampler.snapshot(camera.path, local)
                    crop = side_crop(sample_face(.2), sample_face(.8), duration)
                presenter = None
                if kind == "slides" and slide_layout in ("pip", "split"):
                    order = sorted(project.cameras, key=lambda camera: camera.name != main)
                    presenter = next((camera.name for camera in order if _source_available(
                        camera, time_offsets, lengths, start, until, scales)), None)
                shots.append(Shot(start, until, active, kind, False, reason, crop,
                                  slide_layout if presenter else None, presenter))

        if on_progress:
            on_progress("Planning cuts from prosody, gestures and visual composition")
        sample_times = [moment.time for moment in moments]
        cuts = {0.0, end, *(t for t in sample_times if 0 < t < end)}
        for source in sources.values():
            if slide_layout == "off" and source is project.slides:
                continue
            offset = time_offsets[source.name]
            edits = (0, lengths[source.name], *(point for span in source.unavailable for point in span))
            scale = scales.get(source.name, 1.0)
            cuts.update(offset + point * scale for point in edits if 0 < offset + point * scale < end)
        points = sorted(cuts)
        for position, (t, limit) in enumerate(zip(points, points[1:])):
            index = max(0, bisect_right(sample_times, t) - 1)
            moment = moments[index] if moments else AudioMoment(t, 0, 0, 0, True, True)
            available = [cam for cam in project.cameras
                         if _source_available(cam, time_offsets, lengths, t, limit, scales)]
            if not available:
                raise ValueError(
                    f"No camera footage covers {t:.1f}–{limit:.1f}s of lavalier audio. "
                    "Add a covering camera or correct synchronization offsets."
                )
            # Look only at relevant, sparse frames; none of the speech is decoded as text.
            def sample(cam: Source, left: float, right: float) -> VisualMoment | None:
                return sampler.snapshot(cam.path, (left - offsets[cam.name] + min(.2, (right - left) / 2))
                                        / scales.get(cam.name, 1.0))

            views = {cam.name: (future_main.pop(position) if cam.name == main and position in future_main
                                else sample(cam, t, limit)) for cam in available}
            main_choice = main if main in views else max(
                available, key=lambda c: views[c.name].quality if views[c.name] else 0
            ).name
            signal = views[main_choice]
            motion = signal.movement if signal else 0.
            confidence = signal.movement_confidence if signal else 0.
            visual_emphasis = motion >= .64 and confidence >= .55
            if on_motion:
                motion_trace.append({"time": t, "camera": main_choice, "score": motion,
                                     "confidence": confidence, "visual_emphasis": visual_emphasis})
            expressive = moment.emphasis >= .48 or visual_emphasis
            upcoming = None
            for future in range(position + 1, min(position + 3, len(points) - 1)):
                left, right = points[future:future + 2]
                if left - t > 4.0:
                    break
                upcoming_audio = moments[max(0, bisect_right(sample_times, left) - 1)] if moments else None
                primary = sources[main]
                if _source_available(primary, time_offsets, lengths, left, right, scales):
                    if future not in future_main:
                        future_main[future] = sample(primary, left, right)
                    frame = future_main[future]
                    upcoming_visual = frame and frame.movement >= .64 and frame.movement_confidence >= .55
                else:
                    upcoming_visual = False
                if (upcoming_audio and upcoming_audio.emphasis >= .48) or upcoming_visual:
                    upcoming = left
                    break
            prefer_main = expressive or upcoming is not None
            steady_for = steady_for + (limit - t) if moment.steady and not expressive else 0.

            candidates = [c for c in available if c.name != main_choice]
            def desirability(c: Source) -> float:
                shot = views[c.name]
                quality = shot.quality if shot else 0.0
                role_bonus = {"side": .22, "closeup": .12, "wide": .04, "main": 0}.get(roles[c.name], 0)
                recency = .24 if t - last_seen.get(c.name, -1000) < 18 else 0.0
                return quality + role_bonus - recency

            other = max(candidates, key=desirability).name if candidates else main_choice
            slides_active = False
            if slide_layout != "off" and project.slides and _source_available(project.slides, time_offsets, lengths, t, limit, scales):
                if t >= step and sampler.slide_changed(project.slides, t, t - step):
                    slide_until = t + 8.0
                slides_active = t < slide_until and not prefer_main

            target = main_choice
            target_reason = ("current_emphasis" if expressive else "upcoming_emphasis" if upcoming is not None
                             else "opening_main" if active is None else "main_default")
            if slides_active:
                target = project.slides.name
                target_reason = "slide_change"
            elif active and active != main_choice and active != (project.slides.name if project.slides else None):
                if prefer_main or t - start >= side_max:
                    target = main_choice
                    if not prefer_main:
                        target_reason = "alternate_dwell_limit"
                else:
                    target = active
            elif steady_for >= 8.0 and candidates and not prefer_main:
                target = other
                target_reason = "steady_alternate"

            if active is not None and not _source_available(sources[active], time_offsets, lengths, t, limit, scales):
                if not _source_available(sources[target], time_offsets, lengths, t, limit, scales):
                    target = main_choice
                target_reason = "coverage_fallback"
            if active is None:
                active, start, reason = target, t, target_reason
            elif target != active:
                if t - start < min_shot and _source_available(sources[active], time_offsets, lengths, t, limit, scales):
                    continue
                append(t)
                last_seen[active] = t
                start, active, reason = t, target, target_reason
            if not _source_available(sources[active], time_offsets, lengths, t, limit, scales):
                append(t)
                last_seen[active] = t
                start, active, reason = t, main_choice, "coverage_fallback"
            if on_cuts and start == t:
                chosen = views.get(active)
                cut_trace.append({
                    "time": t, "source": active, "reason": reason,
                    "available_cameras": [cam.name for cam in available],
                    "audio_emphasis": moment.emphasis,
                    "voice_periodicity": moment.confidence,
                    "main_motion": motion if signal else None,
                    "main_motion_confidence": confidence if signal else None,
                    "chosen_visual_quality": chosen.quality if chosen else None,
                    "upcoming_emphasis_at": upcoming,
                })

        append(end)
    if on_motion:
        on_motion(motion_trace)
    if on_cuts:
        on_cuts(cut_trace)
    validate_shots(shots, end)
    return EditPlan(end, str(project.audio), main, time_offsets, roles, shots, scales)
