import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


def two_page_pdf():
    """A landscape red page and portrait blue page, generated without dependencies."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Contents 5 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] /Contents 6 0 R >>",
    ]
    for paint in (b"1 0 0 rg 0 0 200 100 re f", b"0 0 1 rg 0 0 100 200 re f"):
        objects.append(f"<< /Length {len(paint)} >>\nstream\n".encode() + paint + b"\nendstream")
    pdf = b"%PDF-1.4\n"
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    pdf += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    return pdf + f"trailer\n<< /Root 1 0 R /Size {len(offsets)} >>\nstartxref\n{xref}\n%%EOF\n".encode()


@unittest.skipUnless(all(map(shutil.which, ("ffmpeg", "ffprobe", "pdftoppm", "pdfinfo"))),
                     "requires FFmpeg and Poppler")
class SlideImportTests(unittest.TestCase):
    def test_exact_page_boundaries_letterbox_and_provenance(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            pdf, timing, video = (base / name for name in ("deck.pdf", "timing.json", "slides.mp4"))
            original = two_page_pdf()
            pdf.write_bytes(original)
            timing.write_text(json.dumps({"duration_seconds": 0.81, "slides": [
                {"page": 1, "at_seconds": 0}, {"page": 2, "at_seconds": 0.29},
                {"page": 1, "at_seconds": 0.61},
            ]}))
            cmd = [sys.executable, "-m", "photo_finish.cli", "import-slides", str(pdf), str(timing),
                   "-o", str(video), "--width", "64", "--height", "64", "--fps", "29"]
            report = json.loads(subprocess.check_output(cmd))
            self.assertEqual(report["slides"], [
                {"page": 1, "start_frame": 0, "end_frame": 8},
                {"page": 2, "start_frame": 8, "end_frame": 18},
                {"page": 1, "start_frame": 18, "end_frame": 23},
            ])
            frames = subprocess.check_output([
                "ffmpeg", "-v", "error", "-i", str(video), "-fps_mode", "passthrough",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ])
            self.assertEqual(len(frames), 23 * 64 * 64 * 3)
            for index in range(23):
                center = (index * 64 * 64 + 32 * 64 + 32) * 3
                red, _, blue = frames[center:center + 3]
                self.assertGreater(blue if 8 <= index < 18 else red, 230)
            self.assertEqual(frames[:3], b"\0\0\0")
            self.assertEqual(report["sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(pdf.read_bytes(), original)
            previous = video.read_bytes()
            repeated = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(repeated.returncode, 1)
            self.assertIn("already exists", repeated.stderr)
            self.assertEqual(video.read_bytes(), previous)
            timing.write_text('{"duration_seconds":1,"slides":[{"page":3,"at_seconds":0}]}')
            missing_page = subprocess.run(cmd[:6] + ["-o", str(base / "bad.mp4")],
                                          capture_output=True, text=True)
            self.assertEqual(missing_page.returncode, 1)
            self.assertIn("outside the PDF", missing_page.stderr)
            self.assertFalse((base / "bad.mp4").exists())
