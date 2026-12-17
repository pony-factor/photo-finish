# Audiovisual regression and editorial review

Run `python scripts/check_av_corpus.py` in the installed Photo Finish environment with FFmpeg and ffprobe on PATH. CI runs the same command. It generates the recordings and deletes them after the run; nothing is downloaded, transcribed, or uploaded.

The gate plans and exports one-, three-, and six-camera projects through the CLI. The multi-camera inputs have staggered starts, different frame rates and aspect ratios, and the six-camera cut includes a narrow slide. Each output is checked at known cut positions, including the letterboxed slide edge. The decoder must produce identical audio samples across all three edits and against an independent, full-length AAC encoding of the lavalier, including the low-energy intervals; decoded duration has an AAC frame tolerance. Source hashes must remain unchanged. The JSON report includes observed render time for context, not a performance threshold. Compare elapsed times only on the same machine, with the same FFmpeg build and settings.

## Separately evaluate real edits

Generated color cards cannot assess presenter visibility, motion matching, intelligibility, slide legibility, or whether automatic cuts are well timed. Before treating the director as ready for general footage, use consented recordings with documented redistribution rights and a human reference edit. Keep any private recordings out of Git and CI. Record the app version, FFmpeg build, source frame rates, cue timestamps and declared camera roles alongside each result. Review the automatic plan and the reference independently.

| Check | Record |
| --- | --- |
| A/V alignment | Measure the offset at a shared visible/audible cue near the start, middle and end. Mark scenes with no verifiable cue as unmeasurable. |
| Audio authenticity | Listen through a pause, filler and quiet sentence; report any missing words, duplicate audio, or visible interruption at a cut. |
| Camera selection | Mark the timestamp and reason for each distracting or mistimed cut. Track whether the presenter stays visible and visually important actions are kept in frame. |
| Slide readability | Verify required slides appear and can be read at delivery size. Include a no-slide case. |
| Editorial comparison | Rate framing, pacing and continuity on a 1–5 scale against the reference. A 1 loses key information; a 3 is usable with edits; a 5 requires no material correction. Record reviewer comments rather than treating a single rating as validation. |

[#19](https://github.com/pony-factor/photo-finish/issues/19) remains open for a rights-cleared real corpus and measured human review.
