from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from scripts.check_release_wheel import verify_wheel


class PackagingTests(unittest.TestCase):
    def test_rejects_unreviewed_artifacts_and_wrong_license(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.whl"
            for license_id, extra, message in (
                ("AGPL-3.0-or-later", "", None),
                ("AGPL-3.0-or-later", "photo_finish/model.onnx", "Unexpected packaged asset"),
                ("MIT", "", "declared AGPL license"),
            ):
                with self.subTest(license=license_id, extra=extra):
                    with ZipFile(path, "w") as z:
                        z.writestr("example.dist-info/METADATA", f"License-Expression: {license_id}\n")
                        z.writestr("example.dist-info/licenses/LICENSE", "AGPL")
                        z.writestr("photo_finish/example.py", "x = 2\n")
                        if extra:
                            z.writestr(extra, "synthetic placeholder")
                    if message:
                        with self.assertRaisesRegex(ValueError, message):
                            verify_wheel(path)
                    else:
                        verify_wheel(path)
