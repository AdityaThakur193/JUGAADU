"""vrec command line."""

from __future__ import annotations

import io
import sys
from fractions import Fraction
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from vrec import config
from vrec.errors import VrecError
from vrec.export.base import ExportResult, all_exporters
from vrec.ingest.probe import probe as probe_file
from vrec.jobs.runner import (
    load_job,
    resolve_job_dir,
    run_analyze,
    run_export,
    run_fetch,
    run_map,
    run_style,
)
from vrec.models import Blueprint, FitMode, Job, Mapping, VideoMode

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Any reference video -> editable timeline template.")

# Windows consoles default to cp1252, which can't print Hindi captions or symbols.
for _stream in (sys.stdout, sys.stderr):
    if isinstance(_stream, io.TextIOWrapper) and _stream.encoding.lower() != "utf-8":
        _stream.reconfigure(encoding="utf-8", errors="replace")
console = Console()

WorkdirOpt = Annotated[
    Path, typer.Option("--workdir", "-w", help="Folder where jobs are stored.")
]
StemsOpt = Annotated[
    bool, typer.Option("--stems", help="Separate music and voice with Demucs first "
                       "(optional extra: uv sync --extra stems)")
]


def _fail(exc: VrecError) -> typer.Exit:
    console.print(f"[bold red]Error:[/] {exc.message}")
    if exc.hint:
        console.print(f"[yellow]{exc.hint}[/]")
    return typer.Exit(code=1)


def _fps_text(pair: tuple[int, int]) -> str:
    fps = Fraction(*pair)
    return f"{float(fps):.3f} ({pair[0]}/{pair[1]})"


def _print_job(job: Job, job_dir: Path) -> None:
    src = job.source
    table = Table(title=f"Job {job.job_id}", show_header=False)
    table.add_column(style="bold cyan")
    table.add_column()
    table.add_row("folder", str(job_dir))
    if src is not None:
        table.add_row("platform", src.platform.value)
        if src.title:
            table.add_row("title", src.title)
        if src.uploader:
            table.add_row("uploader", src.uploader)
        table.add_row("size", f"{src.width}x{src.height}  ({src.aspect})")
        table.add_row("fps", _fps_text(src.fps_rational))
        table.add_row("duration", f"{src.duration_s:.3f}s  ({src.frame_count} frames)")
        table.add_row("audio", "yes" if src.has_audio else "[red]no[/]")
        table.add_row("normalize", src.normalization.action)
        if src.section:
            table.add_row("section", src.section)
    for stage, status in job.stages.items():
        table.add_row(f"stage: {stage}", status.value)
    console.print(table)
    for w in job.warnings:
        console.print(f"[yellow]! {w}[/]")


