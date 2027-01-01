"""Local HTTP API and web page: queue a job, poll its per-stage status, download its files.

Local only, no auth: `vrec serve` binds 127.0.0.1. One background worker runs jobs one at a
time (analysis and rendering already use every core).

    GET  /                        -> the web page (paste a link, watch it run)
    POST /jobs                    -> 202 {"job_id": ..., "state": "queued"}
    GET  /jobs                    -> recent jobs in the workdir
    GET  /jobs/{job_id}           -> state, per-stage status, exports, files
    GET  /jobs/{job_id}/files/{p} -> one file from the job folder

Desktop helpers (only with desktop=True, which `vrec serve` sets; they act on this PC):

    GET/PUT /settings             -> remembered clips folder and options
    POST /pick                    -> native Windows folder/file dialog, returns the path
    POST /jobs/{job_id}/open      -> open the job's export folder in Explorer
    POST /jobs/{job_id}/resolve   -> point Resolve's vrec_import_latest script at this job
    POST /resolve/launch          -> start DaVinci Resolve
"""

from __future__ import annotations

import json
import os
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from vrec import config
from vrec.config import state_dir
from vrec.errors import VrecError
from vrec.ingest import download as dl
from vrec.jobs.runner import job_id_for, load_job, run_pipeline
from vrec.models import FitMode, StageStatus, VideoMode

WEB_PAGE = Path(__file__).with_name("web") / "index.html"
RESOLVE_EXE = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / \
    "Blackmagic Design" / "DaVinci Resolve" / "Resolve.exe"


class Settings(BaseModel):
    clips: str = ""
    captions: bool = True
    preview: bool = True
    bars: bool = False
    language: str = ""
    cookies_from_browser: str = ""
    open_resolve: bool = True


class PickRequest(BaseModel):
    kind: str = Field(default="folder", description="folder | video")
    start: str | None = None


class JobRequest(BaseModel):
    url: str | None = Field(default=None, description="Video link")
    input: str | None = Field(default=None, description="Local video file (absolute path)")
    clips: str | None = Field(default=None, description="Folder of your clips (absolute path)")
    to: str = "resolve,preview"
    mode: VideoMode | None = None
    section: str | None = Field(default=None, description="e.g. 00:30-01:10")
    cookies: str | None = Field(default=None, description="Netscape cookies.txt path")
    cookies_from_browser: str | None = None
    whisper_model: str = config.WHISPER_MODEL
    language: str | None = None
    no_speech: bool = False
    stems: bool = False
    seed: int = config.DEFAULT_SEED
    snap: bool | None = None
    fit: FitMode = FitMode.CROP_CENTER
    aroll: str | None = None
    bars: bool = Field(default=False, description="Keep the reference's black bars")


@dataclass
class _Run:
    job_id: str
    state: str = "queued"  # queued | running | done | failed
    message: str = ""
    error: str | None = None
    hint: str | None = None
    warnings: list[str] = field(default_factory=list)
    exports: list[dict[str, Any]] = field(default_factory=list)
    queued_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    finished_at: str | None = None
    resolve_script: str | None = None
    resolve_opened: bool = False


