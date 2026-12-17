import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from photo_finish.cli import main
from photo_finish.director import make_plan
from photo_finish.project import load_project


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class PreflightTests(unittest.TestCase):
    def test_seven_inputs_report_metadata_and_switch_at_staggered_boundaries(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            help_text = subprocess.check_output(["ffmpeg", "-hide_banner", "-h", "full"], text=True)
            rotate = (["-display_rotation:v:0", "90", "-i", "wide.mp4", "-c", "copy"]
                      if "-display_rotation" in help_text else
                      ["-i", "wide.mp4", "-c", "copy", "-metadata:s:v:0", "rotate=90"])
            commands = [
                ["-f", "lavfi", "-i", "sine=frequency=220:duration=5", "lav.wav"],
                ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12:duration=5",
                 "-vf", "setsar=4/3,select=not(eq(mod(n\\,3)\\,0))", "-fps_mode", "vfr", "wide.mp4"],
                [*rotate, "rotated.mp4"],
            ]
            for args in commands:
                subprocess.run(["ffmpeg", "-v", "error", *args], cwd=d, check=True)
            content = {"audio": "lav.wav", "cameras": [
                {"name": "front", "path": "wide.mp4", "role": "main", "offset_seconds": 0,
                 "unavailable": [[1.25, 3.5]]},
                *[{"name": f"side-{i}", "path": "rotated.mp4", "offset_seconds": 1.25}
                  for i in range(6)],
            ]}
            manifest = d / "project.json"
            manifest.write_text(json.dumps(content))
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["inspect", str(manifest), "--json"]), 0)
            report = json.loads(stdout.getvalue())
            self.assertEqual(len(report["sources"]), 7)
            self.assertEqual(abs(int(report["sources"][1]["rotation_degrees"])), 90)
            self.assertEqual(report["sources"][0]["sample_aspect_ratio"], "4:3")
            self.assertNotEqual(report["sources"][0]["avg_frame_rate"], report["sources"][0]["r_frame_rate"])
            self.assertEqual(report["uncovered_by_aligned_cameras"], [])
            project = load_project(manifest)
            offsets = {s.name: s.offset_seconds for s in project.cameras}
            plan = make_plan(project, offsets)
            plan.validate_project(project)
            self.assertEqual(plan.shots[0].end, 1.25)
            self.assertNotEqual(plan.shots[1].source, "front")

            content["cameras"][1:] = [{"name": "later", "path": "wide.mp4", "offset_seconds": 2}]
            manifest.write_text(json.dumps(content))
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["inspect", str(manifest), "--json"]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["uncovered_by_aligned_cameras"], [[1.25, 2]])

    def test_missing_camera_video_is_reported_as_preflight_error(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=220:duration=1", str(d / "lav.wav")], check=True)
            manifest = d / "project.json"
            manifest.write_text(json.dumps({"audio": "lav.wav", "cameras": [{"path": "lav.wav"}]}))
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(main(["inspect", str(manifest)]), 1)
            self.assertIn("no usable video stream", stderr.getvalue())
