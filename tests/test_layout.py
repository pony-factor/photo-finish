"""Decode composed frames through the CLI, not just the generated filter string."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from photo_finish.analysis import AudioMoment, NoCameraVision
from photo_finish.director import EditPlan, Shot, make_plan
from photo_finish.project import load_project


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", *args])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class SlideLayoutTest(unittest.TestCase):
    def test_actual_compositions_and_continuous_sound(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            cam, slides, audio = (root / f for f in ("cam.mp4", "slides.mp4", "mic.wav"))
            for file, color, size in ((cam, "red", "64x48"), (slides, "blue", "40x80")):
                ffmpeg("-f", "lavfi", "-i", f"color={color}:size={size}:rate=10:duration=2",
                       "-c:v", "libx264", str(file))
            ffmpeg("-f", "lavfi", "-i", "sine=sample_rate=16000:duration=2", str(audio))
            manifest = root / "project.json"
            data = {"audio": audio.name, "cameras": [{"name": "front", "path": cam.name,
                     "offset_seconds": 0}], "slides": {"path": slides.name}}
            manifest.write_text(json.dumps(data))
            originals = {f: hashlib.sha256(f.read_bytes()).digest() for f in (cam, slides, audio)}
            saved = root / "plan.json"
            sounds = []
            for mode, x in (("pip", 111), ("split", 108)):
                plan = EditPlan(2, str(audio), "front", {"front": 0, "slides": 0},
                                {"front": "main"}, [Shot(0, 2, "slides", "slides",
                                                         slide_layout=mode, presenter_source="front")])
                plan.save(saved)
                output = root / f"{mode}.mp4"
                subprocess.run([sys.executable, "-m", "photo_finish.cli", "render", str(manifest),
                                "--from-plan", str(saved), "-o", str(output), "--width", "128",
                                "--height", "96", "--fps", "10", "--no-clean-audio"],
                               check=True, capture_output=True)
                frame = ffmpeg("-i", str(output), "-frames:v", "1", "-f", "rawvideo",
                               "-pix_fmt", "rgb24", "pipe:1")

                def pixel(px, py):
                    offset = (py * 128 + px) * 3
                    return frame[offset:offset + 3]

                self.assertGreater(pixel(64 if mode == "pip" else 42, 48)[2], 230)
                self.assertGreater(pixel(x, 82 if mode == "pip" else 48)[0], 230)
                self.assertEqual(pixel(2, 2), bytes(3))
                sounds.append(ffmpeg("-i", str(output), "-map", "0:a:0", "-f", "s16le", "pipe:1"))
            self.assertEqual(sounds[0], sounds[1])
            self.assertGreaterEqual(len(sounds[0]), 64000)
            for source, digest in originals.items():
                self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), digest)

            class KnownSlideChange(NoCameraVision):
                def slide_changed(self, slide, current, previous):
                    return current == 0.5

            moments = [AudioMoment(t, 0, 0, 0, True, False) for t in (0., .5, 1., 1.5)]
            project = load_project(manifest)
            with patch("photo_finish.director.analyze_voice", return_value=moments):
                for mode in ("full", "pip", "split", "off"):
                    draft = make_plan(project, {"front": 0}, step=.5, min_shot=.5,
                                      slide_layout=mode, vision_factory=KnownSlideChange)
                    inserts = [shot for shot in draft.shots if shot.kind == "slides"]
                    if mode == "off":
                        self.assertEqual(inserts, [])
                    else:
                        self.assertEqual(len(inserts), 1)
                        self.assertEqual(inserts[0].start, .5)
                        self.assertEqual(inserts[0].slide_layout, None if mode == "full" else mode)

            data["cameras"][0]["unavailable"] = [[0, 1]]
            manifest.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "presenter video does not cover"):
                plan.validate_project(load_project(manifest))
