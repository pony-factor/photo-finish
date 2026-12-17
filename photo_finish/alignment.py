"""Match bounded scratch-audio windows without speech recognition or text."""
from dataclasses import dataclass
from statistics import median
from typing import Callable

import numpy as np


HOP = 0.02
WINDOW_SECONDS = 24
MIN_WINDOW_SECONDS = 8


@dataclass(frozen=True)
class Match:
    camera: float
    master: float
    confidence: float


@dataclass(frozen=True)
class Alignment:
    offset: float
    scale: float
    confidence: float | None
    windows: int
    warning: str | None = None

    @property
    def drift_ms_per_hour(self) -> float:
        return (self.scale - 1) * 3_600_000


def feature(samples: np.ndarray, rate: int) -> np.ndarray:
    """First difference of compressed RMS; constant or quiet noise scores low."""
    width = round(rate * HOP)
    size = len(samples) // width
    values = samples[:size * width].reshape(size, width).astype(np.float64)
    energy = np.log1p(50 * np.sqrt(np.mean(values * values, axis=1)))
    return np.diff(energy, prepend=energy[:1])


def match_window(camera: np.ndarray, master: np.ndarray, camera_start: float,
                 master_start: float) -> Match | None:
    n = len(camera)
    if n < MIN_WINDOW_SECONDS / HOP or len(master) < n:
        return None
    needle = camera - camera.mean()
    norm = np.linalg.norm(needle)
    if norm < 0.05:
        return None
    sums = np.r_[0., np.cumsum(master)]
    squares = np.r_[0., np.cumsum(master**2)]
    totals = sums[n:] - sums[:-n]
    variance = np.maximum(0., squares[n:] - squares[:-n] - totals**2 / n)
    scores = np.correlate(master, needle, mode="valid") / np.maximum(1e-9, np.sqrt(variance) * norm)
    best = int(np.argmax(scores))
    score = float(scores[best])
    exclude = round(0.4 / HOP)
    runners = np.r_[scores[:max(0, best - exclude)], scores[best + exclude + 1:]]
    margin = score - float(np.max(runners)) if len(runners) else score
    if score < 0.32 or margin < 0.06:
        return None
    # Ignore the within-window clock error: anchor at the center of each match.
    center = (n - 1) * HOP / 2
    return Match(camera_start + center, master_start + best * HOP + center, min(1., score))


def fit_alignment(matches: list[Match]) -> Alignment:
    if not matches:
        raise ValueError("No reliable scratch-audio match; supply an explicit offset_seconds cue")
    ordered = sorted(matches, key=lambda value: value.camera)
    span = ordered[-1].camera - ordered[0].camera
    certainty = median(x.confidence for x in ordered)
    shifts = [x.master - x.camera for x in ordered]
    if len(ordered) < 3 or span < 120:
        if max(shifts) - min(shifts) > 0.12:
            raise ValueError("Scratch-audio matches disagree; check interruptions or supply manual cues")
        return Alignment(median(shifts), 1.0, certainty, len(ordered),
                         "Too little separated audio to measure clock drift; using offset only.")
    slopes = [(b.master - a.master) / (b.camera - a.camera)
              for i, a in enumerate(ordered) for b in ordered[i+1:] if b.camera - a.camera >= 45]
    scale = median(slopes)
    offset = median(x.master - scale * x.camera for x in ordered)
    if (not 0.995 <= scale <= 1.005
            or any(abs(x.master - offset - scale * x.camera) > 0.10 for x in ordered)):
        raise ValueError("Scratch-audio matches do not fit a continuous clock; check interruptions or supply manual cues")
    return Alignment(offset, scale, certainty, len(ordered))


def measure_alignment(read_camera: Callable[[float, float], np.ndarray],
                      read_master: Callable[[float, float], np.ndarray],
                      camera_length: float, master_length: float, rate: int,
                      max_lag_seconds: float) -> Alignment:
    if not np.isfinite(max_lag_seconds) or not 0 <= max_lag_seconds <= 300:
        raise ValueError("max_lag_seconds must be between zero and 300")
    latest = max(0., camera_length - WINDOW_SECONDS)
    # Whole-hop seeks avoid introducing phase jitter between independently decoded windows.
    starts = sorted({round(float(x) / HOP) * HOP for x in np.linspace(0., latest, 7)})
    result = []
    for start in starts:
        # Allow small look-around for the relative clock drift after the initial offset.
        margin = max_lag_seconds + 0.005 * start
        search_start = max(0., round((start - margin) / HOP) * HOP)
        search_end = min(master_length, start + WINDOW_SECONDS + margin)
        # Trim both windows to the possible common interval at recording edges.
        camera_start = start
        camera_stop = min(start + WINDOW_SECONDS, camera_length)
        if search_end - search_start < camera_stop - camera_start or camera_stop <= camera_start:
            continue
        camera = feature(read_camera(camera_start, camera_stop - camera_start), rate)
        master = feature(read_master(search_start, search_end - search_start), rate)
        match = match_window(camera, master, camera_start, search_start)
        if match:
            result.append(match)
    return fit_alignment(result)
