import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from photo_finish.director import EditPlan, Shot
from photo_finish.mastering import measure_audio


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class MasteringTests(unittest.TestCase):
    def test_measurement_and_cleanup_are_independent_of_visual_cuts(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            mic = root / "mic.wav"
            cam = root / "cam.mp4"

            def ffmpeg(*args):
                return subprocess.check_output(["ffmpeg", "-v", "error", *args])

            ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=16000:duration=4",
                   "-af", "volume=0:enable='between(t,1,2)'", str(mic))
            ffmpeg("-f", "lavfi", "-i", "color=blue:size=64x64:rate=8:duration=4",
                   "-c:v", "libx264", str(cam))
            manifest = root / "project.json"
            manifest.write_text(json.dumps({"audio": "mic.wav", "cameras": [
                {"path": "cam.mp4", "name": "front"}, {"path": "cam.mp4", "name": "wide"},
            ]}))
            output_audio = []
            for name, shots in (
                ("hold", [Shot(0, 4, "front", "main")]),
                ("cut", [Shot(0, 2, "front", "main"), Shot(2, 4, "wide", "wide")]),
            ):
                plan = root / f"{name}.json"
                EditPlan(4, str(mic), "front", {"front": 0, "wide": 0},
                         {"front": "main", "wide": "wide"}, shots).save(plan)
                video = root / f"{name}.mp4"
                result = subprocess.run([sys.executable, "-m", "photo_finish.cli", "render",
                                         str(manifest), "--from-plan", str(plan), "-o", str(video),
                                         "--width", "64", "--height", "64", "--fps", "8",
                                         "--audio-profile", "gentle", "--audio-report"],
                                        check=True, capture_output=True, text=True)
                report = json.loads(result.stderr.strip())["audio_report"]
                self.assertEqual(report["profile"], "gentle")
                self.assertLess(report["source"]["true_peak_dbtp"], 0)
                self.assertIsNotNone(report["output"]["integrated_lufs"])
                self.assertIsNotNone(report["output"]["true_peak_dbtp"])
                output_audio.append(ffmpeg("-i", str(video), "-map", "0:a:0", "-f", "s16le", "pipe:1"))
            self.assertEqual(output_audio[0], output_audio[1])
            self.assertGreaterEqual(len(output_audio[0]), 4 * 16000 * 2)

            silence = root / "silence.wav"
            ffmpeg("-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1", str(silence))
            self.assertEqual(measure_audio(silence), {"integrated_lufs": None, "true_peak_dbtp": None})
