---
name: vrec
description: Recreate the edit structure of a reference video (YouTube, Instagram, X, Vimeo or a local file) as an editable, beat-synced timeline for DaVinci Resolve, filled with the user's own clips. Use when the user pastes a video link or file and wants a template, timeline, "same edit", "same cuts" or "recreate this edit" with their footage.
---

# vrec: recreate a video's edit as a timeline template

vrec is a local CLI. It downloads the reference, finds its cuts, beats, captions and sections,
fills each shot slot with one of the user's clips, and writes a timeline to import into DaVinci Resolve.
It also estimates the reference's style and applies it to the user's clips: transitions,
zooms, slow motion, a colour match, and lyrics or captions as subtitles. These are
approximations. It does **not** clone the video: text design and animation, overlays, light
leaks, plugin effects and sound effects can't be recovered. Say so if the user expects that.

## 1. Gather the inputs

You need two things. Ask only for what is missing.

| Input | Notes |
|---|---|
| Reference | A link, or a local file path. A part of a long video: `--section 00:30-01:10`. |
| Clips folder | The user's own footage. Optional: without it the timeline is built from the reference itself (a structure-only template). |

vrec only targets DaVinci Resolve; say so if the user asks for another editor. `--to` takes:

| User says | `--to` value |
|---|---|
| The timeline | `resolve` |
| A quick look | `preview` (540p MP4 with captions burned in) |

The default is both: `--to resolve,preview`.

Refuse DRM services (Netflix, Prime Video, Hotstar, Disney+ and the like): vrec refuses them
too and never gets around copy protection. Login-walled sites such as Instagram need
`--cookies-from-browser edge` (or `chrome`, `firefox`), which reads the user's own browser
cookies: ask before using it.

## 2. Run it

Work in the vrec repository (the folder whose `pyproject.toml` has `name = "vrec"`). Run in PowerShell, quoting every path:

```powershell
python -m uv run vrec run "<link>" --clips "<clips folder>" --to resolve,preview
python -m uv run vrec run --input "<file.mp4>" --clips "<clips folder>" --to resolve
```

Useful options:

- `--no-speech`: skip transcription (much faster; no captions).
- `--language hi` / `en`: skip language detection.
- `--mode music-edit|talking-head|long-form`: override the detected mode.
- `--seed N`: a different but repeatable clip choice. `--snap/--no-snap`: beat snapping.
- `--fit fit|crop-center`: how clips with a different aspect ratio are framed.
- `--bars`: keep the reference's black bars (default: full screen). Offer it when the blueprint
  has a `picture` area.
- `--aroll "<clip name>"`: the talking-head clip to keep on V1.
- `--stems`: separate music and voice with Demucs first (only if installed with
  `python -m uv sync --extra stems`); helps with voice-over on music.

A first run takes a few minutes (Whisper on CPU is the slow part). Run it in the background
if your harness allows it and tell the user it's working. Re-running the same command reuses
finished stages. To change only the clip choice or the exports, run the stages on their own:

```powershell
python -m uv run vrec map <job_id> --clips "<folder>" --seed 3
python -m uv run vrec export <job_id> --to resolve
```

## 3. Report what happened

The command prints a summary line (mode, shots, BPM, slots), warnings, and one block per
exporter with its checks (`ok: ...` or `FAIL: ...`) and output folder. Exit code 1 means at
least one exporter failed its own checks. Tell the user:

1. The job id and folder: `workdir\<job_id>\`.
2. For each exporter: the files it wrote under `exports\<name>\`, and whether its checks passed.
   Quote any `FAIL` line exactly. Don't call a failed export done.
3. The warnings (too few clips, clips avoided as blurry or dark, slowed clips, captions left out
   because the words were unclear, missing audio).
   Also pass on the "Reference hints" from `HOW_TO_IMPORT.md` (possible speed ramps, slow
   motion, caption position), and call them estimates: vrec doesn't rebuild them.
4. Where the import steps are: `exports\fcp7xml\HOW_TO_IMPORT.md`. Summarise it in
   two or three lines.
5. What vrec checked and what it didn't: it checks its own files (frame counts, durations,
   XML reparse) but can't confirm that Resolve imports them. Offer
   `vrec resolve-script` once, then Workspace > Scripts > vrec_import_latest in Resolve,
   then `vrec check-resolve <job_id>`.

If the command fails, show the error and its hint (vrec prints both), fix what you can
(a quoted path, a missing `--clips` folder, cookies for a private video) and retry once.
`workdir\<job_id>\log.jsonl` has the per-stage log.

## Web page (for the user)

If the user would rather not use Claude for this, point them to `Start vrec.cmd` in the
repository: it opens a page where they paste a link; Resolve opens when the timeline is
ready, and Workspace > Scripts > vrec_import_latest imports it.

## Local API (optional)

`python -m uv run vrec serve` starts `http://127.0.0.1:8765`:
`POST /jobs` (JSON: `url` or `input`, plus `clips`, `to`, `no_speech`, ...),
`GET /jobs/{id}` for state and per-stage status, `GET /jobs/{id}/files/{path}` for files.
It has no authentication, so keep it on 127.0.0.1.

## Usage note

For personal use: study an edit's structure and rebuild it with the user's own footage.
Reusing the original audio can get a video muted or claimed; mention it if the user plans
to publish with it.
