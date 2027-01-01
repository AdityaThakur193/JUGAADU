"""Job folders, job.json state, log.jsonl, and the fetch stage (download -> normalize -> probe)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, TypeVar

from vrec import config
from vrec.errors import InputError, VrecError
from vrec.export.base import ExportResult
from vrec.ingest import download as dl
from vrec.ingest.normalize import normalize
from vrec.ingest.probe import parse_chapters, probe, shift_chapters
from vrec.models import (
    AudioAnalysis,
    Blueprint,
    CaptionStyle,
    FitMode,
    Job,
    JobInput,
    Mapping,
    PictureArea,
    Platform,
    Shot,
    SourceInfo,
    Speech,
    SpeedEstimate,
    StageStatus,
    StylePlan,
    VideoMode,
)
from vrec.timeutil import aspect_label, parse_section

T = TypeVar("T")

SOURCE_NAME = "source.mp4"
JOB_FILE = "job.json"
LOG_FILE = "log.jsonl"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def job_id_for(url: str | None, file: Path | None, section: str | None) -> str:
    """Deterministic id, so re-running the same input reuses (and skips) the job."""
    if url is not None:
        prefix = dl.detect_platform(url).value
        key = url.strip()
    elif file is not None:
        prefix = "local"
        st = file.stat()
        key = f"{file.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    else:
        raise InputError("Give a link or --input <file>.")
    key += f"|{section or ''}"
    return f"{prefix}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


class JobLog:
    def __init__(self, job_dir: Path) -> None:
        self.path = job_dir / LOG_FILE

    def write(self, stage: str, event: str, **fields: Any) -> None:
        record = {"ts": _now(), "stage": stage, "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")


def load_job(job_dir: Path) -> Job | None:
    path = job_dir / JOB_FILE
    if not path.is_file():
        return None
    return Job.model_validate_json(_retry(lambda: path.read_text(encoding="utf-8")))


def save_job(job_dir: Path, job: Job) -> None:
    tmp = job_dir / (JOB_FILE + ".tmp")
    tmp.write_text(job.model_dump_json(indent=2), encoding="utf-8")
    _retry(lambda: os.replace(tmp, job_dir / JOB_FILE))


def _retry(fn: Callable[[], T], attempts: int = 20) -> T:
    """On Windows a file another thread is reading can't be replaced (and vice versa) for a
    moment; the API polls job.json while the worker writes it."""
    for i in range(attempts):
        try:
            return fn()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.05)
    raise AssertionError("unreachable")


def resolve_job_dir(workdir: Path, job_ref: str) -> Path:
    """Accept a job id or a path to a job folder."""
    candidate = Path(job_ref)
    if (candidate / JOB_FILE).is_file():
        return candidate
    candidate = workdir / job_ref
    if (candidate / JOB_FILE).is_file():
        return candidate
    raise InputError(f"No job found for {job_ref!r} in {workdir}.")


def run_fetch(
    workdir: Path,
    url: str | None = None,
    input_file: Path | None = None,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    section: str | None = None,
    force: bool = False,
) -> tuple[Job, Path, bool]:
    """Returns (job, job_dir, skipped)."""
    if (url is None) == (input_file is None):
        raise InputError("Give exactly one of: a link, or --input <file>.")
    if input_file is not None and not input_file.is_file():
        raise InputError(f"Input file not found: {input_file}")
    if url is not None:
        dl.validate_url(url)
        dl.check_not_drm(url)
    try:
        section_range = parse_section(section) if section else None
    except ValueError as exc:
        raise InputError(str(exc)) from exc

    job_id = job_id_for(url, input_file, section)
    job_dir = workdir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    log = JobLog(job_dir)

    existing = load_job(job_dir)
    if (
        existing is not None
        and not force
        and existing.stages.get("fetch") == StageStatus.DONE
        and (job_dir / SOURCE_NAME).is_file()
    ):
        log.write("fetch", "skipped", reason="outputs exist (use --force to redo)")
        return existing, job_dir, True

    job = Job(
        job_id=job_id,
        created_at=existing.created_at if existing else _now(),
        input=JobInput(url=url, file=str(input_file) if input_file else None, section=section),
        stages={"fetch": StageStatus.PENDING},
    )
    save_job(job_dir, job)
    log.write("fetch", "start", url=url, file=str(input_file) if input_file else None,
              section=section, force=force)
    started = time.perf_counter()
    download_dir = job_dir / "_download"

    try:
        if url is not None:
            result = dl.download(
                url, download_dir,
                dl.DownloadOptions(cookies_file, cookies_from_browser, section_range),
            )
            raw, platform, title, uploader = result.path, result.platform, result.title, \
                result.uploader
            src_url: str | None = result.url
            trim = None  # yt-dlp already cut the section
            raw_chapters = parse_chapters(result.chapters)
            log.write("fetch", "downloaded", path=str(raw), extractor=result.extractor)
        else:
            assert input_file is not None
            raw, platform, title, uploader = input_file, Platform.LOCAL, input_file.stem, None
            src_url = None
            trim = section_range

        original = probe(raw)
        if url is None:
            raw_chapters = original.chapters
        log.write("fetch", "probed", probe=original.model_dump())
        report = normalize(raw, job_dir / SOURCE_NAME, original, trim)
        log.write("fetch", "normalized", action=report.action, reasons=report.reasons)
        final = probe(job_dir / SOURCE_NAME)

        job.source = SourceInfo(
            platform=platform,
            url=src_url,
            title=title,
            uploader=uploader,
            path=SOURCE_NAME,
            fps_rational=final.fps_rational,
            width=final.width,
            height=final.height,
            aspect=aspect_label(final.width, final.height),
            duration_s=final.duration_s,
            frame_count=final.frame_count,
            has_audio=final.has_audio,
            section=section,
            normalization=report,
            chapters=shift_chapters(raw_chapters, section_range, final.duration_s),
        )
        job.warnings = [f"normalized: {r}" for r in report.reasons]
        if not final.has_audio:
            job.warnings.append(
                "source has no audio stream: beat detection and captions will not work"
            )
        job.stages["fetch"] = StageStatus.DONE
        save_job(job_dir, job)
        log.write("fetch", "done", duration_s=round(time.perf_counter() - started, 3),
                  warnings=job.warnings)
    except VrecError as exc:
        job.stages["fetch"] = StageStatus.FAILED
        save_job(job_dir, job)
        log.write("fetch", "failed", error=exc.message, hint=exc.hint,
                  duration_s=round(time.perf_counter() - started, 3))
        raise
    finally:
        shutil.rmtree(download_dir, ignore_errors=True)
    return job, job_dir, False


# --- analyze -------------------------------------------------------------------

AUDIO_WAV = "audio.wav"
BLUEPRINT = "blueprint.json"
ANALYSIS_DIR = "analysis"
DEBUG_PLOT = "debug_plot.png"


def _cached(path: Path, force: bool) -> bool:
    return path.is_file() and not force


def run_analyze(
    job_dir: Path,
    mode: VideoMode | None = None,
    whisper_model: str = config.WHISPER_MODEL,
    language: str | None = None,
    speech: bool = True,
    plot: bool = False,
    stems: bool = False,
    force: bool = False,
    progress: Callable[[str], None] = lambda _msg: None,
) -> tuple[Blueprint, list[str]]:
    """Each sub-step caches its result in analysis/, so changing --mode or re-plotting is
    instant and --force redoes everything. Returns (blueprint, warnings)."""
    from vrec.analyze.audio import analyze_audio, extract_wav
    from vrec.analyze.blueprint import build_blueprint, save_blueprint
    from vrec.analyze.picture import detect_picture
    from vrec.analyze.shots import build_shots, detect_cut_frames, frame_diffs
    from vrec.analyze.speech import transcribe
    from vrec.analyze.speed import estimate_speeds

    job = load_job(job_dir)
    if job is None or job.source is None or job.stages.get("fetch") != StageStatus.DONE:
        raise InputError("This job has not been fetched yet.", hint="Run: vrec fetch ... first")
    source = job.source
    fps = Fraction(*source.fps_rational)
    video = job_dir / source.path
    adir = job_dir / ANALYSIS_DIR
    adir.mkdir(exist_ok=True)
    log = JobLog(job_dir)
    log.write("analyze", "start", mode=mode, whisper_model=whisper_model, language=language,
              speech=speech, stems=stems, force=force)
    started = time.perf_counter()
    warnings: list[str] = []
    notes: list[str] = []
    job.stages["analyze"] = StageStatus.PENDING
    save_job(job_dir, job)

    def step(name: str, cache: Path, fn: Callable[[], str]) -> str:
        if _cached(cache, force):
            log.write("analyze", f"{name}:cached", file=cache.name)
            return cache.read_text(encoding="utf-8")
        progress(f"{name}...")
        t0 = time.perf_counter()
        text = fn()
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, cache)
        log.write("analyze", f"{name}:done", duration_s=round(time.perf_counter() - t0, 3))
        return text

    stem_cache: list[tuple[Path, Path]] = []

    def stem_files() -> tuple[Path, Path]:
        """(music, vocals) from Demucs; only runs when a stem-based result isn't cached."""
        if not stem_cache:
            from vrec.analyze.stems import separate

            progress("separating music and voice (Demucs)...")
            t0 = time.perf_counter()
            stem_cache.append(separate(video, adir / "stems", force=force))
            log.write("analyze", "stems:done", duration_s=round(time.perf_counter() - t0, 3))
        return stem_cache[0]

    try:
        audio: AudioAnalysis | None = None
        wav: Path | None = None
        if source.has_audio:
            wav_path = job_dir / AUDIO_WAV
            wav = wav_path
            if not _cached(wav_path, force):
                progress("extracting audio...")
                extract_wav(video, wav_path)
            if stems:
                notes.append("beats from the music stem, speech from the vocal stem (Demucs)")
            audio = AudioAnalysis.model_validate_json(step(
                "beats", adir / ("audio-stems.json" if stems else "audio.json"),
                lambda: analyze_audio(stem_files()[0] if stems else wav_path,
                                      fps).model_dump_json(indent=2),
            ))
        else:
            warnings.append("no audio stream: skipped beats, energy and captions")
            notes.append("source has no audio")

        def picture_json() -> str:
            found = detect_picture(video, source.width, source.height, source.frame_count)
            return json.dumps(found.model_dump() if found else None)

        area_raw = json.loads(step("picture area", adir / "picture.json", picture_json))
        area = PictureArea.model_validate(area_raw) if area_raw else None
        if area:
            notes.append(f"the picture is {area.width}x{area.height} inside bars; everything "
                         "was measured on the picture only")

        def shots_json() -> str:
            cuts, detector = detect_cut_frames(video, source.frame_count, area)
            diffs = frame_diffs(video, area=area)
            log.write("analyze", "shots:detector", detector=detector, cuts=len(cuts))
            shots = build_shots(cuts, source.frame_count, fps, diffs)
            return json.dumps([s.model_dump() for s in shots], indent=1)

        shots = [Shot.model_validate(s)
                 for s in json.loads(step(
                     "shots", adir / f"shots-v{config.SHOTS_VERSION}.json", shots_json))]

        bounds = [[s.start_frame, s.end_frame] for s in shots]

        def speed_json() -> str:
            est, speed_notes = estimate_speeds(shots, video, source.width, source.height,
                                               source.frame_count, float(fps))
            return json.dumps({"shots": bounds,
                               "estimates": [s.speed_estimate.model_dump() for s in est],
                               "notes": speed_notes}, indent=1)

        speed_cache = adir / "speed.json"
        speed = json.loads(step("speed estimate", speed_cache, speed_json))
        if speed.get("shots") != bounds:  # computed for other shots: redo it
            speed_cache.unlink(missing_ok=True)
            speed = json.loads(step("speed estimate", speed_cache, speed_json))
        shots = [s.model_copy(update={"speed_estimate": SpeedEstimate.model_validate(e)})
                 for s, e in zip(shots, speed["estimates"], strict=True)]
        notes.extend(speed["notes"])

        speech_result: Speech | None = None
        if source.has_audio and speech:
            assert wav is not None
            mix_wav: Path = wav
            key = f"speech-{whisper_model}-{language or 'auto'}{'-stems' if stems else ''}.json"
            speech_result = Speech.model_validate_json(step(
                f"transcribing speech ({whisper_model} model)", adir / key,
                lambda: transcribe(stem_files()[1] if stems else mix_wav, whisper_model,
                                   language).model_dump_json(indent=1),
            ))
        elif not speech:
            notes.append("speech skipped (--no-speech)")

        # Lyrics: Whisper often hears nothing when singing sits inside a full music mix, but
        # hears it on the vocal stem. That contrast (over a strong beat) is what tells
        # singing from a voice-over, so words found only on the stem are lyrics, not speech.
        singing = False
        strong_beat = audio is not None and audio.beat_strength >= config.STRONG_BEAT_RATIO
        if speech_result is not None and strong_beat:
            from vrec.analyze.speech import speech_share
            from vrec.analyze.stems import demucs_available

            lang = f"{whisper_model}-{language or 'auto'}"
            mix_cache = adir / f"speech-{lang}.json"
            stem_cache_file = adir / f"speech-{lang}-stems.json"
            mix = speech_result
            if stems and speech_result.words:
                mix = Speech.model_validate_json(step(
                    "checking whether it's singing", mix_cache,
                    lambda: transcribe(mix_wav, whisper_model,
                                       language).model_dump_json(indent=1)))
            unheard = (speech_share(mix.words, source.duration_s)
                       < config.LYRICS_RETRY_MAX_SHARE)
            if stems:
                singing = unheard and len(speech_result.words) > len(mix.words)
            elif unheard and (_cached(stem_cache_file, force) or demucs_available()):
                try:
                    vocal = Speech.model_validate_json(step(
                        "listening for lyrics (vocal stem)", stem_cache_file,
                        lambda: transcribe(stem_files()[1], whisper_model,
                                           language).model_dump_json(indent=1)))
                except VrecError as exc:  # a bonus step must not fail the analysis
                    warnings.append(f"could not listen for lyrics: {exc.message}")
                else:
                    if len(vocal.words) > len(speech_result.words):
                        speech_result, singing = vocal, True
                        notes.append("lyrics transcribed from the vocal stem (Demucs)")
            elif unheard:
                notes.append("almost no words heard over the music; install the `stems` extra "
                             "to look for lyrics")

        if speech_result is not None:
            from vrec.analyze.speech import drop_unsure

            speech_result, unsure = drop_unsure(
                speech_result, wide=source.width / max(source.height, 1) >= 1.5)
            if unsure:
                warnings.append(unsure)
        bp = build_blueprint(source, shots, audio, speech_result, mode, notes,
                             singing=singing).model_copy(update={"picture": area})
        # Frames are sampled at caption-line midpoints, so the cache depends on the speech run.
        style_key = (f"caption-style-{whisper_model}-{language or 'auto'}"
                     f"{'-stems' if stems or singing else ''}"
                     f"{'' if bp.caption_lines else '-none'}.json"
                     if speech_result is not None else "caption-style-nospeech.json")

        def style_json() -> str:
            from vrec.analyze.text_style import estimate_caption_style

            style = estimate_caption_style(video, source.width, source.height,
                                           source.frame_count, fps, bp.caption_lines)
            return json.dumps(style.model_dump() if style else None, indent=1)

        try:
            style = json.loads(step("caption style", adir / style_key, style_json))
        except VrecError as exc:  # a best-effort hint: warn, don't cache, retry next run
            style = None
            warnings.append(f"caption style estimate skipped: {exc.message}")
        if style is not None:
            bp = bp.model_copy(update={"caption_style": CaptionStyle.model_validate(style)})
        save_blueprint(job_dir / BLUEPRINT, bp)
        if plot:
            from vrec.analyze.plot import debug_plot

            progress("plotting...")
            debug_plot(bp, wav, job_dir / DEBUG_PLOT)

        job.stages["analyze"] = StageStatus.DONE
        job.warnings = [w for w in job.warnings if not w.startswith("analyze:")] + [
            f"analyze: {w}" for w in warnings
        ]
        save_job(job_dir, job)
        log.write("analyze", "done", duration_s=round(time.perf_counter() - started, 3),
                  mode=bp.mode.value, shots=bp.stats.shot_count, warnings=warnings)
        return bp, warnings
    except VrecError as exc:
        job.stages["analyze"] = StageStatus.FAILED
        save_job(job_dir, job)
        log.write("analyze", "failed", error=exc.message)
        raise


