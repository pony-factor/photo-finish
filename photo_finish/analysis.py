"""Transcript-free prosody and visual-composition measurements.

OpenCV's bundled face detector is a modest local baseline, not a guarantee
of recognizing every profile. Users can override incorrectly inferred roles.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from math import isfinite
import cv2
import numpy as np

from .project import Source


@dataclass(frozen=True)
class AudioMoment:
    time: float
    loudness: float
    pitch_hz: float
    emphasis: float
    steady: bool
    pause: bool
    confidence: float = 0.0
    voiced_fraction: float = 0.0
    pitch_range_semitones: float = 0.0
    intensity_range_db: float = 0.0
    pulse_rate: float = 0.0
    release: float = 0.0


def _voice_frames(samples: np.ndarray, rate: int, hop: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Measure 45 ms frames in bounded batches; retain measurements, not PCM."""
    width = round(rate * .045)
    lo, hi = max(2, round(rate / 450)), round(rate / 65)
    nfft = 1 << (2 * width - 1).bit_length()
    lags = np.arange(lo, hi + 1)
    starts = np.arange(0, samples.size, hop)
    levels = np.empty(starts.size)
    pitches = np.zeros(starts.size)
    periodicity = np.zeros(starts.size)
    padded = np.pad(samples, (0, width - 1))
    for begin in range(0, starts.size, 512):
        end = min(begin + 512, starts.size)
        offsets = starts[begin:end]
        frames = padded[offsets[:, None] + np.arange(width)].astype(np.float64)
        frames -= frames.mean(axis=1, keepdims=True)
        levels[begin:end] = np.sqrt(np.mean(frames ** 2, axis=1))
        spectrum = np.fft.rfft(frames, n=nfft)
        corr = np.fft.irfft(abs(spectrum) ** 2, n=nfft)[:, lags]
        power = np.pad(np.cumsum(frames ** 2, axis=1), ((0, 0), (1, 0)))
        denom = np.sqrt(power[:, width - lags] * (power[:, -1:] - power[:, lags]))
        corr = np.clip(corr / np.maximum(denom, 1e-16), -1, 1)
        peaks = np.zeros(corr.shape, dtype=bool)
        peaks[:, 1:-1] = (corr[:, 1:-1] > corr[:, :-2]) & (corr[:, 1:-1] >= corr[:, 2:])
        values = np.where(peaks, corr, 0)
        best = values.max(axis=1)
        found = best >= .55
        idx = np.argmax(peaks & (values >= np.maximum(.55, best[:, None] * .88)), axis=1)
        periodicity[begin:end] = np.where(found, corr[np.arange(end - begin), idx], 0)
        pitches[begin:end] = np.where(found, rate / lags[idx], 0)
    return levels, pitches, periodicity


def analyze_voice(samples: np.ndarray, *, rate: int = 8000, step: float = 2.0) -> list[AudioMoment]:
    """Summarize the lavalier on its original clock without recognizing words."""
    if not isfinite(step) or rate < 1000 or step < .02:
        raise ValueError("Prosody requires at least 1000 Hz and a 20 ms step")
    if samples.ndim != 1 or not samples.size or not np.all(np.isfinite(samples)):
        raise ValueError("Microphone audio has no usable mono samples")
    hop = max(1, round(rate * .02))
    levels, pitches, confidence = _voice_frames(samples, rate, hop)
    times = np.arange(levels.size) * hop / rate
    db = 20 * np.log10(np.maximum(levels, 1e-8))
    voiced = (pitches > 0) & (db > -110)
    floor = float(np.percentile(db, 15))
    quiet_threshold = max(-105., floor + 3)
    # An entirely voiced passage does not provide a room-noise sample.
    if np.any(voiced):
        quiet_threshold = min(quiet_threshold, float(np.percentile(db[voiced], 15)) - 6)
    # Energy envelope peaks are only a rhythm proxy, not syllable or word counts.
    smooth = np.convolve(np.pad(db, (2, 2), mode="edge"), np.ones(5) / 5, mode="valid")
    pulse_times = []
    radius = max(1, round(.13 * rate / hop))
    for index in np.flatnonzero((smooth[1:-1] > smooth[:-2]) & (smooth[1:-1] >= smooth[2:])) + 1:
        region = slice(max(0, index - radius), min(db.size, index + radius + 1))
        if (np.any(voiced[region]) and smooth[index] >= max(smooth[region])
                and smooth[index] - min(smooth[region]) >= 4):
            pulse_times.append(times[index])
    pulses = np.asarray(pulse_times)
    moments: list[AudioMoment] = []
    previous: float | None = None
    for i in range(max(1, int(np.ceil((samples.size / rate) / step)))):
        start, stop = i * step, min((i + 1) * step, samples.size / rate)
        first, last = np.searchsorted(times, (start, stop))
        first = min(first, times.size - 1)
        last = max(first + 1, last)
        region = slice(first, last)
        local = slice(*np.searchsorted(times, (max(0., start - 10), stop + 10)))
        mask = voiced[region]
        local_voiced = db[local][voiced[local]]
        ref = float(np.median(local_voiced)) if local_voiced.size else floor
        absolute = db[region]
        tones = pitches[region][mask]
        vocal_db = absolute[mask]
        fraction = float(np.mean(mask)) if mask.size else 0.
        intensity = float(np.percentile(vocal_db, 90) - np.percentile(vocal_db, 10)) if tones.size else 0.
        pitch_range = float(12 * np.log2(np.percentile(tones, 90) / np.percentile(tones, 10))) if tones.size else 0.
        peak = float(np.percentile(vocal_db, 90)) if tones.size else None
        rise = max(0., peak - ref) if peak is not None else 0.
        score = min(1., .60 * min(1., rise / 12) +
                    .25 * min(1., pitch_range / 7) + .15 * min(1., intensity / 12))
        score *= min(1., fraction / .15)
        release = min(1., max(0., previous - (peak if peak is not None else quiet_threshold)) / 18) if previous is not None else 0.
        pause = fraction < .06 and np.percentile(absolute, 80) <= quiet_threshold
        pulse_start, pulse_stop = np.searchsorted(pulses, (start, stop))
        moments.append(AudioMoment(
            start, float(np.sqrt(np.mean(levels[region] ** 2))),
            float(np.median(tones)) if tones.size else 0., score,
            fraction >= .25 and score < .32 and pitch_range < 2., bool(pause),
            float(np.mean(confidence[region][mask])) if tones.size else 0., fraction,
            pitch_range, intensity, float((pulse_stop - pulse_start) / (stop - start)),
            release))
        previous = peak
    return moments


