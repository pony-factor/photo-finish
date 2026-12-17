"""Malformed edits fail early and visual cuts do not change audio samples."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

from photo_finish.cli import main
from photo_finish.director import EditPlan, Shot
from photo_finish.project import load_project, stream_duration
from photo_finish.render import render


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class CoverageTests(unittest.TestCase):
    def test_cli_render_keeps_voiced_quiet_paused_and_final_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rate = 16000
            time = np.arange(rate * 4 + 211) / rate
            voice = np.where(time < 1, 0.60, np.where(time < 2.35, 0, 0.15))
            audio = voice * np.sin(2 * np.pi * (210 * time + 12 * time**2))
            audio[-450:] = 0.43 * np.sin(2 * np.pi * 490 * time[-450:])
            with wave.open(str(d / "lav.wav"), "wb") as lav:
                lav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                lav.writeframes((audio * 32767).astype("<i2").tobytes())
            for filename, color, duration in (("front.mp4", "red", 4.2), ("late.mp4", "blue", 2)):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"color=c={color}:s=160x90:r=30:d={duration}",
                                "-c:v", "libx264", str(d / filename)], check=True)
            manifest = d / "project.json"
            manifest.write_text(json.dumps({"audio": "lav.wav", "cameras": [
                {"name": "front", "path": "front.mp4", "role": "main"},
                {"name": "late", "path": "late.mp4", "role": "side"},
            ]}))
            project = load_project(manifest)
            end = len(audio) / rate
            plan = EditPlan(end, str(project.audio), "front", {"front": 0, "late": 1},
                            {"front": "main", "late": "side"}, [
                Shot(0, 1.317, "front", "main"),
                Shot(1.317, 2.821, "late", "side"),
                Shot(2.821, end, "front", "main"),
            ])
            plan_path = d / "edit.json"
            plan.save(plan_path)

            outputs = []
            for name, path in (("cut", plan_path), ("hold", d / "hold-plan.json")):
                if name == "hold":
                    plan.shots = [Shot(0, end, "front", "main")]
                    plan.save(path)
                output = d / f"{name}.mp4"
                self.assertEqual(main(["render", str(manifest), "--from-plan", str(path),
                                       "-o", str(output), "--width", "160", "--height", "90",
                                       "--no-clean-audio"]), 0)
                self.assertAlmostEqual(stream_duration(output, "audio"), end, delta=0.002)
                pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output),
                                               "-map", "0:a:0", "-f", "f32le", "-"])
                outputs.append(np.frombuffer(pcm, dtype="<f4"))
            np.testing.assert_array_equal(*outputs)
            self.assertGreaterEqual(len(outputs[0]), len(audio) - 16)
            self.assertGreater(np.corrcoef(audio[:-16], outputs[0][:len(audio)-16])[0, 1], 0.98)

            # The container exists, but changing a cut past its video stream is invalid.
            plan.shots = [Shot(0, 1, "front", "main"), Shot(1, end, "late", "side")]
            with patch("photo_finish.render._run") as ffmpeg:
                with self.assertRaisesRegex(ValueError, "video does not cover"):
                    render(project, plan, d / "invalid.mp4")
                ffmpeg.assert_not_called()
            plan.duration = 3
            plan.shots = [Shot(0, 3, "front", "main")]
            with patch("photo_finish.render._run") as ffmpeg:
                with self.assertRaisesRegex(ValueError, "complete microphone"):
                    render(project, plan, d / "invalid.mp4")
                ffmpeg.assert_not_called()
            self.assertFalse((d / "invalid.mp4").exists())


class PlanSchemaTests(unittest.TestCase):
    def test_invalid_json_shapes_nonfinite_values_and_subframe_gap(self):
        valid = dict(duration=2, audio="lav.wav", main_camera="a", offsets={"a": 0},
                     roles={"a": "main"}, shots=[dict(start=0, end=2, source="a", kind="main")])
        variants = [
            None, {**valid, "offsets": {"a": float("inf")}},
            {**valid, "duration": "2"}, {**valid, "roles": {"a": ["main"]}},
            {**valid, "shots": [{"start": 0, "end": 2, "source": "b", "kind": "main"}]},
            {**valid, "shots": [{**valid["shots"][0], "start": float("nan")}]},
            {**valid, "shots": [{**valid["shots"][0], "start": -0.001}]},
            {**valid, "shots": [{**valid["shots"][0], "gentle_pan": "false"}]},
            {**valid, "shots": [{**valid["shots"][0], "end": 1},
                               {**valid["shots"][0], "start": 1.005}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(valid))
            EditPlan.load(path)
            for data in variants:
                with self.subTest(data=data):
                    path.write_text(json.dumps(data))
                    with self.assertRaises(ValueError):
                        EditPlan.load(path)
