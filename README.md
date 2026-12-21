# Photo Finish

**A local, open-source, transcript-free automatic camera director for presentations.**

Input an arbitrary number of camera recordings, a separate lavalier/audio-master,
and optionally a recorded slides feed. Photo Finish analyzes vocal dynamics,
camera framing, visible faces, and movement, then switches views while preserving
every spoken word, filler, and pause. It's designed for *one speaker filmed from
multiple angles*, not round-robin switching between people.

## Product vision and roadmap

Photo Finish is designed as an **AI camera director for a single seminar presenter**:
give it any number of cameras (three is only an illustration), a continuous
lavalier microphone recording, and **optionally** a slides video or slide deck.
It should automatically classify viewpoints, align every recording to the
microphone, recognize expressive delivery and gestures, and select visually
composed camera angles. It should return to the main/front camera for emphasis
and use restrained, smoothly reframed side shots during extended explanations.
Slides can appear as full-screen or combined presenter/slide compositions when
helpful.

**Editing the picture is not editing the words:** no transcription, speaker
diarization, filler-word cuts, silence deletion, or forced shortening. The entire
lavalier recording must remain continuous across every video cut.

The present `main` implementation (v0.1 prototype) provides a Python/FFmpeg
CLI, a desktop import/analyze/export workflow, and **heuristic** editing, not a
fully trained cinematic AI director or a graphical timeline editor. See the [detailed, issue-linked roadmap](docs/ROADMAP.md) for
what is implemented, what is missing, design constraints, tests and release gates.