@dataclass(frozen=True)
class VisualMoment:
    face_visible: bool
    face_fraction: float
    center_score: float
    sharpness: float
    movement: float
    brightness: float
    view: str = "unknown"
    movement_confidence: float = 0.0
    safe_face_x: float | None = None

    @property
    def quality(self) -> float:
        return (.32 * self.sharpness + .27 * self.center_score
                + .26 * float(self.face_visible) + .15 * self.brightness)


def presenter_motion(before: np.ndarray, after: np.ndarray,
                     face: tuple[int, int, int, int]) -> tuple[float, float]:
    """Estimate localized upper-body movement after compensating camera motion.

    This is a geometric signal, not a hand or pose classifier. Return no
    evidence if the frame is tightly cropped or tracking cannot separate the
    presenter region from a stable background.
    """
    height, width = before.shape
    x, y, fw, fh = face
    left = max(0, x - fw)
    right = min(width, x + 2 * fw)
    top = max(0, y - fh // 3)
    bottom = min(height, y + 4 * fh)
    if bottom - y < 2 * fh or right - left < 2 * fw:
        return 0., 0.
    foreground = np.zeros(before.shape, dtype=np.uint8)
    foreground[top:bottom, left:right] = 255
    # Leave a buffer so points close to the presenter do not calibrate the camera.
    background = 255 - cv2.dilate(foreground, np.ones((21, 21), dtype=np.uint8))

    def tracks(mask: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
        first = cv2.goodFeaturesToTrack(before, count, .012, 5, mask=mask)
        if first is None:
            return np.empty((0, 2)), np.empty((0, 2))
        last, forward, _ = cv2.calcOpticalFlowPyrLK(before, after, first, None)
        if last is None:
            return np.empty((0, 2)), np.empty((0, 2))
        back, backward, _ = cv2.calcOpticalFlowPyrLK(after, before, last, None)
        if back is None:
            return np.empty((0, 2)), np.empty((0, 2))
        valid = ((forward[:, 0] == 1) & (backward[:, 0] == 1)
                 & (np.linalg.norm(first[:, 0] - back[:, 0], axis=1) < 1.4))
        return first[valid, 0], last[valid, 0]

    bg0, bg1 = tracks(background, 100)
    if len(bg0) < 12:
        return 0., 0.
    transform, inliers = cv2.estimateAffinePartial2D(
        bg0, bg1, method=cv2.RANSAC, ransacReprojThreshold=2.)
    if transform is None or inliers is None:
        return 0., 0.
    stable = bg0[inliers[:, 0] == 1]
    if len(stable) < 12 or len(stable) < .6 * len(bg0):
        return 0., 0.
    # One small stationary patch is not enough to estimate global camera motion.
    spans = np.ptp(stable, axis=0)
    if spans[0] < width * .35 or spans[1] < height * .35:
        return 0., 0.
    subject0, subject1 = tracks(foreground, 80)
    if len(subject0) < 8:
        return 0., 0.
    predicted = cv2.transform(subject0[None, :, :], transform)[0]
    residual = np.linalg.norm(subject1 - predicted, axis=1)
    threshold = max(2., fw * .06)
    support = float(np.mean(residual > threshold))
    if np.count_nonzero(residual > threshold) < 5 or support < .14:
        return 0., float(min(1., len(subject0) / 24, len(stable) / 30))
    magnitude = float(np.percentile(residual, 90)) / fw
    score = min(1., magnitude / .24) * min(1., support / .25)
    confidence = min(1., len(subject0) / 24, len(stable) / 30,
                     len(stable) / len(bg0) / .8)
    return score, float(confidence)


class VisualSampler:
    """Seek sparse frames from local video; close handles after planning."""
    def __init__(self):
        self._captures: dict[Path, cv2.VideoCapture] = {}
        self._face = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        self._profile = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
        if self._face.empty():
            raise RuntimeError("OpenCV's bundled face classifier was not found")

    def close(self) -> None:
        for capture in self._captures.values():
            capture.release()
        self._captures.clear()

    def __enter__(self) -> "VisualSampler":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def frame(self, path: Path, second: float) -> np.ndarray | None:
        if second < 0:
            return None
        if path not in self._captures:
            self._captures[path] = cv2.VideoCapture(str(path))
        capture = self._captures[path]
        if not capture.isOpened():
            return None
        capture.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
        ok, frame = capture.read()
        if not ok:
            return None
        h, w = frame.shape[:2]
        if max(w, h) > 640:
            scale = 640 / max(w, h)
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)))
        return frame

    def snapshot(self, path: Path, second: float) -> VisualMoment | None:
        image = self.frame(path, second)
        if image is None:
            return None
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        faces = self._face.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4,
                                            minSize=(22, 22))
        face = max(faces, key=lambda f: f[2] * f[3]) if len(faces) else None
        view = "front" if face is not None else "unknown"
        h, w = gray.shape
        if face is None and not self._profile.empty():
            for mirror in (False, True):
                probe = cv2.flip(gray, 1) if mirror else gray
                profiles = self._profile.detectMultiScale(
                    probe, scaleFactor=1.15, minNeighbors=4, minSize=(22, 22))
                if len(profiles):
                    x, y, width, height = max(profiles, key=lambda rect: rect[2] * rect[3])
                    found = (w - x - width if mirror else x, y, width, height)
                    if face is None or width * height > face[2] * face[3]:
                        face = found
                        view = "profile"
        face_fraction = 0.0
        centered = .35
        safe_face_x = None
        if face is not None:
            x, y, fw, fh = face
            face_fraction = float(fw * fh / (w * h))
            cx, cy = (x + fw / 2) / w, (y + fh / 2) / h
            centered = max(0.0, 1 - abs(cx - .5) * 1.65 - abs(cy - .45) * .7)
            if (.30 <= cx <= .70 and .17 <= cy <= .61 and face_fraction <= .12
                    and 1.60 <= w / h <= 1.95):
                safe_face_x = cx
        sharpness = min(1.0, float(cv2.Laplacian(gray, cv2.CV_64F).var()) / 150)
        brightness = min(1.0, float(np.mean(gray)) / 90)
        movement = confidence = 0.
        if face is not None and second >= .15:
            previous = self.frame(path, max(0, second - .5))
            if previous is not None and previous.shape == image.shape:
                movement, confidence = presenter_motion(
                    cv2.cvtColor(previous, cv2.COLOR_BGR2GRAY), gray, tuple(map(int, face)))
        return VisualMoment(face is not None, face_fraction, centered,
                            sharpness, movement, brightness, view, confidence, safe_face_x)

    def slide_changed(self, slide: Source, current: float, previous: float) -> bool:
        offset = slide.offset_seconds or 0.0
        a = self.frame(slide.path, previous - offset)
        b = self.frame(slide.path, current - offset)
        if a is None or b is None or a.shape != b.shape:
            return False
        return float(np.mean(cv2.absdiff(a, b))) / 255 > .085


class NoCameraVision(VisualSampler):
    """Skip camera models and frame sampling; retain local slide-change checks."""
    def __init__(self):
        self._captures = {}

    def snapshot(self, path: Path, second: float) -> VisualMoment | None:
        return None


def choose_main(cameras: tuple[Source, ...],
                snapshots: dict[str, list[VisualMoment]]) -> str:
    """Prefer explicit main role, then consistent frontal framing and clarity."""
    explicit = [cam.name for cam in cameras if cam.role == "main"]
    if len(explicit) > 1:
        raise ValueError("Only one camera should be marked as main")
    if explicit:
        return explicit[0]
    def score(cam: Source) -> float:
        frames = snapshots.get(cam.name, [])
        if not frames:
            return -1.0
        return sum((.5 * f.quality + .35 * float(f.view == "front")
                    + .15 * (1 - min(1.0, abs(f.face_fraction - .06) / .10)))
                   for f in frames) / len(frames)
    automatic = [cam for cam in cameras if cam.role == "auto"]
    candidates = automatic or list(cameras)
    return max(candidates, key=score).name
