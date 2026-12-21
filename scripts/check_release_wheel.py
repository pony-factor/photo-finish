"""Reject packaged media/binaries or missing project-license metadata."""
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
import sys
from zipfile import ZipFile


def verify_wheel(path: Path) -> None:
    with ZipFile(path) as wheel:
        members = wheel.namelist()
        metadata = [key for key in members if key.endswith(".dist-info/METADATA")]
        if len(metadata) != 1:
            raise ValueError("Expected one wheel METADATA entry")
        info = BytesParser().parsebytes(wheel.read(metadata[0]), headersonly=True)
        prefix = PurePosixPath(metadata[0]).parent
        license_path = str(prefix / "licenses" / "LICENSE")
        if (info.get("License-Expression") != "AGPL-3.0-or-later"
                or license_path not in members or "AGPL" not in wheel.read(license_path).decode("utf-8")):
            raise ValueError("Wheel must include the declared AGPL license and text")
        allowed = {str(prefix / name) for name in
                   ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt", "licenses/LICENSE")}
        for item in members:
            parts = PurePosixPath(item).parts
            if item in allowed:
                continue
            if (not parts or parts[0] != "photo_finish" or ".." in parts
                    or not item.endswith(".py")):
                raise ValueError(f"Unexpected packaged asset: {item}")
            compile(wheel.read(item), item, "exec")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: check_release_wheel.py WHEEL")
    verify_wheel(Path(sys.argv[1]))
    print("Wheel license metadata and project-only contents verified.")
