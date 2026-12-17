"""Generate rights-clear media and verify it through the installed CLI."""
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import wave


SECONDS = 6
RATE = 16000
COLORS = ("red", "lime", "blue", "yellow", "magenta", "cyan")
RGB = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255))


def ffmpeg(*args: str) -> bytes:
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", *args])


def photo_finish(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "photo_finish.cli", *args],
                   stdout=subprocess.DEVNULL, check=True)


def audio_pcm(path: Path) -> bytes:
    return ffmpeg("-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                  "-c:a", "pcm_s16le", "-f", "s16le", "-")


def make_media(root: Path) -> tuple[Path, list[Path], Path]:
    lav = root / "lavalier.wav"
    with wave.open(str(lav), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        samples = []
        for frame in range(SECONDS * RATE):
            t = frame / RATE
            quiet = 1.2 <= t < 2.4 or 4.5 <= t < 5.1
            tone = math.sin(math.tau * 213 * t) + 0.3 * math.sin(math.tau * 517 * t)
            samples.append(int((0.001 if quiet else 0.31) * tone * 32767))
        stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    clips = []
    for i, color in enumerate((*COLORS, "white")):
        clip = root / f"source-{i}.mp4"
        # Different source frame rates and framing; the final clip is a narrow slide.
        size = "96x128" if i == len(COLORS) else ("128x96" if i % 2 else "160x90")
        ffmpeg("-f", "lavfi", "-i", f"color={color}:s={size}:r={12 + i}:d=7",
               "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(clip))
        clips.append(clip)
    return lav, clips[:-1], clips[-1]


def run_corpus(root: Path) -> dict:
    lav, clips, slide = make_media(root)
    source_paths = [lav, *clips, slide]
    source_hashes = [hashlib.sha256(path.read_bytes()).digest() for path in source_paths]
    scenarios = []
    reference = root / "audio-reference.m4a"
    ffmpeg("-i", str(lav), "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", str(reference))
    reference_audio = audio_pcm(reference)
    for count, with_slides in ((1, False), (3, False), (6, True)):
        name = f"{count}-cameras" + ("-slides" if with_slides else "")
        manifest = root / f"{name}.json"
        cameras = [dict(name=f"camera-{i}", path=str(clip), role="main" if i == 0 else "side",
                        offset_seconds=i / 12)
                   for i, clip in enumerate(clips[:count])]
        data = {"audio": str(lav), "cameras": cameras}
        if with_slides:
            data["slides"] = dict(name="slides", path=str(slide), offset_seconds=0)
        manifest.write_text(json.dumps(data), encoding="utf-8")
        plan_path = root / f"{name}-edit.json"
        photo_finish("plan", str(manifest), "-o", str(plan_path))
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        auto = plan["shots"]
        if (not auto or auto[0]["start"] != 0 or auto[-1]["end"] != plan["duration"]
                or any(not shot.get("reason") for shot in auto)
                or any(left["end"] != right["start"] for left, right in zip(auto, auto[1:]))):
            raise RuntimeError(f"{name}: automatic timeline is missing coverage or shot reasons")
        # The render gate exercises an edited plan; it does not grade automatic direction.
        slots = [(c["name"], c["role"], RGB[i]) for i, c in enumerate(cameras)]
        if with_slides:
            slots.append(("slides", "slides", (255, 255, 255)))
        frames = SECONDS * 24
        bounds = [round(i * frames / len(slots)) / 24 for i in range(len(slots) + 1)]
        plan["shots"] = [dict(start=bounds[i], end=bounds[i + 1], source=source, kind=kind)
                         for i, (source, kind, _) in enumerate(slots)]
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        out = root / f"{name}.mp4"
        started = time.monotonic()
        photo_finish("render", str(manifest), "--from-plan", str(plan_path), "-o", str(out),
                     "--width", "160", "--height", "90", "--fps", "24", "--no-clean-audio")
        elapsed = time.monotonic() - started

        decoded = audio_pcm(out)
        if abs(len(decoded) // 2 - RATE * SECONDS) > 1024:
            raise RuntimeError(f"{name}: lost audio samples beyond one AAC frame")
        if decoded != reference_audio:
            raise RuntimeError(f"{name}: decoded microphone samples differ from independent full-length AAC encode")
        for i, (_, kind, expected) in enumerate(slots):
            midpoint = (bounds[i] + bounds[i + 1]) / 2
            pixel = ffmpeg("-ss", str(midpoint), "-i", str(out), "-frames:v", "1",
                           "-vf", "crop=2:2:78:44,scale=1:1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "-")
            if len(pixel) != 3 or any(abs(a - b) > 18 for a, b in zip(pixel, expected)):
                raise RuntimeError(f"{name}: unexpected {kind} output frame {i + 1}: {list(pixel)}")
            if kind == "slides":
                edge = ffmpeg("-ss", str(midpoint), "-i", str(out), "-frames:v", "1",
                              "-vf", "crop=2:2:2:44,scale=1:1", "-pix_fmt", "rgb24",
                              "-f", "rawvideo", "-")
                if len(edge) != 3 or max(edge) > 18:
                    raise RuntimeError("A narrow slide was cropped instead of letterboxed")
        scenarios.append(dict(name=name, verified_cut_frames=len(slots),
                              decoded_samples=len(decoded) // 2, render_seconds=round(elapsed, 3)))

    if source_hashes != [hashlib.sha256(path.read_bytes()).digest() for path in source_paths]:
        raise RuntimeError("Input files changed")
    return {"fixture": "synthetic", "identical_decoded_lavalier": True,
            "verified_unmodified_sources": True, "scenarios": scenarios}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="photo-finish-corpus-") as directory:
        print(json.dumps(run_corpus(Path(directory)), indent=2))
