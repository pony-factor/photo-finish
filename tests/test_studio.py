"""Real Tk widgets dispatch the ordinary offline CLI on synthetic source files."""
import json
import os
import shutil
import subprocess
import time
from unittest.mock import patch

import pytest

require_display = os.environ.get("PHOTO_FINISH_REQUIRE_DISPLAY") == "1"
if require_display:
    import tkinter as tk
else:
    tk = pytest.importorskip("tkinter")
from photo_finish.project import stream_duration
from photo_finish.studio import Studio, manifest


def test_manifest_keeps_optional_slides_and_unbounded_cameras(tmp_path):
    audio = tmp_path / "lav.wav"
    cameras = {tmp_path / f"{i}.mp4": ("auto", None) for i in range(17)}
    with pytest.raises(ValueError):
        manifest(audio, {})
    bare = manifest(audio, cameras)
    assert len(bare["cameras"]) == 17
    assert "slides" not in bare
    assert bare["cameras"][0]["offset_seconds"] is None
    assert manifest(audio, cameras, tmp_path / "slides.mp4")["slides"]["path"].endswith("slides.mp4")


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg required")
@pytest.mark.parametrize("camera_count,with_slides", [(1, False), (6, True)])
def test_native_import_analyze_review_export(tmp_path, camera_count, with_slides):
    try:
        root = tk.Tk()
    except tk.TclError:
        if require_display:
            raise
        pytest.skip("Graphical Tk session required (use Xvfb on Linux)")
    app = Studio(root, tmp_path)

    def ffmpeg(*args):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", *args],
                       capture_output=True, check=True)

    def wait():
        deadline = time.monotonic() + 60
        while app.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert not app.busy, app.log.get("1.0", "end")
        return app.log.get("1.0", "end")

    try:
        lav = tmp_path / "My lav.wav"
        original = tmp_path / "source.mp4"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=240:sample_rate=16000:duration=4", str(lav))
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=256x144:rate=12:duration=4",
               "-c:v", "libx264", "-an", str(original))
        names = [tmp_path / f"Camera {i}.mp4" for i in range(camera_count)]
        slides = tmp_path / "Slides video.mp4"
        for filename in names + ([slides] if with_slides else []):
            shutil.copyfile(original, filename)
        originals = {p: p.read_bytes() for p in [lav, *names] + ([slides] if with_slides else [])}
        with patch("tkinter.filedialog.askopenfilename", return_value=str(lav)):
            app.controls[0].invoke()
        if with_slides:
            with patch("tkinter.filedialog.askopenfilename", return_value=str(slides)):
                app.controls[1].invoke()
        with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(map(str, names))):
            app.add_cameras()
        assert len(app.grid.get_children()) == camera_count
        for index in range(camera_count):
            app.grid.selection_set(str(index))
            with patch("tkinter.simpledialog.askstring", side_effect=["main" if index == 0 else "side", "0"]):
                app.camera_options()
        app.analyze_button.invoke()
        assert app.busy
        assert "Continuous microphone: 4.00 seconds" in wait()
        assert ("slides" in json.loads(app.project.read_text())) == with_slides
        assert app.ready, app.log.get("1.0", "end")
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(names[0])):
            app.export_button.invoke()
        assert "Refusing to overwrite a source recording" in wait()
        assert app.ready
        output = tmp_path / "Rendered seminar.mp4"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(output)):
            app.export_button.invoke()
        wait()
        assert app.status.get() == "Export finished."
        assert stream_duration(output, "audio") == pytest.approx(stream_duration(lav, "audio"), abs=.12)
        assert all(p.read_bytes() == content for p, content in originals.items())
    finally:
        root.destroy()