@app.command()
def fetch(
    url: Annotated[str | None, typer.Argument(help="Video link (YouTube, Instagram, X, ...)")]
    = None,
    input: Annotated[Path | None, typer.Option("--input", "-i", help="Local video file")]
    = None,
    cookies: Annotated[Path | None, typer.Option(help="Netscape cookies.txt for logins")]
    = None,
    cookies_from_browser: Annotated[
        str | None, typer.Option(help="Read cookies from a browser: chrome, edge, firefox...")
    ] = None,
    section: Annotated[str | None, typer.Option(help="Only this part, e.g. 00:30-01:10")]
    = None,
    force: Annotated[bool, typer.Option("--force", help="Redo even if outputs exist")] = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """Download (or import) a video and normalize it into a job folder."""
    try:
        with console.status("Fetching..."):
            job, job_dir, skipped = run_fetch(
                workdir, url=url, input_file=input, cookies_file=cookies,
                cookies_from_browser=cookies_from_browser, section=section, force=force,
            )
    except VrecError as exc:
        raise _fail(exc) from exc
    if skipped:
        console.print("[dim]Already fetched; skipping (use --force to redo).[/]")
    _print_job(job, job_dir)


@app.command()
def analyze(
    job: Annotated[str, typer.Argument(help="Job id or job folder")],
    mode: Annotated[
        VideoMode | None, typer.Option(help="Override the detected video mode")
    ] = None,
    whisper_model: Annotated[
        str, typer.Option(help="tiny / base / small / medium / large-v3")
    ] = config.WHISPER_MODEL,
    language: Annotated[
        str | None, typer.Option(help="Speech language, e.g. hi or en (default: auto)")
    ] = None,
    no_speech: Annotated[bool, typer.Option("--no-speech", help="Skip transcription")] = False,
    stems: StemsOpt = False,
    debug_plot: Annotated[
        bool, typer.Option("--debug-plot", help="Write debug_plot.png (waveform/beats/cuts)")
    ] = False,
    shots: Annotated[int, typer.Option(help="How many shots to list in the summary")] = 12,
    force: Annotated[bool, typer.Option("--force", help="Recompute every step")] = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """Analyse cuts, beats, energy and speech -> blueprint.json."""
    try:
        job_dir = resolve_job_dir(workdir, job)
        with console.status("Analysing...") as status:
            bp, warnings = run_analyze(
                job_dir, mode=mode, whisper_model=whisper_model, language=language,
                speech=not no_speech, plot=debug_plot, stems=stems, force=force,
                progress=lambda msg: status.update(msg),
            )
    except VrecError as exc:
        raise _fail(exc) from exc
    _print_blueprint(bp, job_dir, shots)
    for w in warnings:
        console.print(f"[yellow]! {w}[/]")
    if debug_plot:
        console.print(f"Debug plot: {job_dir / 'debug_plot.png'}")


def _print_blueprint(bp: Blueprint, job_dir: Path, max_shots: int) -> None:
    s = bp.stats
    t = Table(title=f"Blueprint {job_dir.name}", show_header=False)
    t.add_column(style="bold cyan")
    t.add_column()
    t.add_row("file", str(job_dir / "blueprint.json"))
    t.add_row("mode", f"{bp.mode.value}  [dim]({bp.mode.reason})[/]")
    if bp.audio:
        t.add_row("tempo", f"{bp.audio.bpm:.1f} BPM  ({len(bp.audio.beats_s)} beats, "
                           f"beat strength {bp.audio.beat_strength:.2f}x)")
    t.add_row("shots", f"{s.shot_count}  (avg {s.avg_shot_s:.2f}s, {s.cuts_per_min:.1f} cuts/min)")
    t.add_row("on-beat cuts", "n/a" if s.cuts_on_beat_pct is None else f"{s.cuts_on_beat_pct}%")
    lang = f" ({bp.speech_language})" if bp.speech_language else ""
    t.add_row("speech", f"{len(bp.words)} words{lang}, {len(bp.caption_lines)} caption lines, "
                        f"{bp.mode.speech_share:.0%} of the time")
    t.add_row("sections", "; ".join(
        f"{sec.start_s:.0f}-{sec.end_s:.0f}s {sec.label}" for sec in bp.sections))
    console.print(t)

    if bp.shots and max_shots > 0:
        st = Table(title=f"First {min(max_shots, len(bp.shots))} of {len(bp.shots)} shots")
        for col in ("#", "frames", "length", "cut vs beat", "motion"):
            st.add_column(col, justify="right")
        for shot in bp.shots[:max_shots]:
            offset = ("" if shot.beat_offset_ms is None
                      else f"{shot.beat_offset_ms:+.0f} ms" + (" ✓" if shot.on_beat else ""))
            st.add_row(str(shot.index), f"{shot.start_frame}-{shot.end_frame}",
                       f"{shot.duration_s:.2f}s", offset, f"{shot.motion_energy:.3f}")
        console.print(st)
    if bp.caption_lines:
        console.print("[bold]Captions (first 5):[/]")
        for line in bp.caption_lines[:5]:
            console.print(f"  {line.start_s:6.2f}-{line.end_s:6.2f}  {line.text}")


ClipsOpt = Annotated[
    Path | None, typer.Option("--clips", "-c", help="Folder with your clips (omit = reference)")
]
SeedOpt = Annotated[int, typer.Option(help="Tie-break seed (same seed = same mapping)")]
SnapOpt = Annotated[
    bool | None, typer.Option("--snap/--no-snap", help="Snap cuts to beats (default: by mode)")
]
FitOpt = Annotated[
    FitMode, typer.Option(help="Clips whose shape differs from the video: crop-center or fit")
]
ArollOpt = Annotated[
    str | None, typer.Option(help="Talking-head: file name of the speaker clip (default: longest)")
]
BarsOpt = Annotated[
    bool, typer.Option("--bars", help="Keep the reference's black bars (default: full screen)")
]


@app.command(name="map")
def map_cmd(
    job: Annotated[str, typer.Argument(help="Job id or job folder")],
    clips: ClipsOpt = None,
    seed: SeedOpt = config.DEFAULT_SEED,
    snap: SnapOpt = None,
    fit: FitOpt = FitMode.CROP_CENTER,
    aroll: ArollOpt = None,
    bars: BarsOpt = False,
    force: Annotated[bool, typer.Option("--force", help="Re-index clips")] = False,
    no_style: Annotated[bool, typer.Option(
        "--no-style", help="Cuts only: no transitions, zoom, slow motion or colour match")]
    = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """Map your clips onto the shot slots -> mapping.json (and style.json)."""
    try:
        job_dir = resolve_job_dir(workdir, job)
        with console.status("Mapping...") as status:
            mapping, warnings = run_map(job_dir, clips, seed=seed, snap=snap, fit=fit,
                                        aroll=aroll, bars=bars, force=force,
                                        progress=lambda m: status.update(m))
            if not no_style:  # the style is measured per mapping, so redo it with it
                warnings = [*warnings, *run_style(job_dir, lambda m: status.update(m)).notes]
    except VrecError as exc:
        raise _fail(exc) from exc
    _print_mapping(mapping, job_dir)
    for w in warnings:
        console.print(f"[yellow]! {w}[/]")


def _print_mapping(mapping: Mapping, job_dir: Path, max_rows: int = 15) -> None:
    fps = mapping.fps
    t = Table(title=f"Mapping {job_dir.name}  ({mapping.mode.value}, "
                    f"{len(mapping.placements)} slots, {len(mapping.snaps)} cuts snapped to beats)")
    for col in ("#", "timeline", "length", "clip", "in-out (clip frames)", "speed", "fit"):
        t.add_column(col)
    rows = [*mapping.placements, *mapping.inserts]
    for p in rows[:max_rows]:
        t.add_row(f"{p.track}:{p.index}", f"{p.timeline_start}-{p.timeline_end}",
                  f"{p.frames / fps:.2f}s", p.clip_name, f"{p.source_in}-{p.source_out}",
                  f"{p.speed:.2f}", p.fit.value)
    console.print(t)
    if len(rows) > max_rows:
        console.print(f"[dim]... {len(rows) - max_rows} more in {job_dir / 'mapping.json'}[/]")


ToOpt = Annotated[
    str, typer.Option("--to", "-t", help="Comma list: resolve,preview")
]


@app.command()
def export(
    job: Annotated[str, typer.Argument(help="Job id or job folder")],
    to: ToOpt = "resolve,preview",
    no_captions: Annotated[
        bool, typer.Option("--no-captions", help="Don't burn captions into the preview")
    ] = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """Export the mapped timeline for DaVinci Resolve -> exports/<exporter>/."""
    try:
        job_dir = resolve_job_dir(workdir, job)
        with console.status("Exporting...") as status:
            results = run_export(job_dir, to, burn_captions=not no_captions,
                                 progress=lambda m: status.update(m))
    except VrecError as exc:
        raise _fail(exc) from exc
    if not _print_exports(results):
        raise typer.Exit(code=1)


def _print_exports(results: list[ExportResult]) -> bool:
    all_ok = True
    for res in results:
        mark = "[green]OK[/]" if res.ok else "[red]FAILED[/]"
        console.print(f"\n[bold]{res.exporter}[/] {mark}  ->  {res.out_dir}")
        for name, value in res.checks.items():
            colour = "red" if value.startswith("FAIL") else "dim"
            console.print(f"  [{colour}]{name}: {value}[/]")
        for note in res.notes:
            console.print(f"  [yellow]! {note}[/]")
        all_ok &= res.ok
    return all_ok


@app.command()
def run(
    url: Annotated[str | None, typer.Argument(help="Video link")] = None,
    input: Annotated[Path | None, typer.Option("--input", "-i", help="Local video file")]
    = None,
    clips: ClipsOpt = None,
    to: ToOpt = "resolve,preview",
    mode: Annotated[VideoMode | None, typer.Option(help="Override the video mode")] = None,
    cookies: Annotated[Path | None, typer.Option(help="Netscape cookies.txt")] = None,
    cookies_from_browser: Annotated[str | None, typer.Option(help="chrome, edge, firefox...")]
    = None,
    section: Annotated[str | None, typer.Option(help="Only this part, e.g. 00:30-01:10")]
    = None,
    whisper_model: Annotated[str, typer.Option(help="Whisper model size")]
    = config.WHISPER_MODEL,
    language: Annotated[str | None, typer.Option(help="Speech language (default: auto)")]
    = None,
    no_speech: Annotated[bool, typer.Option("--no-speech", help="Skip transcription")] = False,
    stems: StemsOpt = False,
    seed: SeedOpt = config.DEFAULT_SEED,
    snap: SnapOpt = None,
    fit: FitOpt = FitMode.CROP_CENTER,
    aroll: ArollOpt = None,
    bars: BarsOpt = False,
    no_style: Annotated[bool, typer.Option(
        "--no-style", help="Cuts only: no transitions, zoom, slow motion or colour match")]
    = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """One shot: fetch -> analyze -> map -> style -> export."""
    try:
        with console.status("Fetching...") as status:
            job_obj, job_dir, _ = run_fetch(workdir, url=url, input_file=input,
                                            cookies_file=cookies,
                                            cookies_from_browser=cookies_from_browser,
                                            section=section)
            status.update("Analysing...")
            bp, warnings = run_analyze(job_dir, mode=mode, whisper_model=whisper_model,
                                       language=language, speech=not no_speech,
                                       stems=stems, progress=lambda m: status.update(m))
            mapping, map_warnings = run_map(job_dir, clips, seed=seed, snap=snap, fit=fit,
                                            aroll=aroll, bars=bars,
                                            progress=lambda m: status.update(m))
            if no_style:
                (job_dir / "style.json").unlink(missing_ok=True)
            else:
                map_warnings = [*map_warnings, *(
                    f"style: {n}" for n in
                    run_style(job_dir, progress=lambda m: status.update(m)).notes)]
            results = run_export(job_dir, to, progress=lambda m: status.update(m))
    except VrecError as exc:
        raise _fail(exc) from exc
    console.print(f"[bold]Job {job_obj.job_id}[/]: {bp.mode.value}, {bp.stats.shot_count} shots, "
                  + (f"{bp.audio.bpm:.1f} BPM, " if bp.audio else "")
                  + f"{len(mapping.placements)} slots ({len(mapping.snaps)} snapped to beats)")
    for w in [*warnings, *map_warnings]:
        console.print(f"[yellow]! {w}[/]")
    if not _print_exports(results):
        raise typer.Exit(code=1)


@app.command()
def exporters() -> None:
    """List the available exporters."""
    t = Table(title="Exporters")
    for col in ("name", "also", "output", "what"):
        t.add_column(col)
    for exp in all_exporters():
        t.add_row(exp.name, ", ".join(exp.aliases), ", ".join(exp.file_types), exp.description)
    console.print(t)


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address (keep it local: no auth)")]
    = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port")] = 8765,
    open_browser: Annotated[bool, typer.Option("--open", help="Open the web page")] = False,
    workdir: WorkdirOpt = config.DEFAULT_WORKDIR,
) -> None:
    """Start the web page and local API at http://127.0.0.1:8765 (paste a link there)."""
    import threading
    import webbrowser

    import uvicorn

    from vrec.api.main import create_app

    local = host in ("127.0.0.1", "localhost", "::1")
    if not local:
        console.print("[yellow]! The API has no authentication; anyone who can reach "
                      f"{host}:{port} can read your job files. Desktop helpers (file "
                      "dialogs, Explorer, Resolve) are off.[/]")
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"
    import socket

    with socket.socket() as probe:
        probe.settimeout(0.5)
        if probe.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "::") else host, port)) == 0:
            console.print(f"Something is already running on {url} (vrec started earlier?).")
            if open_browser:
                webbrowser.open(url)
            return
    console.print(f"vrec is running: [bold]{url}[/]  (close this window to stop it)")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(workdir.resolve(), desktop=local), host=host, port=port,
                log_level="warning")


