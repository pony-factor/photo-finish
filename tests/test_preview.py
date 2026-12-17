"""Source stills use the same timeline-to-camera clock conversion as rendering."""
from pathlib import Path
import shutil
import subprocess

import cv2
import numpy as np
import pytest

from photo_finish.director import EditPlan, Shot
from photo_finish.preview import preview_cut
from photo_finish.project import Project, Source


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg required")
def test_preview_uses_synchronized_source_and_decodes_real_picture(tmp_path: Path):
    footage = tmp_path / "side camera.mp4"
    audio = tmp_path / "lav.wav"
    # Distinct source intervals detect the wrong seek; this test needs no
    # microphone file because preview must not touch the audio stream.
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=red:s=160x90:r=12:d=1",
                    "-f", "lavfi", "-i", "color=blue:s=160x90:r=12:d=2",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
                    "-c:v", "libx264", str(footage)], check=True)
    shot = Shot(2.4, 3, "cam", "side")
    plan = EditPlan(3, str(audio), "cam", {"cam": 1.5}, {"cam": "side"}, [shot],
                    {"cam": 1.004})
    # Source position < 1 s is red; seeking to timeline 2.4 s would show blue.
    project = Project(audio, (Source("cam", footage),))
    still = preview_cut(project, plan, 0)
    assert still.source == footage.name
    assert still.timeline_seconds == 2.4
    assert still.source_seconds == pytest.approx((2.4 - 1.5) / 1.004)
    image = cv2.imdecode(np.frombuffer(still.image, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == (270, 480, 3)
    blue, green, red = image[135, 240]
    assert red > 200 and blue < 35 and green < 35
    assert not audio.exists()
