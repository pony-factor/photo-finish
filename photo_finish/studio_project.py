"""Versioned local Studio documents; opening a file never probes or modifies media."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from .director import EditPlan
from .project import ROLES


def _relative(path: str, base: Path) -> str:
    try:
        return os.path.relpath(path, base)
    except ValueError:  # Files on different Windows drives.
        return str(Path(path).resolve())


def save_document(path: Path, project: dict, plan: dict | None) -> None:
    base = path.absolute().parent
    portable = {
        "audio": _relative(project["audio"], base),
        "cameras": [{**cam, "path": _relative(cam["path"], base)} for cam in project["cameras"]],
    }
    if "slides" in project:
        portable["slides"] = {"path": _relative(project["slides"]["path"], base)}
    if plan is not None:
        plan = {**plan, "audio": _relative(plan["audio"], base)}
    content = json.dumps({"version": 1, "project": portable, "plan": plan}, allow_nan=False, indent=2)
    # The chooser never authorizes overwriting a recording or another document.
    with path.open("x", encoding="utf-8") as out:
        out.write(content + "\n")


def load_document(path: Path) -> tuple[Path, dict, Path | None, dict | None]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(raw, dict) or raw.keys() != {"version", "project", "plan"}
            or type(raw["version"]) is not int or raw["version"] != 1):
        raise ValueError("Unsupported Photo Finish Studio document.")
    project = raw["project"]
    if (not isinstance(project, dict) or not {"audio", "cameras"} <= project.keys()
            or project.keys() - {"audio", "cameras", "slides"}
            or not isinstance(project["cameras"], list) or not project["cameras"]):
        raise ValueError("Expected a lavalier and one or more cameras.")

    def source(value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise ValueError("Invalid local source path.")
        resolved = (path.absolute().parent / value).resolve()
        if not resolved.is_file():
            raise ValueError(f"Source recording could not be found: {resolved}")
        return resolved

    audio = source(project["audio"])
    cameras = {}
    for camera in project["cameras"]:
        if not isinstance(camera, dict) or camera.keys() != {"path", "label", "role", "offset_seconds"}:
            raise ValueError("Invalid Studio camera settings.")
        filename = source(camera["path"])
        if filename in cameras:
            raise ValueError("Camera paths must be distinct.")
        role, offset = camera["role"], camera["offset_seconds"]
        if not isinstance(role, str) or role not in ROLES:
            raise ValueError("Invalid Studio camera role.")
        if offset is not None and (type(offset) not in (int, float) or not math.isfinite(offset)):
            raise ValueError("Invalid camera start offset.")
        cameras[filename] = (role, offset)
    slides = None
    if "slides" in project:
        entry = project["slides"]
        if not isinstance(entry, dict) or entry.keys() != {"path"}:
            raise ValueError("Invalid Studio slide source.")
        slides = source(entry["path"])
    plan = raw["plan"]
    if plan is not None:
        if not isinstance(plan, dict) or source(plan.get("audio")) != audio:
            raise ValueError("Saved plan does not match the project's lavalier.")
        plan = {**plan, "audio": str(audio)}
        parsed = EditPlan.from_data(plan)
        cameras_by_name = {f"camera-{i}" for i in range(1, len(cameras) + 1)}
        names = cameras_by_name | ({"slides"} if slides else set())
        if parsed.roles.keys() != cameras_by_name or parsed.offsets.keys() != names:
            raise ValueError("Saved plan does not match the project's cameras or slides.")
    return audio, cameras, slides, plan
