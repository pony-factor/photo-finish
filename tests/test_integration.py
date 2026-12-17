"""End-to-end FFmpeg smoke test using synthetic data, not a speech transcript."""
import json
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from photo_finish.project import duration, load_project
from photo_finish.director import make_plan, validate_shots
from photo_finish.render import render
from photo_finish.sync import synchronize


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class IntegrationTests(unittest.TestCase):
    def test_synthetic_two_angle_lavalier_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            microphone = directory / "lav.wav"
            camera = directory / "front.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=240:sample_rate=16000:duration=10",
                "-c:a", "pcm_s16le", str(microphone),
            ], check=True, capture_output=True)
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12:duration=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(camera),
            ], check=True, capture_output=True)
            manifest = directory / "project.json"
            manifest.write_text(json.dumps({
                "audio": "lav.wav",
                "cameras": [
                    {"name": "front", "path": "front.mp4",
                     "role": "main", "offset_seconds": 0},
                    {"name": "alternate", "path": "front.mp4",
                     "role": "side", "offset_seconds": 0},
                ]
            }))
            cli_plan = directory / "cli-plan.json"
            result = subprocess.run([
                sys.executable, "-m", "photo_finish.cli", "plan", str(manifest),
                "--explain-prosody", "--explain-motion", "--explain-cuts", "-o", str(cli_plan),
            ], check=True, capture_output=True, text=True)
            report = next(json.loads(line) for line in result.stderr.splitlines()
                          if line.startswith('{"prosody":'))
            moments = report["prosody"]
            self.assertEqual([row["time"] for row in moments], [0, 2, 4, 6, 8])
            self.assertAlmostEqual(moments[2]["pitch_hz"], 240, delta=8)
            self.assertGreater(moments[2]["confidence"], .9)
            motion = next(json.loads(line)["motion"] for line in result.stderr.splitlines()
                          if line.startswith('{"motion":'))
            self.assertEqual([row["time"] for row in motion], [0, 2, 4, 6, 8])
            self.assertTrue(all(not row["visual_emphasis"] for row in motion))
            decision = next(json.loads(line) for line in result.stderr.splitlines()
                            if line.startswith('{"vision":'))
            shot_data = json.loads(cli_plan.read_text())["shots"]
            self.assertEqual(decision["vision"], "opencv")
            self.assertEqual([(r["time"], r["source"], r["reason"]) for r in decision["cuts"]],
                             [(s["start"], s["source"], s["reason"]) for s in shot_data])
            off_plan = directory / "off-plan.json"
            off_args = [sys.executable, "-m", "photo_finish.cli", "plan", str(manifest),
                        "--vision", "off", "--explain-cuts", "-o", str(off_plan)]
            off = subprocess.run(off_args, check=True, capture_output=True, text=True)
            no_vision = next(json.loads(line) for line in off.stderr.splitlines()
                             if line.startswith('{"vision":'))
            self.assertEqual(no_vision["vision"], "off")
            self.assertTrue(all(r["main_motion"] is None and r["chosen_visual_quality"] is None
                                for r in no_vision["cuts"]))
            first_off = off_plan.read_text()
            subprocess.run(off_args, check=True, capture_output=True, text=True)
            self.assertEqual(off_plan.read_text(), first_off)
            self.assertTrue(cli_plan.is_file())
            project = load_project(manifest)
            offsets = synchronize(project)
            self.assertEqual(offsets, {"front": 0., "alternate": 0.})
            plan = make_plan(project, offsets)
            validate_shots(plan.shots, plan.duration)
            self.assertEqual(plan.main_camera, "front")
            self.assertEqual(plan.shots[0].start, 0)
            self.assertAlmostEqual(plan.shots[-1].end, 10., delta=.1)
            path = directory / "edited.mp4"
            render(project, plan, path, width=320, height=180,
                   fps=12, clean_audio=False)
            self.assertTrue(path.is_file())
            self.assertAlmostEqual(duration(path), duration(microphone), delta=.25)


if __name__ == "__main__":
    unittest.main()