def create_app(workdir: Path | None = None, desktop: bool = False,
               resolve_scripts: Path | None = None) -> FastAPI:
    """desktop=True turns on the helpers that act on this PC (dialogs, Explorer, Resolve).
    resolve_scripts overrides Resolve's Scripts/Utility folder (tests)."""
    workdir = (workdir or config.DEFAULT_WORKDIR).resolve()
    app = FastAPI(title="vrec", description="Video structure recreator (local only)")
    runs: dict[str, _Run] = {}
    lock = threading.Lock()
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vrec-job")
    settings_path = state_dir() / "web_settings.json"

    @app.middleware("http")
    async def local_only(request: Request, call_next: Any) -> Any:
        """Refuse requests a website in the user's browser could forge: a foreign Host
        header (DNS rebinding) and state-changing requests without the page's own header
        (cross-site form/fetch posts can't set custom headers without CORS approval)."""
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if desktop and host not in ("127.0.0.1", "localhost", "::1", "testserver"):
            return JSONResponse({"detail": "vrec only answers on localhost."}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and \
                request.headers.get("x-vrec") != "1":
            return JSONResponse({"detail": "Missing X-Vrec header (use the vrec page or "
                                           "send X-Vrec: 1)."}, status_code=403)
        return await call_next(request)

    def need_desktop() -> None:
        if not desktop:
            raise HTTPException(403, "Desktop helpers are off (start with `vrec serve`).")

    def resolve_points_at(xml: Path) -> bool:
        """Is Resolve's vrec_import_latest script currently set to import this timeline?"""
        from vrec.resolve.check import MENU_NAME, resolve_scripts_dir

        try:
            script = (resolve_scripts or resolve_scripts_dir()) / MENU_NAME
            return str(xml.resolve()) in script.read_text(encoding="utf-8")
        except (OSError, VrecError):
            return False

    def point_resolve(job_id: str) -> str:
        """Install the Resolve menu script with this job's timeline, lyrics and LUTs."""
        from vrec.resolve.check import install_for_job

        if not (workdir / job_id / "exports" / "fcp7xml" / "timeline.xml").is_file():
            raise HTTPException(409, "This job has no Resolve timeline yet.")
        lut_dir = resolve_scripts.parent / "LUT" if resolve_scripts else None
        return str(install_for_job(workdir / job_id, resolve_scripts, lut_dir))

    def execute(run: _Run, req: JobRequest) -> None:
        def progress(msg: str) -> None:
            run.message = msg

        run.state = "running"
        try:
            _dir, warnings, results = run_pipeline(
                workdir, url=req.url, input_file=Path(req.input) if req.input else None,
                clips_dir=Path(req.clips) if req.clips else None, targets=req.to,
                mode=req.mode, section=req.section,
                cookies_file=Path(req.cookies) if req.cookies else None,
                cookies_from_browser=req.cookies_from_browser,
                whisper_model=req.whisper_model, language=req.language,
                speech=not req.no_speech, stems=req.stems, seed=req.seed, snap=req.snap,
                fit=req.fit, aroll=req.aroll, bars=req.bars,
                progress=progress)
            run.warnings = warnings
            run.exports = [{
                "exporter": r.exporter, "ok": r.ok, "checks": r.checks, "notes": r.notes,
                "files": [_rel(p, workdir / run.job_id) for p in r.files],
            } for r in results]
            failed = [r.exporter for r in results if not r.ok]
            if desktop and any(r.exporter == "fcp7xml" and r.ok for r in results):
                try:
                    run.resolve_script = point_resolve(run.job_id)
                except Exception as exc:  # noqa: BLE001 - a helper must not fail the job
                    run.warnings.append(f"could not set up the Resolve import script: {exc}")
                if run.resolve_script and get_settings().open_resolve:
                    run.resolve_opened = _launch_resolve_if_closed()
            run.state = "failed" if failed else "done"
            run.error = f"exporter checks failed: {', '.join(failed)}" if failed else None
        except VrecError as exc:
            run.state, run.error, run.hint = "failed", exc.message, exc.hint
        except Exception as exc:  # noqa: BLE001 - report anything to the poller
            run.state = "failed"
            run.error = f"{type(exc).__name__}: {exc}"
            run.hint = traceback.format_exc(limit=3)
        finally:
            run.message = ""
            run.finished_at = datetime.now(UTC).isoformat(timespec="seconds")

    @app.post("/jobs", status_code=202)
    def create_job(req: JobRequest) -> dict[str, Any]:
        if (req.url is None) == (req.input is None):
            raise HTTPException(400, "Give exactly one of: url, input.")
        try:
            if req.url is not None:
                dl.validate_url(req.url)
                dl.check_not_drm(req.url)
                job_id = job_id_for(req.url, None, req.section)
            else:
                path = Path(req.input or "")
                if not path.is_file():
                    raise HTTPException(400, f"Input file not found: {path}")
                job_id = job_id_for(None, path, req.section)
            if req.clips and not Path(req.clips).is_dir():
                raise HTTPException(400, f"Clips folder not found: {req.clips}")
        except VrecError as exc:
            raise HTTPException(400, exc.message + (f" ({exc.hint})" if exc.hint else "")) \
                from exc
        with lock:
            existing = runs.get(job_id)
            if existing and existing.state in ("queued", "running"):
                return {"job_id": job_id, "state": existing.state, "note": "already queued"}
            run = _Run(job_id)
            runs[job_id] = run
        worker.submit(execute, run, req)
        return {"job_id": job_id, "state": run.state}

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        job_dir = _job_dir(workdir, job_id)
        run = runs.get(job_id)
        try:
            job = load_job(job_dir) if job_dir.is_dir() else None
        except (OSError, ValueError):
            job = None  # being written right now, or damaged
        if run is None and job is None:
            raise HTTPException(404, f"No job {job_id!r}.")
        out: dict[str, Any] = {"job_id": job_id}
        if run is not None:
            out.update(state=run.state, message=run.message, error=run.error, hint=run.hint,
                       warnings=run.warnings, exports=run.exports, queued_at=run.queued_at,
                       finished_at=run.finished_at, resolve_script=run.resolve_script,
                       resolve_opened=run.resolve_opened)
        elif job is not None:
            out["state"] = _state_from_stages(job.stages)
        if job is not None:
            out["title"] = job.source.title if job.source else None
            out["url"] = job.input.url or job.input.file
            xml = job_dir / "exports" / "fcp7xml" / "timeline.xml"
            if xml.is_file():
                out["xml_path"] = str(xml.resolve())
                out["resolve_pointed"] = desktop and resolve_points_at(xml)
            out["stages"] = {k: v.value for k, v in job.stages.items()}
            out["files"] = sorted(_rel(p, job_dir) for p in job_dir.rglob("*")
                                  if p.is_file() and "analysis" not in p.parts)
        return out

    @app.get("/", response_class=HTMLResponse)
    def page() -> HTMLResponse:
        return HTMLResponse(WEB_PAGE.read_text(encoding="utf-8"))

    app.mount("/web", StaticFiles(directory=WEB_PAGE.parent), name="web")

    @app.get("/jobs")
    def list_jobs(limit: int = 20) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        dirs = sorted((d for d in workdir.iterdir() if (d / "job.json").is_file()),
                      key=lambda d: (d / "job.json").stat().st_mtime, reverse=True) \
            if workdir.is_dir() else []
        for d in dirs[:max(1, min(limit, 200))]:
            try:
                job = load_job(d)
            except (OSError, ValueError):
                continue
            if job is None:
                continue
            run = runs.get(d.name)
            out.append({
                "job_id": d.name,
                "title": job.source.title if job.source else None,
                "url": job.input.url or job.input.file,
                "created_at": job.created_at,
                "state": run.state if run else _state_from_stages(job.stages),
                "has_resolve": (d / "exports" / "fcp7xml" / "timeline.xml").is_file(),
                "has_preview": (d / "exports" / "preview" / "preview.mp4").is_file(),
                "shot_seconds": _shot_seconds(d),
            })
        return out

    @app.get("/settings")
    def get_settings() -> Settings:
        try:
            return Settings.model_validate_json(settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return Settings()

    @app.put("/settings")
    def put_settings(new: Settings) -> Settings:
        need_desktop()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(new.model_dump_json(indent=2), encoding="utf-8")
        return new

    @app.post("/pick")
    def pick(req: PickRequest) -> dict[str, str | None]:
        need_desktop()
        return {"path": _native_dialog(req.kind, req.start)}

    @app.post("/jobs/{job_id}/open")
    def open_folder(job_id: str) -> dict[str, str]:
        need_desktop()
        job_dir = _job_dir(workdir, job_id)
        folder = job_dir / "exports"
        if not folder.is_dir():
            folder = job_dir
        if not folder.is_dir():
            raise HTTPException(404, f"No job {job_id!r}.")
        os.startfile(folder)  # Windows only, local only
        return {"opened": str(folder)}

    @app.post("/jobs/{job_id}/resolve")
    def send_to_resolve(job_id: str) -> dict[str, str]:
        need_desktop()
        _job_dir(workdir, job_id)
        return {"script": point_resolve(job_id)}

    @app.post("/resolve/launch")
    def launch_resolve() -> dict[str, str]:
        need_desktop()
        if not RESOLVE_EXE.is_file():
            raise HTTPException(404, f"DaVinci Resolve not found at {RESOLVE_EXE}.")
        if _resolve_running():
            return {"launched": "", "note": "Resolve is already running"}
        os.startfile(RESOLVE_EXE)
        return {"launched": str(RESOLVE_EXE)}

    @app.get("/jobs/{job_id}/files/{path:path}")
    def get_file(job_id: str, path: str) -> FileResponse:
        job_dir = _job_dir(workdir, job_id).resolve()
        target = (job_dir / path).resolve()
        if not target.is_relative_to(job_dir) or not target.is_file():
            raise HTTPException(404, "No such file in this job.")
        return FileResponse(target, filename=target.name)

    return app


def _resolve_running() -> bool:
    """Is DaVinci Resolve already open? (tasklist, so no extra packages.)"""
    import subprocess

    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/NH"],
                             capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "resolve.exe" in out.lower()


def _launch_resolve_if_closed() -> bool:
    """Start Resolve when it's installed and not running. True if it was started."""
    if not RESOLVE_EXE.is_file() or _resolve_running():
        return False
    try:
        os.startfile(RESOLVE_EXE)  # Windows only, local only
    except OSError:
        return False
    return True


def _shot_seconds(job_dir: Path) -> list[float]:
    """Length of each reference shot, for the page's list of earlier edits."""
    try:
        bp = json.loads((job_dir / "blueprint.json").read_text(encoding="utf-8"))
        return [round(float(s["duration_s"]), 2) for s in bp["shots"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []  # not analysed yet, or being written right now


def _state_from_stages(stages: dict[str, StageStatus]) -> str:
    if any(v == StageStatus.FAILED for v in stages.values()):
        return "failed"
    if stages.get("map") == StageStatus.DONE and any(k.startswith("export:") for k in stages):
        return "done"
    return "incomplete"


def _native_dialog(kind: str, start: str | None) -> str | None:
    """A Windows folder / video-file picker, shown on this PC (the server is local).
    Runs Tk in its own thread so it never touches the server's event loop."""
    result: list[str | None] = [None]

    def show() -> None:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if kind == "video":
                exts = " ".join(f"*{e}" for e in config.CLIP_EXTENSIONS)
                chosen = filedialog.askopenfilename(
                    parent=root, title="Choose the reference video", initialdir=start or None,
                    filetypes=[("Video", exts), ("All files", "*.*")])
            else:
                chosen = filedialog.askdirectory(parent=root, title="Choose your clips folder",
                                                 initialdir=start or None, mustexist=True)
            result[0] = str(Path(chosen)) if chosen else None
        finally:
            root.destroy()

    t = threading.Thread(target=show, daemon=True)
    t.start()
    t.join(timeout=600)
    return result[0]


def _job_dir(workdir: Path, job_id: str) -> Path:
    if not job_id or any(c in job_id for c in "/\\:."):
        raise HTTPException(404, f"No job {job_id!r}.")
    return workdir / job_id


def _rel(p: Path, base: Path) -> str:
    try:
        return p.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(p)
