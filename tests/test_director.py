import unittest
from pathlib import Path
from unittest.mock import patch
from photo_finish.analysis import AudioMoment, VisualMoment
from photo_finish.director import Shot, make_plan, validate_shots
from photo_finish.project import Project, Source


class DirectorTests(unittest.TestCase):
    def test_preserves_complete_original_time(self):
        shots = [Shot(0, 4, "front", "main"),
                 Shot(4, 13, "side", "side", True),
                 Shot(13, 25, "front", "main")]
        validate_shots(shots, 25)

    def test_confident_motion_prioritizes_main_without_changing_duration(self):
        project = Project(Path("lav.wav"), (
            Source("front", Path("front.mp4"), "main"),
            Source("side", Path("side.mp4"), "side"),
        ))
        moments = [AudioMoment(t, .2, 180., .1, True, False) for t in range(0, 20, 2)]

        def edit(confidence):
            trace = []
            def view(path, time):
                event = path.name == "front.mp4" and 12 <= time < 13
                return VisualMoment(True, .05, .9, .9, .95 if event else 0., .7,
                                    "front", confidence if event else 0.)
            with patch("photo_finish.director.stream_duration", return_value=20.), \
                 patch("photo_finish.director.decode_audio"), \
                 patch("photo_finish.director.analyze_voice", return_value=moments), \
                 patch("photo_finish.director.VisualSampler") as sampler:
                sampler.return_value.__enter__.return_value.snapshot.side_effect = view
                plan = make_plan(project, {"front": 0., "side": 0.}, side_max=20., on_motion=trace.extend)
            return plan, trace

        plan, trace = edit(.9)
        self.assertTrue(next(r for r in trace if r["time"] == 12)["visual_emphasis"])
        self.assertEqual([(s.start, s.source) for s in plan.shots], [(0, "front"), (6, "side"), (10, "front")])
        self.assertEqual(plan.shots[-1].reason, "upcoming_emphasis")
        self.assertEqual(plan.duration, 20.)
        uncertain, trace = edit(.2)
        self.assertFalse(next(r for r in trace if r["time"] == 12)["visual_emphasis"])
        self.assertEqual([(s.start, s.source) for s in uncertain.shots], [(0, "front"), (6, "side")])

    def test_rejects_removed_pauses(self):
        with self.assertRaisesRegex(ValueError, "gap"):
            validate_shots([Shot(0, 5, "front", "main"),
                            Shot(6, 10, "side", "side")], 10)

    def test_rejects_missing_tail(self):
        with self.assertRaisesRegex(ValueError, "omit"):
            validate_shots([Shot(0, 9, "front", "main")], 10)


if __name__ == "__main__":
    unittest.main()