# --- map -------------------------------------------------------------------------

MAPPING = "mapping.json"


def load_blueprint_for(job_dir: Path) -> Blueprint:
    from vrec.analyze.blueprint import load_blueprint

    path = job_dir / BLUEPRINT
    if not path.is_file():
        raise InputError("This job has not been analysed yet.",
                         hint=f"Run: vrec analyze {job_dir.name}")
    return load_blueprint(path)


def load_mapping(job_dir: Path) -> Mapping:
    path = job_dir / MAPPING
    if not path.is_file():
        raise InputError("This job has no mapping yet.",
                         hint=f"Run: vrec map {job_dir.name} --clips <folder>")
    try:
        return Mapping.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise InputError("mapping.json is unreadable or from an older vrec version.",
                         hint=f"Re-run: vrec map {job_dir.name} --clips <folder>") from exc


def run_map(
    job_dir: Path,
    clips_dir: Path | None,
    seed: int = config.DEFAULT_SEED,
    snap: bool | None = None,
    fit: FitMode = FitMode.CROP_CENTER,
    aroll: str | None = None,
    bars: bool = False,
    force: bool = False,
    progress: Callable[[str], None] = lambda _msg: None,
) -> tuple[Mapping, list[str]]:
    from vrec.assemble.clip_index import INDEX_FILE, build_index
    from vrec.assemble.mapper import map_clips, map_reference

    job = load_job(job_dir)
    if job is None:
        raise InputError(f"No job in {job_dir}.")
    bp = load_blueprint_for(job_dir)
    log = JobLog(job_dir)
    log.write("map", "start", clips=str(clips_dir) if clips_dir else None, seed=seed,
              snap=snap, fit=fit.value, aroll=aroll, bars=bars)
    started = time.perf_counter()
    warnings: list[str] = []
    try:
        if clips_dir is None:
            mapping = map_reference(bp, job.job_id, str((job_dir / bp.source.path).resolve()))
            warnings.append("no --clips given: the timeline uses the reference video itself")
        else:
            clips, index_warnings = build_index(clips_dir, job_dir.parent / INDEX_FILE, force=force,
                                                progress=progress)
            warnings += index_warnings
            progress("mapping clips to slots...")
            mapping = map_clips(bp, clips, job.job_id, str(clips_dir.resolve()), seed=seed,
                                snap=snap, mismatch_fit=fit, aroll=aroll)
            if bars and bp.picture is not None:
                mapping.bars = bp.picture
            elif bars:
                warnings.append("the reference has no black bars to copy")
        mapping.warnings = warnings + mapping.warnings
        tmp = job_dir / (MAPPING + ".tmp")
        tmp.write_text(mapping.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, job_dir / MAPPING)
    except VrecError as exc:
        job.stages["map"] = StageStatus.FAILED
        save_job(job_dir, job)
        log.write("map", "failed", error=exc.message)
        raise
    (job_dir / STYLE_FILE).unlink(missing_ok=True)  # it was measured for the old mapping
    job.stages["map"] = StageStatus.DONE
    save_job(job_dir, job)
    log.write("map", "done", duration_s=round(time.perf_counter() - started, 3),
              placements=len(mapping.placements), inserts=len(mapping.inserts),
              snaps=len(mapping.snaps), warnings=mapping.warnings)
    return mapping, mapping.warnings


