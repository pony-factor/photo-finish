"""Exercise the actual FFmpeg crop on a deterministic high-contrast source."""
import shutil
import subprocess
import unittest

import numpy as np

from photo_finish.analysis import VisualMoment
from photo_finish.director import Shot, side_crop, validate_shots
from photo_finish.render import video_filter


class CropTests(unittest.TestCase):
    def test_only_bounded_track_gets_automatic_motion(self):
        left = VisualMoment(True, .05, .9, .9, 0., .8, safe_face_x=.42)
        right = VisualMoment(True, .05, .9, .9, 0., .8, safe_face_x=.48)
        self.assertEqual(side_crop(left, right, 6.), (.3, .45))
        self.assertIsNone(side_crop(left, left, 6.))
        self.assertIsNone(side_crop(left, None, 6.))
        self.assertIsNone(side_crop(left, right, 4.))

    def test_crop_validation_preserves_older_plans(self):
        validate_shots([Shot(0, 6, "side", "side", True)], 6.)
        validate_shots([Shot(0, 6, "side", "side", crop_x=[.25, .75])], 6.)
        for shot in (Shot(0, 6, "slides", "slides", crop_x=[.25, .75]),
                     Shot(0, 6, "side", "side", crop_x=[.25, 1.1]),
                     Shot(0, 6, "side", "side", crop_x=[.25, float("nan")]),
                     Shot(0, 6, "side", "side", True, crop_x=[.25, .75])):
            with self.assertRaisesRegex(ValueError, "Crop path"):
                validate_shots([shot], 6.)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_crop_moves_once_and_does_not_emit_blanks(self):
        width, height, fps = 640, 360, 8
        frame = np.repeat(np.where(np.arange(width)[None, :] < width // 2, 60, 200),
                          height, axis=0).astype(np.uint8)
        effect = video_filter(Shot(0, 6, "side", "side", crop_x=[.25, .75]),
                              width=width, height=height, fps=fps)
        result = subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-filter_threads", "1",
            "-f", "rawvideo", "-pixel_format", "gray", "-video_size", f"{width}x{height}",
            "-framerate", str(fps), "-i", "pipe:0", "-vf", effect,
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ], input=frame.tobytes() * 48, capture_output=True, check=True)
        frames = np.frombuffer(result.stdout, dtype=np.uint8).reshape((-1, height, width))
        self.assertEqual(len(frames), 48)
        edges = (frames[:, height // 2] < 120).sum(axis=1)
        self.assertGreater(edges[0] - edges[-1], 12)
        self.assertTrue(np.all((np.diff(edges) <= 0) & (np.diff(edges) >= -3)))
        self.assertGreater(float(frames.min()), 30)
