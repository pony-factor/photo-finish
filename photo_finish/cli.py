"""Command-line entry point for local transcript-free multicamera editing."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from .analysis import NoCameraVision
from .director import EditPlan, make_plan
from .mastering import AUDIO_PROFILES
from .preflight import inspect_project
from .project import load_project
from .render import render
from .slides import import_pdf
from .sync import synchronize_maps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="photo-finish",
        description="Auto-direct any number of cameras using prosody and visual composition; no transcription.",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    inspect_cmd = actions.add_parser("inspect", help="Inspect supplied sources and media metadata")
    inspect_cmd.add_argument("project", type=Path)
    inspect_cmd.add_argument("--json", action="store_true", help="Show stream metadata and coverage as JSON")
    inspect_cmd.add_argument("--verify-decode", action="store_true", help="Decode selected streams to check for corruption")

    plan_cmd = actions.add_parser("plan", help="Analyze cameras and create an editable JSON cut plan")
    plan_cmd.add_argument("project", type=Path)
    plan_cmd.add_argument("-o", "--output", type=Path, default=Path("photo-finish-plan.json"))
    plan_cmd.add_argument("--max-sync-lag", type=float, default=60)
    plan_cmd.add_argument("--explain-roles", action="store_true", help="Report opening camera role evidence to stderr")

    plan_cmd.add_argument("--explain-prosody", action="store_true", help="Report local acoustic features as JSON to stderr")

    plan_cmd.add_argument("--explain-motion", action="store_true", help="Report sampled presenter motion as JSON to stderr")

    plan_cmd.add_argument("--explain-cuts", action="store_true", help="Report cut decisions and evidence as JSON to stderr")
    plan_cmd.add_argument("--vision", choices=("opencv", "off"), default="opencv",
                          help="Choose bundled camera vision or disable camera analysis")

    render_cmd = actions.add_parser("render", help="Build an MP4 without removing or transcribing speech")
    render_cmd.add_argument("project", type=Path)
    render_cmd.add_argument("-o", "--output", type=Path, required=True)
    render_cmd.add_argument("--from-plan", type=Path, help="Use an already-generated, editable plan JSON")
    render_cmd.add_argument("--max-sync-lag", type=float, default=60)
    render_cmd.add_argument("--width", type=int, default=1920)
    render_cmd.add_argument("--height", type=int, default=1080)
    render_cmd.add_argument("--fps", type=int, default=30)
    audio_mode = render_cmd.add_mutually_exclusive_group()
    audio_mode.add_argument("--no-clean-audio", action="store_true", help="Disable all microphone effects")
    audio_mode.add_argument("--audio-profile", choices=AUDIO_PROFILES, help="Choose microphone cleanup strength")
    render_cmd.add_argument("--audio-report", action="store_true", help="Measure input and final AAC loudness to stderr")

    render_cmd.add_argument("--vision", choices=("opencv", "off"), default="opencv",
                            help="Camera analysis for automatic plans; not used with --from-plan")

    for command in (plan_cmd, render_cmd):
        command.add_argument("--slide-layout", choices=("full", "pip", "split", "off"), default="full",
                             help="Layout for automatic slide cuts; edited plans use their own layouts")

    slides_cmd = actions.add_parser("import-slides", help="Render a PDF using explicit page timings")
    slides_cmd.add_argument("pdf", type=Path)
    slides_cmd.add_argument("timing", type=Path, help="JSON page assignments in seconds")
    slides_cmd.add_argument("-o", "--output", type=Path, required=True)
    slides_cmd.add_argument("--width", type=int, default=1920)
    slides_cmd.add_argument("--height", type=int, default=1080)
    slides_cmd.add_argument("--fps", type=int, default=30)

    args = parser.parse_args(argv)
    try:
        if args.action == "import-slides":
            print(json.dumps(import_pdf(args.pdf, args.timing, args.output,
                                        width=args.width, height=args.height, fps=args.fps), indent=2))
            return 0
        project = load_project(args.project)
        if args.action == "inspect":
            report = inspect_project(project, verify_decode=args.verify_decode)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                for source in (dict(report["audio"], name="lav"), *report["sources"]):
                    print(f"{source['name']}: {source['path']} ({source['duration']:g}s)")
                if report["pending_alignment"]:
                    print("Alignment pending:", ", ".join(report["pending_alignment"]))
                for start, end in report["uncovered_by_aligned_cameras"]:
                    print(f"No aligned camera: {start:g}–{end:g}s")
                if report["decode_verified"]:
                    print("Decoded and verified all selected media streams.")
            return 0

        if args.action == "render" and args.from_plan:
            plan = EditPlan.load(args.from_plan)
            if Path(plan.audio).resolve() != project.audio.resolve():
                raise ValueError("Edit plan audio does not match this project's microphone")
        else:
            alignment = synchronize_maps(project, max_lag_seconds=args.max_sync_lag)
            offsets = {name: value.offset for name, value in alignment.items()}
            for name, clock in alignment.items():
                method = ("manual" if clock.confidence is None else
                          f"signal confidence {clock.confidence:.2f}, {clock.windows} windows")
                print(f"{name}: offset {clock.offset:+.3f}s, drift {clock.drift_ms_per_hour:+.0f} ms/hour ({method})",
                      file=sys.stderr)
                if clock.warning:
                    print(f"{name}: {clock.warning}", file=sys.stderr)
            plan = make_plan(project, offsets, slide_layout=args.slide_layout,
                             time_scales={name: value.scale for name, value in alignment.items()},
                             on_progress=lambda s: print(s, file=sys.stderr),
                             on_roles=(lambda evidence: print(json.dumps({"camera_roles": evidence}), file=sys.stderr))
                             if getattr(args, "explain_roles", False) else None,
                             on_prosody=(lambda moments: print(json.dumps({
                                 "prosody": [asdict(moment) for moment in moments]
                             }, allow_nan=False), file=sys.stderr))
                             if getattr(args, "explain_prosody", False) else None,
                             on_motion=(lambda trace: print(json.dumps({"motion": trace}), file=sys.stderr))
                             if getattr(args, "explain_motion", False) else None,
                             on_cuts=(lambda trace: print(json.dumps({
                                 "vision": args.vision, "cuts": trace,
                             }, allow_nan=False), file=sys.stderr))
                             if getattr(args, "explain_cuts", False) else None,
                             vision_factory=NoCameraVision if args.vision == "off" else None)
        if args.action == "plan":
            plan.save(args.output)
            print(f"Plan: {args.output} ({len(plan.shots)} shots)")
            return 0

        dest = args.output.expanduser().resolve()
        if not args.from_plan:
            edit_file = dest.with_suffix(".plan.json")
            if edit_file.exists():
                raise FileExistsError(f"Plan already exists: {edit_file}")
            plan.save(edit_file)
            print(f"Editable timeline: {edit_file}", file=sys.stderr)
        video = render(project, plan, dest, width=args.width, height=args.height,
                       fps=args.fps, clean_audio=not args.no_clean_audio, audio_profile=args.audio_profile,
                       on_audio_report=(lambda report: print(json.dumps({"audio_report": report}), file=sys.stderr))
                       if args.audio_report else None)
        print(f"Video: {video}")
        return 0
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        print(f"Photo Finish: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
