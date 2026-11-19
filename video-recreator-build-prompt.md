# Build Prompt: Video Recreator (any reference video → editable timeline in any editor)

> Paste everything below as the opening prompt in an empty repo (Claude Code / Antigravity / Cursor).
> Rename "Video Recreator" / `vrec` to your own tool name before pasting if you want.

---

## Role

You are a senior Python backend engineer who understands video editing. Build a working, tested tool one milestone at a time. Prefer simple, deterministic, inspectable code. **Never use an LLM for timing math.** Beat, cut, frame and duration calculations must be plain code.

## What we are building

A tool that takes a **link from any supported platform** (YouTube, Instagram, X, Facebook, Vimeo, etc.) **or a local video file**, of **any format** (vertical reel/short, horizontal YouTube video, square, montage, vlog, ad, talking head), and:

1. Downloads it.
2. Analyses its **edit structure**: cut points, shot durations, music BPM and beat grid, energy curve, spoken words with timings, and an estimated speed per shot.
3. Saves the analysis as one readable **`blueprint.json`**.
4. Maps **my own clips** onto the blueprint's shot slots and snaps cuts to the beat.
5. Exports the result for **whatever editor I use**, through pluggable exporters:
   - **Premiere Pro / DaVinci Resolve**: FCP7 XML (xmeml)
   - **Final Cut Pro**: FCPXML
   - **OTIO**: `.otio` (for Kdenlive, Resolve and others that read it)
   - **Clip pack** (universal, for **Microsoft Clipchamp** and any editor that can't import timelines): clips already trimmed to the exact slot lengths, numbered in order, plus the audio track, captions and a beat list
   - **CapCut**: draft folder via `pycapcut` (unencrypted draft format only; mark it experimental)
   - **MP4 preview**: low-res ffmpeg render
6. Runs from a CLI, a local API, and a Claude skill.

The output is a **beat-synced editable template with captions** that I finish by hand. It is **not** a pixel-perfect clone. Do not try to recreate text animations, transitions, colour grades or separate sound effects in v1.

## Video modes

Detect the mode automatically (and allow `--mode` to override it). The mode changes the defaults:

| Mode | Detect when | Behaviour |
|---|---|---|
| `music-edit` | strong beat, low speech share | beat snapping on, clip slots are the main output |
| `talking-head` | high speech share, few scene changes | captions + jump-cut map; clip slots used as B-roll inserts at cut points |
| `long-form` | duration > 3 min | process in chunks; output chapters/sections + pacing stats; mapping optional |

Speech share = words × average word duration / total duration. Put every threshold in `config.py`.

## Tech stack (stick to this unless you explain why)

- Python 3.11+, `uv`
- **Platform: Windows 11 first.** Install ffmpeg with `winget install Gyan.FFmpeg`. Use `pathlib` everywhere. Call subprocesses with list arguments (never `shell=True`) so paths with spaces work. The README must include the Windows setup steps.
- CLI `typer`; API `FastAPI` (milestone 6)
- Download: `yt-dlp` with `--cookies <file>` and `--cookies-from-browser <browser>` support; `--input file` always works
- Media: system `ffmpeg`/`ffprobe` via `subprocess` (no moviepy in the core path)
- Beats: `librosa` (beat_track, onset_strength); keep a backend interface so `madmom` can be swapped in
- Cuts: `scenedetect` (ContentDetector, with AdaptiveDetector as a fallback)
- Speech: `faster-whisper`, `word_timestamps=True`; language auto-detect (must handle Hindi/Hinglish)
- Timeline: `opentimelineio` + `otio-fcp-adapter` (FCP7 XML) and `otio-fcpx-xml-adapter` (FCPXML). Prefer the adapter; write FCPXML by hand only if the adapter output fails the reparse test, and say why.
- CapCut: `pycapcut` (behind an optional extra: `uv add --optional capcut pycapcut`)
- Models: `pydantic` v2
- Quality: `pytest`, `ruff`, `mypy --strict` on core modules

## Repo layout

```
video-recreator/
  pyproject.toml
  README.md
  src/vrec/
    cli.py
    config.py                # thresholds + defaults, each commented
    models.py                # Blueprint, Shot, Beat, Word, Slot, Mapping, Job
    ingest/download.py       # yt-dlp wrapper, cookies, platform detection
    ingest/normalize.py      # VFR → CFR, rotation fix, audio stream check
    ingest/probe.py
    analyze/audio.py         # wav, BPM, beats, downbeats, onsets, energy
    analyze/shots.py         # scene detection → shots
    analyze/speech.py        # whisper words + caption line grouping
    analyze/speed.py         # per-shot speed estimate (v2)
    analyze/mode.py          # music-edit / talking-head / long-form detection
    analyze/blueprint.py
    assemble/clip_index.py   # probe my clips + motion-energy score
    assemble/mapper.py       # slot assignment + beat snapping
    export/base.py           # Exporter protocol + registry
    export/xml_fcp7.py       # Premiere / Resolve
    export/fcpxml.py         # Final Cut Pro
    export/otio_file.py
    export/clip_pack.py      # Clipchamp / universal
    export/capcut.py         # experimental
    export/preview.py
    jobs/runner.py           # stage orchestration, resume, logging
    api/main.py
  skill/SKILL.md
  tests/ (fixtures generated in conftest with ffmpeg)
  workdir/  (gitignored)
```

Per job: `workdir/<job_id>/{source.mp4, audio.wav, blueprint.json, mapping.json, exports/<exporter>/..., log.jsonl}`.

## blueprint.json (v1)

```json
{
  "version": 1,
  "source": { "platform": "youtube", "url": "...", "title": "...", "path": "source.mp4",
              "fps_rational": [30000, 1001], "width": 1920, "height": 1080,
              "aspect": "16:9", "duration_s": 212.4 },
  "mode": { "value": "music-edit", "detected": "music-edit", "speech_share": 0.08 },
  "audio": { "bpm": 122.4, "beats_s": [], "downbeats_s": [], "onsets_s": [],
             "energy": { "hop_s": 0.05, "values": [] } },
  "shots": [ { "index": 0, "start_frame": 0, "end_frame": 29, "duration_s": 0.97,
               "nearest_beat_s": 0.97, "beat_offset_ms": 0, "motion_energy": 0.42,
               "speed_estimate": { "value": 1.0, "confidence": "low" } } ],
  "words": [ { "text": "kabhi", "start_s": 0.31, "end_s": 0.55 } ],
  "caption_lines": [ { "text": "...", "start_s": 0.31, "end_s": 1.6 } ],
  "sections": [ { "start_s": 0, "end_s": 45.2, "label": "intro", "avg_shot_s": 1.2 } ],
  "stats": { "shot_count": 18, "avg_shot_s": 0.82, "cuts_on_beat_pct": 77.8 }
}
```

Rules:
- **Frames are the source of truth**, with rational fps (handle 29.97/23.976 correctly). Seconds are for display only.
- A cut counts as on the beat if it is within ±2 frames of one.
- Caption lines: at most about 5 words or 1.8 s each, and break on pauses longer than 250 ms. Use wider lines for 16:9.
- Sections (long-form): split on energy/pacing changes. Labels are optional and descriptive only.

## Clip mapping (assemble/mapper.py)

- Probe my clips and compute motion energy (mean frame difference on a downscaled sample).
- Each shot becomes a slot. Greedy and deterministic with `--seed`:
  1. Match motion energy (high to high, calm to calm).
  2. A clip must cover the slot; take its most active window. If it's short, allow at most a 1.25× slow-down and log it.
  3. Don't reuse a clip until all have been used, and never the same clip twice in a row.
- Snap cuts to the nearest beat within ±3 frames, never shrinking a slot below 6 frames.
- Handle aspect mismatch: record a `fit` mode per clip (`fill`/`fit`/`crop-center`). Exporters apply it where the format allows; the clip pack crops with ffmpeg.
- Write `mapping.json`: slot → clip, in/out frames, speed, fit, and the reason it was chosen.

## Exporters (export/)

A shared `Exporter` protocol: `name`, `file_types`, `export(blueprint, mapping, out_dir, opts) -> ExportResult`. Register exporters in a registry so adding a new one needs no other code changes. `vrec export <job> --to premiere,clippack,preview`.

| Exporter | Output | Must include | Validation |
|---|---|---|---|
| `premiere` / `resolve` | `timeline.xml` (FCP7) | sequence at source fps and size, V1 clips with in/out (reference originals, no re-encode), V2 empty for titles, A1 audio, beat markers ("B"/"DB"), captions.srt alongside | re-read with OTIO: clip count, duration ±1 frame, marker count |
| `fcpxml` | `timeline.fcpxml` | same content, FCPXML version 1.8+ | XML schema sanity check + reparse |
| `otio` | `timeline.otio` | full timeline + markers + metadata | reload and compare |
| `clippack` | `001_slot.mp4 … NNN_slot.mp4`, `audio.m4a`, `captions.srt`, `beats.csv`, `HOW_TO_IMPORT.md` | clips re-encoded to the exact slot length and the target aspect, numbered in order; instructions for Clipchamp (drag in order, add audio, add captions) | the summed clip durations equal the timeline duration ±1 frame per clip |
| `capcut` | draft folder | clips, audio and text segments via pycapcut; warn that newer CapCut versions encrypt drafts and may not be supported | open-and-reload with pycapcut |
| `preview` | `preview.mp4` (540p) | rendered edit with burned captions | ffprobe duration check |

Write a manual import checklist in the README for Premiere, Resolve and Clipchamp. I'll test on my machine and report back.

## Platforms and download rules

- Support whatever yt-dlp supports, and test with YouTube, YouTube Shorts, Instagram Reels, X and Vimeo.
- Login-walled content: clear error message + instructions for `--cookies-from-browser`.
- **Do not** add support for DRM-protected services (Netflix, Prime Video, Hotstar, etc.) or any copy-protection bypass. Fail with a clear message.
- Optional `--section 00:30-01:10` downloads/analyses only part of a long video.
- Store source metadata (title, uploader, URL) in the blueprint.

## Milestones (finish each, show output, wait for my OK)

1. **Ingest**: `vrec fetch <url|--input file>`, normalization, probe. Fixture tests.
2. **Analysis**: `vrec analyze <job>` → blueprint + mode detection + summary table + `--debug-plot` PNG (waveform, beats, cuts, energy).
3. **Mapping**: `vrec map <job> --clips ./my_clips`.
4. **Core exporters**: `premiere`/`resolve`, `clippack`, `preview`. One-shot command: `vrec run <url> --clips ./my_clips --to resolve,clippack`.
   **Import gate:** stop here. I'll import `timeline.xml` into DaVinci Resolve (and Premiere if I have it) and the clip pack into Clipchamp. Don't start milestone 5 until I confirm they work. If the XML import fails, fixing it comes before anything else.
5. **More exporters**: `fcpxml`, `otio`, `capcut` (experimental).
6. **API**: FastAPI `POST /jobs`, `GET /jobs/{id}` (per-stage status), `GET /jobs/{id}/files/{path}`. Background worker, local only, no auth.
7. **Claude skill**: `skill/SKILL.md` that takes a pasted link + clips folder + target editor, runs the CLI, and reports what was produced and what failed.
8. **v2**: speed-ramp estimation (optical flow; always labelled as an estimate), optional Demucs stem separation (music vs voice), text-style hints (caption size/position estimated from frames), better long-form sectioning.

## Engineering rules

- Each stage is a pure step from files to files: re-runnable, skips work when outputs exist, `--force` to redo.
- `log.jsonl` per job: stage, duration, parameters, warnings.
- Clear errors for: login required, DRM, no audio stream, VFR source (convert and say so), clips too short, unsupported CapCut draft version.
- Test fixtures are small and generated: colour bars with hard cuts every N frames + a click track at a known BPM + a short TTS or sine "speech" track. Tests check detected values against the known truth.
- No new dependencies without asking. Commit after each milestone.

## Reference projects (study them, check licences before copying)

- `leocodeio/synctest`: librosa beats + PySceneDetect, service layer
- `ZiadAbdelkarim/beat-synced-edit`: beat/energy/scene auto-edit + Claude Code skill
- `scherroman/mugen`: beat-synced segment generation
- `AcademySoftwareFoundation/OpenTimelineIO`: timeline model + adapters
- `ChatOctopus/timeline`: frame-accurate FCP7 XML / FCPXML / OTIO (rational time reference)
- `pyahmed/sub2xml`: subtitles → Premiere titles via FCP XML
- `GuanYixuan/pyCapCut`: CapCut draft generation + template mode
- ViralCutterPRO `scripts/export_xml_lib/xml_generator.py` (Hugging Face): Premiere XML with segmented cuts

## Out of scope for v1

- Writing native Clipchamp project files (Clipchamp can't import timelines; the clip pack is the supported path). A later research spike may look into Clipchamp's project storage format.
- Bypassing CapCut draft encryption.
- Cloning text animations, transitions, LUTs or individual sound effects.

## Scope and usage note

For personal use: study and reuse **editing structure** with my own footage. No bulk scraping, re-uploading or redistribution of other creators' videos or audio. The README should note that reusing original audio can get videos muted or claimed.

## Start now

1. Restate the plan in at most 10 bullets and list your assumptions.
2. Set up the repo (pyproject, ruff, mypy, pytest, fixture generator).
3. Build **milestone 1** with tests, run them, show me the output, and stop.
