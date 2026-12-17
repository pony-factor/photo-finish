from pathlib import Path
import unittest
from unittest.mock import patch
from photo_finish.director import Shot
from photo_finish.project import CameraGrade, Source
from photo_finish.render import _grade_filter, video_filter


class RenderTests(unittest.TestCase):
    def test_grade_requires_compatible_metadata(self):
        source = Source("side", Path("fixture.mp4"), grade=CameraGrade(luma=8))
        rec709 = dict(codec_type="video", color_transfer="bt709", color_primaries="bt709",
                      color_space="bt709", color_range="tv")
        for stream in ({**rec709, "color_transfer": "smpte2084"},
                       {**rec709, "color_range": "pc"}, {"codec_type": "video"}):
            with self.subTest(stream=stream), patch("photo_finish.render.probe",
                                                    return_value={"streams": [stream]}):
                with self.assertRaisesRegex(ValueError, "limited-range Rec.709 SDR"):
                    _grade_filter(source)
        with patch("photo_finish.render.probe", return_value={"streams": [rec709]}):
            self.assertIn("lutyuv=", _grade_filter(source))

    def test_neutral_grade_does_not_probe_or_convert(self):
        with patch("photo_finish.render.probe") as probe:
            source = Source("side", Path("fixture.mp4"), grade=CameraGrade())
            self.assertEqual(_grade_filter(source), "")
            probe.assert_not_called()

    def test_main_remains_stable(self):
        command = video_filter(Shot(0, 5, "front", "main"), width=1920, height=1080, fps=30)
        self.assertNotIn("sin(", command)

    def test_side_pan_is_smooth(self):
        command = video_filter(Shot(0, 8, "profile", "side", True),
                               width=1920, height=1080, fps=30)
        self.assertIn("sin(", command)
        self.assertIn("crop=1920:1080", command)

    def test_slides_are_letterboxed_not_cropped(self):
        command = video_filter(Shot(0, 5, "slides", "slides"),
                               width=1920, height=1080, fps=30)
        self.assertIn("pad=1920:1080", command)


if __name__ == "__main__":
    unittest.main()
