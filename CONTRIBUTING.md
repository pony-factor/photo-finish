# Contributing to Photo Finish

Start with the [product contract and roadmap](docs/ROADMAP.md). Keep the full microphone timeline, support any number of cameras, and test the same entry point a user runs. Do not upload footage, add automatic transcription or speech cuts, or include recordings or model weights without verified permission. Use generated fixtures when possible.

## Build and verify locally

Install Python 3.10 or newer and FFmpeg/ffprobe with `libx264`, then from the checkout:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e . pytest
python -m pytest -q
export SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
python -m pip wheel --no-deps --wheel-dir wheelhouse .
python scripts/check_release_wheel.py wheelhouse/*.whl
```

For a repeatable build, record the commit, Python version, exact build/runtime Python dependencies and FFmpeg version/build flags. Recreate that toolchain and retain the same `SOURCE_DATE_EPOCH` when comparing wheel hashes. The project wheel intentionally leaves Python, OpenCV, NumPy and FFmpeg to the user's installation. See [license and provenance](docs/THIRD-PARTY.md) before proposing a dependency or broader bundle.
