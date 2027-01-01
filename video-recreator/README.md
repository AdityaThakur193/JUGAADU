# vrec: the full guide

This is the detailed guide to the tool behind Jugaadu. Start with the [main README](../README.md).

Turn any reference video (YouTube, Instagram, X, Vimeo, ... or a local file) into an
**editable, beat-synced timeline template** for DaVinci Resolve.

> Work stopped on 2 January 2027. Milestones 1-8 are built (ingest, analysis, clip mapping, Resolve export, local API,
> assistant skill, v2 estimates). The FCP7 XML import was confirmed in DaVinci Resolve 21
> (free, Windows) on an 84 s vertical reel: 82 clips, 2536 frames, 204 markers, 720x1280 at
> 30 fps, no offline media, all equal to what vrec wrote.

## Setup (Windows 11)

```powershell
winget install Gyan.FFmpeg          # ffmpeg + ffprobe (open a new terminal afterwards)
python -m pip install --user uv     # or: winget install astral-sh.uv
cd video-recreator
python -m uv sync                   # creates .venv with all dependencies
```

YouTube downloads need a JavaScript runtime for yt-dlp. vrec uses Deno, Node or Bun,
whichever is installed (Node is enough).

## Easiest: the web page (DaVinci Resolve)

1. Double-click **`Start vrec.cmd`** in this folder. A window opens (keep it open) and your
   browser shows http://127.0.0.1:8765.
2. Paste a link (YouTube, Shorts, Instagram, X, Vimeo...) or choose a video file. Optionally
   choose your clips folder (remembered) and, under Options, a part of a long video, e.g.
   `00:30-01:10`.
3. Click **Cut my clips** and watch the match: getting the reel, finding the cuts, fitting your
   clips, making the timeline. **Watch the preview** appears when it's done.
4. DaVinci Resolve opens by itself ("Open Resolve when ready"). Open or create a project,
   then click **Workspace > Scripts > vrec_import_latest**: the timeline and all clips appear.

That last click can't be automated: Resolve's free version doesn't let other programs
control it, and its scripts can only run from its own menu. The page sets that menu script
to the job you just made. For an older one, open it under Earlier edits and press
**Open DaVinci Resolve**.
If the script isn't listed, restart Resolve once, or use File > Import > Timeline and pick
the `timeline.xml` listed under Files and details.

The page only answers on this PC (127.0.0.1) and refuses requests forged by other
websites. Instagram and other login-walled sites need "Use my login from" set to your browser.
A 15 s YouTube Short took about 70 s end to end here. "Only this part" of a long YouTube video
can download slowly (a 30 s part of a 10 min video took about 7 minutes), because YouTube
throttles the range requests yt-dlp makes for it.

Cuts: black (or flat) bars around the picture are found first and left out of every
measurement. A cut is a one-frame jump after which the picture's outlines no longer match, so
flashes, shadows, exposure changes and jolts don't count. Transitions without a single jump
(dissolves, fades, wipes, slides, zooms, blurs) are found by checking that nothing of the old
picture is left a moment later, while the shots on both sides stay themselves.

Measured on reels with known cuts that the settings were *not* tuned on, built from real phone
footage in nine formats (9:16, 16:9, 4:5, square; 24, 25, 30 and 60 fps; black bars, white
frames, blurred backgrounds, text in the bars, dark concerts): 205 of 206 hard cuts found, 3
false. For ten kinds of transition: 68 of 80 found, 8 false. Weak spots: slow dissolves (0.8 s)
between short shots, and footage that is itself very shaky. In an edit with photos laid over
moving clips, a clip changing behind a photo may or may not count as a cut.

What it can't judge: whether a moment is a *good* one. It measures pixels, so it can't tell a
great smile from a dull one, a road filmed through a windscreen from any other road, or a frame
that is sideways. Expect to swap a few clips in Resolve.

## Quick start (command line)

```powershell
# one shot: fetch -> analyze -> map your clips -> export
python -m uv run vrec run "https://youtu.be/..." --clips "D:\my clips" --to resolve,preview
python -m uv run vrec run --input "D:\reference.mp4" --clips "D:\my clips" --to resolve
```

Output lands in `workdir\<job_id>\exports\`: the timeline and its `HOW_TO_IMPORT.md` in
`fcp7xml\`, the quick look in `preview\`.
Without `--clips` the timeline is cut from the reference itself (a structure-only template).

## Step by step

```powershell
# from a link
python -m uv run vrec fetch "https://www.youtube.com/watch?v=..."
# only part of a long video
python -m uv run vrec fetch "https://youtu.be/..." --section 00:30-01:10
# Instagram and other login-walled sites
python -m uv run vrec fetch "https://www.instagram.com/reel/..." --cookies-from-browser edge
# a local file
python -m uv run vrec fetch --input "D:\clips\reference.mp4"

