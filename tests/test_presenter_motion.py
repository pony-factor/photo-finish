"""Deterministic textured fixtures, not validation of real hand gestures."""
import unittest

import cv2
import numpy as np

from photo_finish.analysis import presenter_motion


class PresenterMotionTests(unittest.TestCase):
    face = (135, 49, 36, 36)

    @staticmethod
    def scene():
        rng = np.random.default_rng(7)
        background = np.full((230, 320), 85, dtype=np.uint8)
        for y in range(8, 225, 10):
            for x in range(8, 315, 10):
                if 92 < x < 218 and 32 < y < 196:
                    continue
                cv2.circle(background, (x, y), 2, int(rng.integers(130, 250)), -1)
        for y in range(50, 160, 10):
            for x in range(112, 195, 10):
                cv2.rectangle(background, (x, y), (x + 4, y + 4),
                              int(rng.integers(130, 250)), -1)
        return background

    def test_local_subject_motion_has_support(self):
        before = self.scene()
        after = before.copy()
        after[96:163, 104:215] = 85
        after[96:163, 116:215] = before[96:163, 104:203]
        score, confidence = presenter_motion(before, after, self.face)
        self.assertGreaterEqual(score, .64)
        self.assertGreaterEqual(confidence, .55)

    def test_global_camera_translation_is_not_a_gesture(self):
        before = self.scene()
        after = cv2.warpAffine(before, np.float32([[1, 0, 7], [0, 1, -4]]),
                               (before.shape[1], before.shape[0]))
        score, confidence = presenter_motion(before, after, self.face)
        self.assertLess(score, .2)
        self.assertGreaterEqual(confidence, .55)

    def test_off_subject_motion_does_not_raise_priority(self):
        before = self.scene()
        after = before.copy()
        after[40:135, 10:70] = before[48:143, 10:70]
        score, _ = presenter_motion(before, after, self.face)
        self.assertLess(score, .2)

    def test_low_texture_and_tight_crop_do_not_invent_evidence(self):
        flat = np.zeros((100, 100), dtype=np.uint8)
        self.assertEqual(presenter_motion(flat, flat, (12, 12, 60, 60)), (0., 0.))
        self.assertEqual(presenter_motion(flat, flat, (38, 15, 22, 22)), (0., 0.))
