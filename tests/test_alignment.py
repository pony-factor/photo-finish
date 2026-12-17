import unittest

import numpy as np

from photo_finish.alignment import Match, fit_alignment, measure_alignment


class WindowAlignmentTests(unittest.TestCase):
    def test_recovers_signed_offsets_and_hour_scale_drift_in_bounded_windows(self):
        rate = 800
        amplitudes = np.random.default_rng(79).uniform(0.03, 0.7, 52_000)
        knots = np.arange(len(amplitudes)) * .078 - 10
        reads = []

        def read(start, count, shift=0., scale=1.):
            reads.append(count)
            global_time = shift + scale * (start + np.arange(round(count * rate)) / rate)
            return np.interp(global_time, knots, amplitudes) * np.sin(2 * np.pi * 71 * global_time)

        for offset, scale in ((59.8, 1.00034), (-59.8, 0.99968)):
            with self.subTest(offset=offset, scale=scale):
                result = measure_alignment(lambda t, n: read(t, n, offset, scale), read,
                                           3600, 3800, rate, 60)
                self.assertAlmostEqual(result.offset, offset, delta=.05)
                self.assertAlmostEqual(result.drift_ms_per_hour, (scale - 1) * 3_600_000, delta=60)
                self.assertGreaterEqual(result.windows, 5)
                self.assertGreater(result.confidence, .55)
        self.assertLess(max(reads), 190)

    def test_ambiguous_periodic_or_silent_audio_is_not_an_alignment(self):
        def silence(start, count):
            return np.zeros(round(count * 800))

        with self.assertRaisesRegex(ValueError, "No reliable"):
            measure_alignment(silence, silence, 240, 240, 800, 60)

    def test_no_single_drifts_through_a_recording_discontinuity(self):
        matches = [Match(t, t + (2 if t < 180 else 4), .95) for t in (0, 60, 120, 240, 360)]
        with self.assertRaisesRegex(ValueError, "continuous clock"):
            fit_alignment(matches)

    def test_short_inconsistent_matches_fail_instead_of_guessing_drift(self):
        with self.assertRaisesRegex(ValueError, "disagree"):
            fit_alignment([Match(1, 1.01, .9), Match(10, 10.4, .92)])
        result = fit_alignment([Match(1, 1.54, .88), Match(10, 10.53, .81)])
        self.assertAlmostEqual(result.offset, .535)
        self.assertEqual(result.scale, 1.)
        self.assertIn("offset only", result.warning)
