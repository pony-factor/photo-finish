"""Import an explicitly timed PDF deck as a silent, local slide recording."""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory


def _run(*args: str) -> str:
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True,
                              env={**os.environ, "LC_ALL": "C"}).stdout
    except FileNotFoundError as exc:
        raise RuntimeError(f"Install Poppler and FFmpeg; {args[0]} is not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{args[0]} could not import the deck: {exc.stderr.strip()}") from exc


def _frame(seconds: object, fps: int) -> int:
    if type(seconds) not in (int, float):
        raise ValueError("Slide timestamps must be finite numbers in seconds")
    try:
        time = Fraction(str(seconds))
    except ValueError as exc:
        raise ValueError("Slide timestamps must be finite numbers in seconds") from exc
    if time < 0:
        raise ValueError("Slide timestamps cannot be negative")
    return round(time * fps)


def import_pdf(pdf: Path, timing: Path, output: Path, *,
               width: int = 1920, height: int = 1080, fps: int = 30) -> dict:
    """Render selected pages and return their actual frame ranges and origin."""
    pdf, timing, output = (p.expanduser().resolve() for p in (pdf, timing, output))
    if pdf.suffix.lower() != ".pdf" or output.suffix.lower() != ".mp4":
        raise ValueError("Slide import requires a PDF input and an MP4 output")
    if output.exists():
        raise FileExistsError(f"Slide output already exists: {output}")
    if not (2 <= width <= 3840 and 2 <= height <= 3840 and width % 2 == height % 2 == 0
            and 1 <= fps <= 60):
        raise ValueError("Width and height must be even, 2–3840 pixels, and fps must be 1–60")

    schedule = json.loads(timing.read_text(encoding="utf-8"))
    if not isinstance(schedule, dict) or not isinstance(schedule.get("slides"), list) or not schedule["slides"]:
        raise ValueError("Timing needs a nonempty slides array and duration_seconds")
    total = _frame(schedule.get("duration_seconds"), fps)
    changes = []
    for item in schedule["slides"]:
        if not isinstance(item, dict) or type(item.get("page")) is not int or item["page"] < 1:
            raise ValueError("Each slide must specify a positive, one-based PDF page")
        start = _frame(item.get("at_seconds"), fps)
        if (not changes and start != 0) or (changes and start <= changes[-1][0]) or start >= total:
            raise ValueError("Slides must start at zero and have increasing frame positions before the end")
        changes.append((start, item["page"]))

    with TemporaryDirectory(prefix=".photo-finish-slides-", dir=output.parent) as directory:
        work = Path(directory)
        snapshot = work / "deck.pdf"
        with pdf.open("rb") as source, snapshot.open("wb") as target:
            digest = hashlib.sha256()
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                target.write(chunk)
        # Use a fixed locale for the Page count label, without changing the caller's locale.
        info = _run("pdfinfo", str(snapshot))
        count = re.search(r"^Pages:\s*(\d+)\s*$", info, re.MULTILINE)
        if not count or any(page > int(count[1]) for _, page in changes):
            raise ValueError("Slide timing references a page outside the PDF")

        ranges = []
        rendered_pages = set()
        segments = []
        for index, ((start, page), (end, _)) in enumerate(zip(changes, changes[1:] + [(total, 0)])):
            prefix = work / f"page-{page}"
            if page not in rendered_pages:
                _run("pdftoppm", "-f", str(page), "-l", str(page), "-singlefile",
                     "-scale-to", str(max(width, height)), "-png", str(snapshot), str(prefix))
                rendered_pages.add(page)
            segment = f"segment-{index}.mp4"
            _run("ffmpeg", "-v", "error", "-loop", "1", "-framerate", str(fps),
                 "-i", str(prefix.with_suffix(".png")), "-frames:v", str(end - start),
                 "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1",
                 "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-video_track_timescale", str(fps * 1000), str(work / segment))
            segments.append(f"file '{segment}'\n")
            ranges.append({"page": page, "start_frame": start, "end_frame": end})
        playlist = work / "segments.txt"
        playlist.write_text("".join(segments), encoding="utf-8")
        ready = work / "slides.mp4"
        _run("ffmpeg", "-v", "error", "-f", "concat", "-safe", "1", "-i", str(playlist),
             "-c", "copy", "-movflags", "+faststart", str(ready))
        # Publish only complete output, and never replace a file created concurrently.
        output.hardlink_to(ready)

    return {"version": 1, "pdf": str(pdf), "sha256": digest.hexdigest(),
            "video": str(output), "fps": fps, "width": width, "height": height,
            "frames": total, "slides": ranges}