# --- export ----------------------------------------------------------------------

EXPORTS_DIR = "exports"


def run_export(
    job_dir: Path,
    targets: str,
    burn_captions: bool = True,
    progress: Callable[[str], None] = lambda _msg: None,
) -> list[ExportResult]:
    """Run each exporter into exports/<name>/. One failing exporter doesn't stop the others;
    its result carries a FAIL check instead."""
    from vrec.assemble.mapper import check_tiling
    from vrec.export.base import ExportOptions, parse_targets
    from vrec.export.timeline import apply_style_speeds

    job = load_job(job_dir)
    if job is None:
        raise InputError(f"No job in {job_dir}.")
    exporters = parse_targets(targets)
    bp = load_blueprint_for(job_dir)
    # Slow motion copied from the reference goes in here, once, so every exporter agrees.
    mapping = apply_style_speeds(load_mapping(job_dir), load_style(job_dir))
    check_tiling(mapping)
    log = JobLog(job_dir)
    results: list[ExportResult] = []
    for exp in exporters:
        out_dir = job_dir / EXPORTS_DIR / exp.name
        out_dir.mkdir(parents=True, exist_ok=True)
        log.write(f"export:{exp.name}", "start", out_dir=str(out_dir))
        t0 = time.perf_counter()
        progress(f"exporting {exp.name}...")
        try:
            res = exp.export(bp, mapping, out_dir,
                             ExportOptions(job_dir=job_dir, burn_captions=burn_captions,
                                           progress=progress))
        except VrecError as exc:
            res = ExportResult(exp.name, out_dir, [], {"export": f"FAIL: {exc.message}"},
                               [exc.hint] if exc.hint else [])
        except Exception as exc:  # a broken exporter must not stop the others
            res = ExportResult(exp.name, out_dir, [],
                               {"export": f"FAIL: {type(exc).__name__}: {exc}"},
                               ["unexpected error; details in log.jsonl"])
            log.write(f"export:{exp.name}", "error", traceback=traceback.format_exc())
        job.stages[f"export:{exp.name}"] = StageStatus.DONE if res.ok else StageStatus.FAILED
        save_job(job_dir, job)
        log.write(f"export:{exp.name}", "done" if res.ok else "failed",
                  duration_s=round(time.perf_counter() - t0, 3), checks=res.checks,
                  notes=res.notes, files=[str(f) for f in res.files])
        results.append(res)
    return results