python -m uv run vrec analyze <job_id> --debug-plot   # -> blueprint.json (+ debug_plot.png)
python -m uv run vrec show <job_id>      # job state
python -m uv run vrec probe some.mp4     # what ffprobe sees
```

Every job lives in `workdir/<job_id>/`:

| File | What |
|---|---|
| `source.mp4` | normalized source: constant frame rate, rotation baked in, H.264 + AAC |
| `job.json` | job state, source metadata, normalization report, warnings |
| `log.jsonl` | one line per stage event (start/done/skipped/failed, timings, params) |

The job id comes from the input, so running the same command again skips the
finished work. Add `--force` to redo it.

### Analysis (`vrec analyze`)

Writes `blueprint.json`: cut points (frame-exact), shot lengths, BPM + beat grid, estimated
downbeats, energy curve, word-level speech with caption lines, sections and stats. The mode
(`music-edit` / `talking-head` / `long-form`) is detected automatically; `--mode` overrides it.

| Option | Use |
|---|---|
| `--debug-plot` | `debug_plot.png`: waveform, beats, cuts (orange = on beat, red = off), energy, sections |
| `--whisper-model medium` | better captions (default `small`; `large-v3` is best but slow on CPU) |
| `--language hi` / `en` | skip auto-detect. `en` on Hinglish gives roman-script output |
| `--no-speech` | skip transcription (much faster) |
| `--stems` | separate music and voice with Demucs first: beats from the music, captions from the voice (optional extra, see below) |
| `--force` | recompute; otherwise each step is cached in `analysis/` |

Whisper runs on the CPU by default. For an NVIDIA GPU, install the CUDA libraries
(`python -m uv pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`) and set
`$env:VREC_WHISPER_DEVICE="cuda"`. All thresholds are in `src/vrec/config.py`.

### Clip mapping (`vrec map`)

```powershell
python -m uv run vrec map <job_id> --clips "D:\my clips" [--seed 3] [--snap/--no-snap] [--fit fit]
```

Writes `mapping.json`: one placement per shot slot, with clip, in/out point (in the clip's
own frames), speed, fit mode and the reason it was chosen. Rules:

- Every moment of every clip is scored for blur, shake, darkness, blown-out light and empty
  frames (ceilings, walls). Each slot gets the cleanest moment, preferring colourful ones and
  motion that matches the reference shot. The opening and the longest slots choose first.
- No clip is reused until every usable clip has been used, and never twice in a row. Scenery
  that was already shown counts against a clip, even when it's in another file.
- vrec says so when there are fewer usable clips than shots, and which clips it avoided.
- Subfolders are searched too.
- A clip a bit short for its slot is slowed down (never below 0.8x for that reason); shorter ones are skipped.
- `music-edit`: cuts within 3 frames of a beat are snapped to it (a slot never shrinks below
  6 frames). `--snap/--no-snap` overrides.
- `talking-head`: the longest clip (or `--aroll "<name>"`) plays continuously on V1, with
  B-roll inserts (up to 2 s) on V2 at every second cut.
- Clips of a different shape are cropped to fill (`--fit fit` letterboxes instead).
- Same `--seed`, same mapping. Clip probing is cached in `workdir/clip_index.json`, shared by all
  jobs, so only new clips are measured (on the graphics card when it's an NVIDIA one).
- `--bars` keeps the reference's black bars; without it the edit is full screen. In Resolve the
  bars are their own track, which you can switch off.

### Export (`vrec export`)

```powershell
python -m uv run vrec export <job_id> --to resolve,preview
python -m uv run vrec exporters     # list them
```

| `--to` | Output | For |
|---|---|---|
| `resolve` (`fcp7xml`) | `timeline.xml` (FCP7 XML), `captions.srt`, `beats.csv` | DaVinci Resolve |
| `preview` | `preview.mp4`, 540p, with zooms, fades, transitions, colour match, bars and captions drawn in | a quick look |

The timeline has V1 (your clips), V2 (B-roll inserts, or empty for titles), A1 (the
reference audio) and markers: `B` = beat, `DB` = downbeat, `S<n>` = section start. Each
exporter checks its own output (frame counts, durations, reparse) and prints `ok`/`FAIL`; one
failing exporter doesn't stop the others. The exit code is 1 if any failed.

## Import checklist

vrec can check its files but not Resolve itself, so tick these after the first import
(`exports\fcp7xml\timeline.xml`).

- [ ] **File > Import > Timeline...**, pick `timeline.xml`; keep "Automatically import source
      clips" ticked.
- [ ] The timeline has the reference's size and frame rate (e.g. 1080x1920, 29.97).
- [ ] V1 clip count and the end timecode match `HOW_TO_IMPORT.md`.
- [ ] No red (offline) clips; otherwise **Relink Selected Clips** to your clips folder.
- [ ] Markers sit on the beats (play a few seconds with the audio).
- [ ] Clips of another shape fill the frame (Project Settings > Image Scaling > *Scale full
      frame with crop*).
- [ ] Slowed clips (listed in `HOW_TO_IMPORT.md`) play at the stated speed.
- [ ] **File > Import > Subtitle...** `captions.srt` lines up with the speech.
- [ ] Optional automatic check: run `vrec resolve-script` after each export (it writes the
      newest timeline path into the script); in Resolve **Workspace > Scripts >
      vrec_import_latest** imports it; then `vrec check-resolve <job_id>` compares counts,
      length, size and markers. Resolve's free version has no external scripting, and
      Resolve 21 runs scripts in a sandbox without file access, so the report travels by
      clipboard. If the clipboard copy is blocked too, open **Workspace > Console**, copy
      the `VREC_REPORT ...` line, and run `vrec check-resolve <job_id> --paste`.

## Local API

```powershell
python -m uv run vrec serve            # http://127.0.0.1:8765, docs at /docs
```

| Call | What |
|---|---|
| `POST /jobs` | JSON with `url` or `input` (a path), plus optional `clips`, `to`, `mode`, `section`, `no_speech`, `stems` (needs the `stems` extra), `seed`, `snap`, `fit`, `aroll`, `language`. Returns `202 {"job_id": ...}`. |
| `GET /jobs/{id}` | `state` (queued/running/done/failed), current step, per-stage status, warnings, exporter checks, file list |
| `GET /jobs/{id}/files/{path}` | one file from the job folder, e.g. `exports/fcp7xml/timeline.xml` |
| `GET /jobs` | recent jobs |
| `GET`/`PUT /settings`, `POST /pick`, `POST /jobs/{id}/open`, `POST /jobs/{id}/resolve`, `POST /resolve/launch` | desktop helpers used by the page (only when bound to localhost) |

One background worker runs jobs one at a time. There's no authentication: keep it on
127.0.0.1 (the default). Requests other than GET must send the header `X-Vrec: 1` (the page
does), and a foreign `Host` header is refused, so other websites can't drive it.

## Claude skill

`skill/SKILL.md` lets Claude take a pasted link, and your clips folder, run
`vrec run`, and report what was made and what failed. Copy the `skill` folder to
`%USERPROFILE%\.claude\skills\vrec\` (Claude Code) or upload it as a skill.

### v2 estimates (always labelled as estimates)

These describe what the reference does that vrec doesn't rebuild. They go into
`blueprint.json` and the "Reference hints" section of `HOW_TO_IMPORT.md`. They never change
the clip mapping.

- **Speed** (per shot, `speed_estimate`): slow motion made by repeating frames (e.g. every
  frame twice = about 0.5x), held/frozen frames, and possible speed ramps (motion that
  steadily speeds up or slows down through a shot, from optical flow). It can't see slow
  motion made by frame interpolation, and it can't tell a fast pan from a sped-up slow pan,
  so treat ramps as hints. If most moving shots (60%+) repeat the share of frames that a
  frame-rate conversion to this video's fps would (24 -> 30 fps = 20%, 30 -> 60 fps = 50%),
  that's treated as normal speed; any other widespread repeat share is reported as slow
  motion, with a note that it could be a conversion. On a real
  84 s music edit it flagged 11 of 82 shots as possible ramps; two spot-checked by eye
  looked plausible (an ease into a hold, a fast whip), but there is no ground truth.
- **Caption style** (`caption_style`): where burned-in captions sit (top/middle/bottom),
  how tall a line is, and whether the text is light or dark. Static logos and watermarks
  are ignored; busy footage with no captions gives no estimate. The preview places its
  captions the same way only when confidence is high.
- **Sections**: chapters from YouTube or from the file's own chapter list become the
  sections (titled markers `S1: <chapter>`). Jobs fetched before chapter support have no
  chapters saved: run `vrec fetch ... --force` once to pick them up. Without chapters, sections split where energy
  or cut pace changes, and each split moves up to 2.5 s to a cut inside a speech pause,
  a speech pause, or a cut that isn't mid-word.
- **Stems** (`--stems`): Demucs (htdemucs) splits the audio first. It needs PyTorch, so it's
  an optional extra: `python -m uv sync --extra stems`. It downloads about 80 MB of model weights on first use
  and is slow on CPU: on an 84 s video, separation took between about 1 and 5 minutes on
  the development laptop depending on what else was running (timings there were noisy).
  The stems are cached in `analysis/stems/`, so later runs skip Demucs.

### Style: copying more than the cuts

`vrec run`, `vrec map` and the web page also measure the reference's style against your clips
(`style.json`; `--no-style` turns it off). All of it is estimated from pixels:

| What | How it's found | In Resolve (menu script) |
|---|---|---|
| Lyrics / captions | Whisper, left out when it is only guessing; if it hears almost nothing over strong music and the `stems` extra is installed, it listens again to the separated vocals | subtitle track |
| Transitions | flash, fade through black, or frames that really are a mix of both shots | Additive, Dip To Color or Cross Dissolve |
| Fade from / to black | brightness at the start and end of each shot | Fusion brightness ramp |
| Zoom | features tracked through each shot; driving or walking forward isn't a zoom | Fusion Transform ramp |
| Slow motion | repeated frames (medium confidence only, down to 0.4x) | clip speed |
| Colour | brightness and colour statistics per shot, moved part of the way | LUT on node 1 |

Black or flat reference shots give no colour match. A continuous talking-head take gets one
colour match and no zooms or speed changes. With no clips folder nothing is added, because the
reference footage already has its own style. Text design and animation, overlays, light leaks
and plugin effects can't be recovered from a finished video.

The Resolve script leaves a yellow "vrec style" marker that lists what worked, and saves check
frames plus the timeline as Resolve built it in `exports\fcp7xml\resolve_proof\`.
One frame's file name there gives the result (`result_zooms4_luts4_...`).

Confirmed in DaVinci Resolve 21.2 (free, Windows) on a 15 s Short with 5 phone clips, by
comparing Resolve's exported frames with the original clips: all 4 fades in place and black at
the cut, clips filling the frame, zooms within 0.04x of the plan, and colours matching the LUTs.
Subtitles, and the fades and black bars added on 1 January 2027, are not confirmed in Resolve
yet.

### Long videos

Beat tracking computes the onset envelope in 5-minute chunks (15 s overlap) and then tracks
beats once over the whole envelope, so there are no seams. Only the spectrogram is chunked:
the waveform itself (22 kHz mono) is still loaded whole, which is roughly 0.6 GB per hour of
audio. A 6-minute synthetic test file peaked at about 0.5 GB of Python allocations and took
50-190 s without transcription on the development laptop (noisy; the v2 speed and caption
estimates add about 18 s of that). Whisper processes long audio on its own.

### Normalization

The source is stream-copied (fast, lossless) when it's already clean. It's re-encoded
(`libx264 -crf 18`) when it has a variable frame rate, a rotation flag, a non-H.264 codec
or pixel format, or when `--section` trims a local file. The reasons are printed and
saved in `job.json`.

### What's refused

DRM streaming services (Netflix, Prime Video, Hotstar, ...) fail right away. vrec never
tries to get around copy protection.

## Development

```powershell
python -m uv run pytest              # offline tests (fixtures generated with ffmpeg)
python -m uv run pytest -m network   # also hits YouTube (Big Buck Bunny, CC-BY)
python -m uv run pytest -m slow      # real Whisper run on Windows TTS speech
python -m uv run ruff check .
python -m uv run mypy
```

Tests write Resolve-check state to a temp folder (`VREC_STATE_DIR`), not your `~/.vrec`.

### Dependencies added beyond the build prompt

`uvicorn` (runs the FastAPI app for `vrec serve`) and, for development only, `httpx`
(FastAPI's test client). Optional extra: `demucs` (`--extra stems`, which pulls in PyTorch). PyAV (`av`) is used for fast frame counting; it
comes in with faster-whisper, and vrec falls back to ffprobe without it.

## Usage note

For personal use: study an edit's **structure** and rebuild it with your own footage.
Don't bulk-scrape or re-upload other creators' videos or audio. Reusing original audio
can get your video muted or claimed.
