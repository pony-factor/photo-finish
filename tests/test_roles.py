"""Test deterministic role rules separately from licensed real footage."""
from pathlib import Path
import unittest

from photo_finish.analysis import VisualMoment, choose_main
from photo_finish.director import assess_camera_roles
from photo_finish.project import Project, Source


def moment(view="unknown", size=0):
    return VisualMoment(view != "unknown", size, .8, .9, .2, .9, view)


class CameraRoleTests(unittest.TestCase):
    def test_repeated_profile_evidence_survives_missed_frames(self):
        main, side, wide, close, occluded = (Source(name, Path(name)) for name in
                                            ("main", "side", "wide", "close", "occluded"))
        project = Project(Path("lav"), (main, side, wide, close, occluded))
        frames = {"main": [moment("front", .06)] * 5,
                  "side": [moment("profile", .15)] * 3 + [moment()] * 2,
                  "wide": [moment("front", .01)] * 4,
                  "close": [moment("front", .16)] * 4,
                  "occluded": [moment()] * 5}
        self.assertEqual(choose_main(project.cameras, frames), "main")
        roles, evidence = assess_camera_roles(project, "main", frames)
        self.assertEqual(roles, dict(main="main", side="side", wide="wide", close="closeup", occluded="side"))
        self.assertEqual(evidence["side"]["confidence"], .6)
        self.assertEqual(evidence["side"]["reason"], "Repeated profile detection")
        self.assertIsNone(evidence["occluded"]["confidence"])
        self.assertIn("uncertain", evidence["occluded"]["reason"])

    def test_explicit_override_wins_even_without_a_visible_face(self):
        primary = Source("A", Path("A"), "main")
        wide = Source("B", Path("B"), "wide")
        frames = {"B": [moment("profile", .3)] * 5}
        project = Project(Path("lav"), (primary, wide))
        self.assertEqual(choose_main(project.cameras, frames), "A")
        roles, evidence = assess_camera_roles(project, "A", frames)
        self.assertEqual(roles["B"], "wide")
        self.assertEqual(evidence["B"]["reason"], "Explicit manifest role")

    def test_explanation_reaches_the_cli_without_polluting_stdout(self):
        import contextlib
        import io
        import json
        import tempfile
        from unittest.mock import patch
        from photo_finish.alignment import Alignment
        from photo_finish.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "edit.json"

            def plan_with_evidence(*args, **kwargs):
                report = dict(role="side", confidence=None, reason="Fallback alternate feed")
                kwargs["on_roles"]({"A": report})
                return type("Plan", (), {"save": lambda self, path: path.write_text("{}"),
                                         "shots": []})()

            with patch("photo_finish.cli.load_project"), patch(
                    "photo_finish.cli.synchronize_maps", return_value={"A": Alignment(0, 1, None, 0)}), patch(
                    "photo_finish.cli.make_plan", side_effect=plan_with_evidence), contextlib.redirect_stdout(
                    io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(main(["plan", "project.json", "-o", str(target), "--explain-roles"]), 0)
            self.assertIn("Plan:", stdout.getvalue())
            line = next(line for line in stderr.getvalue().splitlines() if line.startswith("{"))
            self.assertIsNone(json.loads(line)["camera_roles"]["A"]["confidence"])
