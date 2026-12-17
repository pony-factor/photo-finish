import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from photo_finish.cli import main
from photo_finish.director import EditPlan, Shot, make_plan
from photo_finish.preflight import scratch_to_video_offset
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


    def test_decode_preflight_rejects_truncated_packets_that_still_probe(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=220:duration=2", str(d / "lav.wav")], check=True)
            video = d / "video.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=160x90:rate=24:duration=3", "-c:v", "libx264",
                            "-movflags", "+faststart", str(video)], check=True)
            manifest = d / "project.json"
            manifest.write_text(json.dumps({"audio": "lav.wav", "cameras": [{"path": "video.mp4"}]}))
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["inspect", str(manifest), "--json", "--verify-decode"]), 0)
            self.assertTrue(json.loads(stdout.getvalue())["decode_verified"])
            with video.open("r+b") as damaged:
                damaged.truncate(video.stat().st_size * 2 // 3)
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["inspect", str(manifest), "--json"]), 0)
            self.assertFalse(json.loads(stdout.getvalue())["decode_verified"])
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(main(["inspect", str(manifest), "--verify-decode"]), 1)
            self.assertIn("cannot decode video stream", stderr.getvalue())

    def test_cli_render_seeks_on_video_clock_not_earlier_scratch_audio_clock(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            def ff(*args):
                subprocess.run(["ffmpeg", "-v", "error", *args], cwd=d, check=True)
            ff("-f", "lavfi", "-i", "sine=frequency=220:duration=1.5", "lav.wav")
            ff("-f", "lavfi", "-i", "color=green:size=160x90:rate=20:duration=2",
               "-c:v", "libx264", "front.mp4")
            ff("-f", "lavfi", "-i", "color=red:size=160x90:rate=20:duration=0.5",
               "-f", "lavfi", "-i", "color=blue:size=160x90:rate=20:duration=2",
               "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
               "-map", "[v]", "-c:v", "libx264", "color.mp4")
            ff("-itsoffset", "0.5", "-i", "color.mp4", "-i", "lav.wav",
               "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "delayed.mp4")
            manifest = d / "project.json"
            manifest.write_text(json.dumps({"audio": "lav.wav", "cameras": [
                {"name": "front", "path": "front.mp4", "role": "main", "offset_seconds": 0},
                {"name": "side", "path": "delayed.mp4", "role": "side", "offset_seconds": 0}]}))
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["inspect", str(manifest), "--json"]), 0)
            self.assertAlmostEqual(json.loads(stdout.getvalue())["sources"][1]["seek_origin_seconds"], 0.5)
            self.assertAlmostEqual(scratch_to_video_offset(d / "delayed.mp4"), 0.5)
            edit = d / "edit.json"
            EditPlan(1.5, str(d / "lav.wav"), "front", {"front": 0, "side": 0},
                     {"front": "main", "side": "side"}, [
                         Shot(0, 0.75, "front", "main"), Shot(0.75, 1.5, "side", "side")
                     ]).save(edit)
            dest = d / "render.mp4"
            self.assertEqual(main(["render", str(manifest), "--from-plan", str(edit), "-o", str(dest),
                                   "--width", "160", "--height", "90", "--fps", "20", "--no-clean-audio"]), 0)
            pixel = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "0.8", "-i", str(dest),
                                             "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                                             "-f", "rawvideo", "-"])
            self.assertEqual(len(pixel), 3)
            self.assertGreater(pixel[2], 200)
            self.assertLess(pixel[0], 30)


    def test_cli_automatic_alignment_resamples_scratch_only_for_measurement(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            sample_rate = 16000
            times = np.arange(sample_rate * 13) / sample_rate
            amplitudes = np.random.default_rng(8).uniform(0.03, 0.5, 200)
            energy = np.interp(times, np.arange(200) * .09, amplitudes)
            with wave.open(str(d / "lav.wav"), "wb") as lav:
                lav.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
                lav.writeframes((32767 * energy * np.sin(2 * np.pi * 309 * times)).astype("<i2").tobytes())
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=blue:size=100x100:rate=10:duration=15", "-i", str(d / "lav.wav"),
                            "-c:v", "libx264", "-ar", "44100", "-c:a", "aac", str(d / "cam.mp4")], check=True)
            project = d / "project.json"
            project.write_text(json.dumps({"audio": "lav.wav", "cameras": [{"name": "auto", "path": "cam.mp4"}]}))
            edit = d / "edit.json"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as logs:
                result = main(["plan", str(project), "-o", str(edit)])
            self.assertEqual(result, 0, logs.getvalue())
            self.assertIn("signal confidence", logs.getvalue())
            self.assertIn("using offset only", logs.getvalue())
            plan = EditPlan.load(edit)
            self.assertAlmostEqual(plan.offsets["auto"], 0)
            self.assertEqual(plan.time_scales, {"auto": 1.0})
            self.assertEqual(plan.shots[-1].end, 13)