STYLE_FILE = "style.json"


def run_style(job_dir: Path, progress: Callable[[str], None] = lambda _msg: None
              ) -> StylePlan:
    """Measure the reference's style for the current mapping and save style.json."""
    from vrec.style.plan import build_style

    bp = load_blueprint_for(job_dir)
    mapping = load_mapping(job_dir)
    log = JobLog(job_dir)
    log.write("style", "start")
    t0 = time.perf_counter()
    plan = build_style(bp, mapping, job_dir, progress)
    tmp = job_dir / (STYLE_FILE + ".tmp")
    tmp.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, job_dir / STYLE_FILE)
    log.write("style", "done", duration_s=round(time.perf_counter() - t0, 3),
              notes=plan.notes)
    return plan


def load_style(job_dir: Path) -> StylePlan | None:
    path = job_dir / STYLE_FILE
    if not path.is_file():
        return None
    try:
        return StylePlan.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def run_pipeline(
    workdir: Path,
    url: str | None = None,
    input_file: Path | None = None,
    clips_dir: Path | None = None,
    targets: str = "resolve,preview",
    mode: VideoMode | None = None,
    section: str | None = None,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    whisper_model: str = config.WHISPER_MODEL,
    language: str | None = None,
    speech: bool = True,
    stems: bool = False,
    seed: int = config.DEFAULT_SEED,
    snap: bool | None = None,
    fit: FitMode = FitMode.CROP_CENTER,
    aroll: str | None = None,
    bars: bool = False,
    style: bool = True,
    progress: Callable[[str], None] = lambda _msg: None,
) -> tuple[Path, list[str], list[ExportResult]]:
    """fetch -> analyze -> map -> export, as `vrec run` and the API do it.
    Returns (job_dir, warnings, export results)."""
    progress("fetching")
    _job, job_dir, _ = run_fetch(workdir, url=url, input_file=input_file,
                                 cookies_file=cookies_file,
                                 cookies_from_browser=cookies_from_browser, section=section)
    progress("analysing")
    _bp, warnings = run_analyze(job_dir, mode=mode, whisper_model=whisper_model,
                                language=language, speech=speech, stems=stems,
                                progress=progress)
    progress("mapping")
    _mapping, map_warnings = run_map(job_dir, clips_dir, seed=seed, snap=snap, fit=fit,
                                     aroll=aroll, bars=bars, progress=progress)
    if style:
        progress("copying the style")
        map_warnings = [*map_warnings, *(f"style: {n}" for n in
                                         run_style(job_dir, progress=progress).notes)]
    else:
        (job_dir / STYLE_FILE).unlink(missing_ok=True)
    progress("exporting")
    results = run_export(job_dir, targets, progress=progress)
    return job_dir, [*warnings, *map_warnings], results