@app.command(name="resolve-script")
def resolve_script() -> None:
    """Install the one-click import check into DaVinci Resolve's Scripts menu."""
    import json

    from vrec.config import state_dir
    from vrec.resolve.check import install_for_job, install_script

    try:
        info = state_dir() / "last_export.json"
        xml = None
        if info.is_file():
            xml = Path(json.loads(info.read_text(encoding="utf-8"))["xml"])
        if xml is not None and xml.is_file():
            dst = install_for_job(xml.parent.parent.parent)
        else:
            dst = install_script()
    except (VrecError, OSError, ValueError, KeyError) as exc:
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"Installed {dst}")
    console.print("In Resolve (restart it if it was open): open any project, then "
                  "[bold]Workspace > Scripts > vrec_import_latest[/]. It imports the newest "
                  "export and copies a report to the clipboard. Then run "
                  "[bold]vrec check-resolve <job>[/]. Run [bold]vrec resolve-script[/] again "
                  "after each new export (the web page does this for you).")


@app.command(name="check-resolve")
def check_resolve(job: Annotated[str, typer.Argument(help="Job id or job folder")],
                  paste: Annotated[bool, typer.Option(
                      "--paste", help="Paste the VREC_REPORT line from Resolve's console "
                      "instead of reading the file or clipboard")] = False,
                  workdir: WorkdirOpt = config.DEFAULT_WORKDIR) -> None:
    """Compare Resolve's import report with what vrec exported."""
    from vrec.resolve.check import compare

    text = typer.prompt("Paste the VREC_REPORT line") if paste else None
    try:
        ok, checks = compare(resolve_job_dir(workdir, job), report_text=text)
    except VrecError as exc:
        raise _fail(exc) from exc
    for name, value in checks.items():
        console.print(f"  [{'red' if value.startswith('FAIL') else 'green'}]{name}: {value}[/]")
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def show(job: Annotated[str, typer.Argument(help="Job id or job folder")],
         workdir: WorkdirOpt = config.DEFAULT_WORKDIR) -> None:
    """Show a job's state."""
    try:
        job_dir = resolve_job_dir(workdir, job)
    except VrecError as exc:
        raise _fail(exc) from exc
    loaded = load_job(job_dir)
    assert loaded is not None
    _print_job(loaded, job_dir)


@app.command()
def probe(file: Annotated[Path, typer.Argument(help="Any media file")]) -> None:
    """Print what ffprobe sees (debug helper)."""
    try:
        result = probe_file(file)
    except VrecError as exc:
        raise _fail(exc) from exc
    table = Table(title=file.name, show_header=False)
    table.add_column(style="bold cyan")
    table.add_column()
    for key, value in result.model_dump().items():
        table.add_row(key, str(value))
    console.print(table)


if __name__ == "__main__":
    app()
