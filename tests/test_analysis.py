import unittest
from unittest.mock import patch
import numpy as np
from pathlib import Path

from photo_finish.analysis import analyze_voice, choose_main, NoCameraVision, VisualMoment
from photo_finish.project import Source


class AnalysisTests(unittest.TestCase):
    def test_speech_length_does_not_change(self):
        times = np.arange(8000 * 12) / 8000
        samples = np.sin(2 * np.pi * 160 * times) * np.repeat([0, .04, .04, .6, .6, 0], 16000)
        baseline = samples.copy()
        moments = analyze_voice(samples)
        self.assertEqual(len(moments), 6)
        self.assertEqual([m.time for m in moments], [0, 2, 4, 6, 8, 10])
        self.assertTrue(moments[0].pause)
        np.testing.assert_array_equal(samples, baseline)

    def test_quiet_noisy_expression_steady_delivery_and_release(self):
        rate = 8000
        t = np.arange(rate * 12) / rate
        pitch = np.where((t >= 6) & (t < 8), 150 + 65 * np.sin(2 * np.pi * 2 * t), 150)
        amp = np.where((t >= 6) & (t < 8), .005 * (1.4 + np.cos(2 * np.pi * 3 * t)), .0016)
        voice = amp * np.sin(2 * np.pi * np.cumsum(pitch) / rate) * (t < 10)
        moments = analyze_voice(voice + np.random.default_rng(6).normal(0, .0003, len(t)))
        self.assertTrue(moments[1].steady)
        self.assertAlmostEqual(moments[1].pitch_hz, 150, delta=6)
        self.assertGreater(moments[1].confidence, .8)
        self.assertGreater(moments[3].emphasis, .48)
        self.assertGreater(moments[3].pulse_rate, 1)
        self.assertGreater(moments[3].pitch_range_semitones, 4)
        self.assertGreater(moments[4].release, .5)
        self.assertLess(moments[5].voiced_fraction, .06)
        self.assertFalse(moments[5].steady)

    def test_noise_is_not_steady_delivery_and_partial_tail_is_retained(self):
        samples = np.random.default_rng(6).normal(0, .1, 8000 * 2 + 42)
        baseline = samples.copy()
        moments = analyze_voice(samples)
        self.assertEqual([m.time for m in moments], [0, 2])
        self.assertFalse(moments[0].steady)
        self.assertLess(moments[0].voiced_fraction, .05)
        np.testing.assert_array_equal(samples, baseline)

    def test_off_skips_camera_models_and_keeps_local_slide_checks(self):
        from photo_finish.project import Source
        off = NoCameraVision()
        with patch("photo_finish.analysis.cv2.CascadeClassifier", side_effect=AssertionError), \
             patch.object(off, "frame", side_effect=[
                 np.zeros((10, 10, 3), dtype=np.uint8), np.full((10, 10, 3), 255, dtype=np.uint8)]):
            with off as backend:
                self.assertIsNone(backend.snapshot(Path("video.mp4"), 1.))
                self.assertTrue(backend.slide_changed(Source("slides", Path("slides.mp4")), 2., 1.))

    def test_main_override(self):
        cameras = (Source("side", Path("a")), Source("front", Path("b"), "main"))
        self.assertEqual(choose_main(cameras, {}), "front")

    def test_front_preferred_if_automatic(self):
        cameras = (Source("profile", Path("a")), Source("front", Path("b")))
        no_face = VisualMoment(False, 0, .35, .6, .1, .7)
        face = VisualMoment(True, .04, .95, .8, .2, .8)
        self.assertEqual(choose_main(cameras, {
            "profile": [no_face], "front": [face]}), "front")


if __name__ == "__main__":
    unittest.main()