| Planned stage | What it delivers | Tracked issues |
| --- | --- | --- |
| **v0.2 — Reliable foundations** | Verified audio preservation, timebase-aware camera ingestion, drift-corrected sync, open-source licensing | [#2](https://github.com/pony-factor/photo-finish/issues/2), [#4](https://github.com/pony-factor/photo-finish/issues/4), [#3](https://github.com/pony-factor/photo-finish/issues/3), [#21](https://github.com/pony-factor/photo-finish/issues/21) |
| **v0.3 — Performance intelligence** | Camera-angle classification, transcript-free vocal emphasis, pose/gesture tracking, look-ahead shot direction | [#5](https://github.com/pony-factor/photo-finish/issues/5)–[#8](https://github.com/pony-factor/photo-finish/issues/8) |
| **v0.4 — Cinematic visuals** | Optional offline vision models, composed pans/zooms, cross-camera color matching | [#10](https://github.com/pony-factor/photo-finish/issues/10), [#9](https://github.com/pony-factor/photo-finish/issues/9), [#14](https://github.com/pony-factor/photo-finish/issues/14) |
| **v0.5 — Slides and audio** | Optional PDF/PPTX/video slides, picture-in-picture, reversible lavalier restoration | [#11](https://github.com/pony-factor/photo-finish/issues/11)–[#13](https://github.com/pony-factor/photo-finish/issues/13) |
| **v0.6 — Review/edit/export** | Drag-and-drop desktop studio, editable multicamera timeline and NLE interchange | [#15](https://github.com/pony-factor/photo-finish/issues/15)–[#17](https://github.com/pony-factor/photo-finish/issues/17) |
| **v0.7–1.0 — Production quality** | Apple Silicon acceleration, resumable renders and realistic audiovisual/editorial QA | [#18](https://github.com/pony-factor/photo-finish/issues/18)–[#20](https://github.com/pony-factor/photo-finish/issues/20) |

Each [feature issue](https://github.com/pony-factor/photo-finish/issues) includes
scope, dependencies and testable acceptance criteria. Issues are proposed
features, not promises of implementation or fixed release dates.

## Install

Requires Python 3.10+, FFmpeg and ffprobe available on your PATH.

```sh
python -m pip install -e .
```

## Desktop studio

After installing the project, run `photo-finish-studio` (or
`python -m photo_finish.studio`). It requires a graphical session and a Python
installation with Tk support (for example the `python3-tk` package on some
Linux distributions). The same local FFmpeg tools as the CLI are required.

Choose a separate lavalier track, multi-select one or more camera recordings,
and optionally add a recorded slides video. Select a camera to designate its
role or enter an explicit clock offset when scratch audio cannot be synced.
Analyze the recordings, review the sync output and proposed shots, and export
to a **new** MP4. **Preview shot…** shows a silent still from the primary source at
the selected shot’s start, with timeline and source times. It shows the source
picture, not the final crop, grade, overlays, or playback. Export retains the
full microphone track with cleanup disabled (the MP4 still encodes it as AAC).
Analysis and rendering run locally
without blocking the window. Originals are not edited.

The desktop studio does not yet implement drag-and-drop, motion playback,
timeline editing, resuming/cancelling a job, or a signed standalone installer.
Use **Save project copy…** to write a new local `.photo-finish.json` file
containing the source list and, after analysis, the editable cut plan. Open
it later to review and export without re-analyzing. Keep the source recordings
where they are, or move the file and media together with the same relative
layout. The project doesn't copy media or overwrite an existing file.
Changes to inputs invalidate the restored plan; changes to the picture plan in
JSON do not bypass the renderer's original timeline and lavalier checks.
The CLI remains available for advanced editing and render controls.

## Manifest example

Save as `seminar.json`, with source paths relative to the manifest:

```json
{
  "audio": "lav.wav",
  "cameras": [
    {"name": "front", "path": "front.mp4"},
    {"name": "profile", "path": "right.mp4"},
    {"name": "wide", "path": "wide.mp4"}
  ],
  "slides": {"path": "slide-capture.mp4", "offset_seconds": 0}
}
```

The camera array accepts **one or any larger number of angles**. Slides are
optional; omit the `slides` key when not needed. Slides currently need a
video capture, not a PDF or slide-deck import.

A camera's optional `role` can be `auto` (default), `main`, `side`,
`wide`, or `closeup`. The classifier tries to identify the most frontal,
centered, clear camera at the beginning. Profile views can defeat a simple
face detector, so manual role overrides are available.

Each camera's `offset_seconds` defaults to `null`, meaning synchronize its
scratch audio to the lavalier recording automatically. Use a number to override
sync; **positive** means the camera started later than the microphone. A
camera without scratch audio must have an explicit offset. The slide source
defaults to zero offset; set it manually if its recording starts later.

## Commands

```sh
photo-finish inspect seminar.json
photo-finish plan seminar.json -o seminar-plan.json
photo-finish render seminar.json -o seminar-final.mp4
# Change shot sources and boundaries in the generated plan JSON, then re-render:
photo-finish render seminar.json -o revised.mp4 --from-plan seminar-plan.json
# Disable optional mic cleanup while preserving the same cuts:
photo-finish render seminar.json -o unprocessed.mp4 --no-clean-audio
```

The renderer creates a sibling `*.plan.json` timeline unless `--from-plan`
is specified. All media stays on your machine. FFmpeg denoises and normalizes
the lavalier track without cutting it, even through silence or filler words.
Every shot is a video-only edit. The full microphone recording runs continuously.

## Directing behavior

- Analyze vocal loudness, emphasis, pitch changes, and conversational rhythm,
  **without** converting speech into text.
- Classify camera composition from sampled frames and select a preferred front
  camera; favor it for strong gestures, changes in delivery, and high movement.
- During extended visually and vocally steady periods, switch to other clear
  angles and apply subtle digital crop movement. Return to the main view as
  expression or visual movement rises.
- If slides are provided, notice image changes in their video feed and
  selectively display them; slides never become mandatory.
- Prefer comfortable shot lengths rather than cuts every fixed number of seconds.
- Never remove ums, silences, transitions in speech, or any other speech content.

This is an **initial heuristic/computer-vision implementation**, not a fully
trained semantic cinematography model. It detects frontal faces using OpenCV
and uses DSP features of voice; it does not yet recognize complex body-language
meaning, understand slide semantics, import PowerPoint/PDF, or guarantee
director-quality results for every recording. Source coverage must extend across
the microphone recording; the program refuses to silently delete uncovered audio.

## Development

```sh
python -m pip install -e . pytest
python -m pytest -q
```

Dependencies: NumPy, OpenCV (bundled Haar detector), and the system FFmpeg
executables. No hosted API or transcription service.

### Editing a saved plan

Keep the plan's microphone path and duration unchanged. Shots must cover the microphone timeline in order from zero through its last sample, with no gaps or overlaps. Use seconds for visual cuts and source offsets. A positive offset means that source starts after the microphone; a negative offset means it started earlier. Each shot must fit inside the selected camera or slide video stream.

`photo-finish render PROJECT --from-plan EDIT.json -o OUTPUT.mp4 --no-clean-audio` disables microphone effects while still encoding the entire microphone stream to AAC. Changing a visual cut does not change which microphone samples are included. Output is published only after both streams pass their duration checks.

### Inspecting media and coverage

Run `photo-finish inspect PROJECT --json` to see the selected microphone and video streams, stream time bases, start timestamps, frame rates, rotation, pixel aspect ratio, color metadata and known camera coverage. Cameras without an explicit offset are reported as awaiting scratch-audio alignment: “uncovered by aligned cameras” is not proof of missing footage while alignment is pending. Slides are listed separately and never count as a replacement for camera coverage.

A camera or slide source can declare `"unavailable": [[12.4, 14.6]]` for a damaged or absent interval on its own source clock. Intervals must be sorted and nonoverlapping. The director switches to a covering camera at the boundary; an edited plan cannot use the unavailable footage.

Add `--verify-decode` to the inspect command for a full local decode check of the selected microphone and camera streams. It can take as long as decoding the recording, but writes no output media. Metadata inspection alone cannot detect all damaged packets. The JSON report includes each video's seek origin relative to its container. Manual offsets refer to the first video frame; automatic alignment accounts for any difference between the starts of the camera's scratch-audio and video streams.

Automatic synchronization compares short scratch-audio windows across each recording and reports the estimated offset, drift in milliseconds per hour, match confidence, and number of usable windows. It warns and uses offset-only alignment if the matches do not span enough time to measure drift. Conflicting reliable matches require manual correction rather than guessing through a recording interruption. Silence and repeated audio are not reliable sync references. No speech recognition runs.

For a camera without usable scratch audio, set `offset_seconds` from a known visual cue. With two known points, also set `time_scale` to the elapsed microphone time divided by the elapsed camera time, between 0.995 and 1.005. The edit plan stores each camera's separate time map. Only camera video is retimed; the microphone track remains continuous and unchanged by synchronization.

License: [GNU AGPL v3 or later](LICENSE). See [third-party provenance](docs/THIRD-PARTY.md) and [contribution and build instructions](CONTRIBUTING.md).

Use `photo-finish plan PROJECT --explain-roles` to see opening camera evidence and the reason for each role on stderr. Photo Finish samples five points in each camera’s first available opening segment and uses OpenCV’s bundled frontal and profile classifiers. Opening labels stay fixed during the edit. Confidence describes agreement in those samples, not calibrated identity or accuracy; a feed with insufficient evidence is labeled as an uncertain alternate. Set the camera’s `role` in the manifest to override the result. The detector does not infer the physical left/right position of a camera or identify people.


### Inspect acoustic decisions

Run `photo-finish plan project.json --explain-prosody -o edit.json` to emit a JSON
line of acoustic features to stderr while writing the normal editable plan.
The report includes time in seconds on the original lavalier clock, RMS level,
voicing confidence and fraction, pitch in Hz, pitch range in semitones,
intensity range in dB, rhythmic energy peaks per second, emphasis, and release.
Peaks are an energy-envelope measure, not words or syllables. The detector runs
offline and never transcribes or edits the recording. Music, interfering voices,
and some noisy inputs can produce misleading features; the scores are not a
guarantee of editorial quality.


To inspect visual evidence, add `--explain-motion` to `photo-finish plan`.
The JSON report gives the sampled timeline time, camera, motion score,
tracking confidence, and whether visual evidence raised front-camera priority.
Motion is estimated around a detected face after compensating for consistent
background motion. If tracking is unreliable or the frame is too tightly
cropped, the director falls back to its audio and shot-timing rules. This is
not pose estimation or hand-gesture recognition.

New plans include an optional machine-readable `reason` on each timecoded shot. The director looks ahead at up to two cut points within four seconds for local acoustic emphasis or confident motion on the main camera. It can return to the main angle before an upcoming peak without trimming the lavalier track. Older plans without reasons still load; these are heuristic decisions, not a measure of editorial quality.

### Edit an optional side-camera move

New plans leave main and slide views steady. A side or close-up shot of at
least five seconds can contain `"crop_x": [0.30, 0.45]` when two face samples
support a modest horizontal move. Those two positions are fractions of the
available horizontal crop margin (0.25–0.75). The renderer adds up to 8%
scale for the move, easing in and out across the shot. Delete `crop_x` or set
it to `null` to hold the framing. Keep `gentle_pan` false with a crop path;
older plans with `gentle_pan: true` still render as before.

The automatic path is a conservative face-based estimate, not hand or body
tracking. If the face is off-center, missing, or moves too far between samples,
the director holds the shot. A different output aspect ratio can still affect
framing, so preview the result before export.

### Disable camera vision or inspect cuts

Use `photo-finish plan project.json --vision off --explain-cuts -o edit.json`
for a deterministic fallback that skips camera analysis and loads no camera
classifiers. It still uses local lavalier prosody, declared camera roles,
coverage, and simple slide-change checks. The default `opencv` mode uses
bundled classifiers. Neither mode downloads additional weights or calls a
hosted model. FFmpeg and the declared Python dependencies must already be
installed.

`--explain-cuts` prints a JSON line to stderr for the cuts actually selected:
the available cameras, the selected source, local signals, and the reason.
Missing visual evidence is `null`, not a confidence score of zero. Voice
periodicity and motion confidence are heuristic measurements, not calibrated
probabilities. Edit a plan's shots to override decisions, then render it with
`--from-plan`; rendering a saved plan does not rerun the director.

Python callers can pass a local context-managed `CameraVision` implementation
to `make_plan` using `vision_factory`. The editor does not import external
providers from project files or download model weights. A future provider
should document its version, data and license, resource needs, and fallback
behavior before distribution.

### Import a static PDF deck

With FFmpeg and Poppler (`pdfinfo` and `pdftoppm`) installed locally, create a timing file with one-based page numbers and start times in seconds:

```json
{"duration_seconds": 60, "slides": [{"page": 1, "at_seconds": 0}, {"page": 3, "at_seconds": 22.5}]}
```

```sh
photo-finish import-slides deck.pdf timing.json -o slides.mp4 > slide-provenance.json
```

Set `"slides": {"path": "slides.mp4", "offset_seconds": 0}` in the project manifest to align the recording with the beginning of the microphone timeline. Times snap to the nearest frame at the chosen frame rate (default 30); the last page stays visible until the specified duration. The JSON report records the PDF's SHA-256 and the exact, end-exclusive frame range for each page. The PDF stays unchanged, and the command refuses to replace an existing MP4. Set `--width` and `--height` to adjust the output canvas; pages are letterboxed rather than stretched.

For PowerPoint, export a PDF first. Static imports cannot reproduce builds, animations or media; use a recorded slide feed for those. Both formats are optional, and neither requires transcription.

### Choose a slide layout

For an automatically generated plan, use `--slide-layout full` (default), `pip` for a presenter inset, `split` for slide and camera panels, or `off` for speaker-only. These options do not change the microphone. When no single camera covers an entire slide shot, the automatic plan falls back to a full slide for that shot.

When editing a saved plan, add `"slide_layout": "pip"` or `"slide_layout": "split"` and `"presenter_source": "front"` to a slide shot, substituting a camera that covers that shot. To show the slide alone, omit both fields. Side-by-side keeps the entire slide visible; choose it if an inset would cover slide content.

### Compare microphone cleanup

Render the same saved plan with `--audio-profile gentle`, `standard` (default), or `off` (equivalent to `--no-clean-audio`). The gentle setting uses less noise reduction and a lower high-pass cutoff. Both processed profiles aim for −16 LUFS and −1.5 dBTP before AAC encoding. Those are targets, not guarantees for every clip. Off still encodes AAC without applying cleanup.

Add `--audio-report` to measure the source and final encoded audio and print their integrated LUFS and true peak as JSON to stderr. An unmeasurable value, such as the integrated loudness of silence, is reported as `null`. The report flags a source peak at or above 0 dBTP for listening review; it cannot determine or repair pre-existing clipped samples. All modes keep the complete recording, and none change the camera edit.


### Optional manual camera matching (SDR)

To reduce a visible jump between matching camera views, add a camera-only
`"grade": {"luma": 8, "cb": -3, "cr": 2, "contrast": 1.03}` object to that
camera in the project JSON. Omit it on the reference camera. Adjust in a small
test export at a cut: `luma` lifts or lowers brightness (±24 code values),
`cb` shifts blue/yellow and `cr` shifts red/cyan (each ±16), and `contrast`
scales contrast around the luma midpoint (0.8–1.2). Unspecified values are
neutral. The same correction applies to every shot from that camera, including
the camera pane of slide layouts, without modifying slides or the source files.

Non-neutral grading requires explicitly tagged limited-range Rec.709 SDR.
Grading refuses HDR, missing tags, and incompatible metadata rather than
guessing or applying another tone map. This is manual calibration, not automatic
skin-tone matching, HDR delivery, or correction for lighting changes mid-shot.
