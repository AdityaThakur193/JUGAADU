"""Install the in-Resolve import check script and compare its report with the export."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vrec import config
from vrec.config import state_dir
from vrec.errors import InputError

SCRIPT = Path(__file__).with_name("vrec_check_import.py")
# Resolve lists Python scripts only when it finds a Python install it supports (the Microsoft
# Store Python isn't found), so a Lua twin is installed too: Lua is built into Resolve.
LUA_SCRIPT = Path(__file__).with_name("vrec_check_import.lua")
# Name it gets in Resolve's Workspace > Scripts menu (it imports the newest export).
MENU_NAME = "vrec_import_latest.lua"
TITLE_PLACEHOLDER = "local TITLE = nil -- @VREC_TITLE@"
SUBS_PLACEHOLDER = "local SUBS = nil -- @VREC_SUBS@"
CLIPS_PLACEHOLDER = "local CLIPS = {} -- @VREC_CLIPS@"
TRANSITIONS_PLACEHOLDER = "local TRANSITIONS = {} -- @VREC_TRANSITIONS@"
PROOF_PLACEHOLDER = "local PROOF = nil -- @VREC_PROOF@"


@dataclass(frozen=True)
class ScriptStyle:
    """What the Resolve script adds on top of the plain timeline.xml."""

    job: str
    clips: dict[int, dict[str, str | float | Path]] = field(default_factory=dict)
    transitions: list[tuple[int, str, int]] = field(default_factory=list)  # clip, kind, frames
    srt: Path | None = None
    srt_first_frame: int = 0
    srt_lines: int = 0
    proof_dir: Path | None = None
    proof_frames: list[int] = field(default_factory=list)


def resolve_lut_dir() -> Path:
    """Resolve's LUT folder on Windows, where its own LUTs live and the LUT list is read."""
    base = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    return base / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "LUT"


def resolve_scripts_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise InputError("APPDATA is not set; can't find Resolve's scripts folder.")
    return (Path(appdata) / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "Fusion"
            / "Scripts" / "Utility")


XML_PLACEHOLDER = "local XML_PATH = nil -- @VREC_XML_PATH@"
REPORT_MARK = "VREC_REPORT "


def lua_long_string(text: str) -> str:
    """A Lua long-bracket string literal that can't be closed early by the text."""
    level = 0
    # the closing bracket must not appear inside, nor be completed by a trailing "]"
    while f"]{'=' * level}]" in text + "]":
        level += 1
    eq = "=" * level
    return f"[{eq}[{text}]{eq}]"


def clean_title(title: str, limit: int = 40) -> str:
    """Letters, digits and accents/vowel signs of any script, plus - _ ( ): Resolve refuses
    timeline names with | # and similar."""
    kept = "".join(ch if ch in "-_()" or unicodedata.category(ch)[0] in "LNM" else " "
                   for ch in title)
    short = " ".join(kept.split())[:limit]
    while short and len(kept.split()) > 1 and unicodedata.category(short[-1]) == "Mn":
        short = short[:-1]  # don't end on a stray vowel sign
    return short.strip()


def _bake_style(lua: str, style: ScriptStyle, lut_dir: Path) -> str:
    """Write the style into the script as Lua tables (it can't read files itself)."""
    notes: list[str] = []
    folder = lut_dir / "vrec" / style.job  # per job: earlier timelines keep their own LUTs
    rows = []
    for number, want in sorted(style.clips.items()):
        cells = [f"fit = {lua_long_string(str(want.get('fit', 'fill')))}"]
        if "zoom" in want:
            cells.append(f"zoom = {float(str(want['zoom'])):.4f}")
        for side in ("fade_in", "fade_out"):
            if side in want:
                cells.append(f"{side} = {int(str(want[side]))}")
        src = want.get("lut")
        if isinstance(src, Path):
            # named by content, so Resolve never shows a cached older LUT of the same name
            digest = hashlib.sha1(src.read_bytes()).hexdigest()[:8]
            dst = folder / f"{number:03d}_{digest}.cube"
            try:
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                lut_path = dst
            except OSError as exc:  # no write access there: use the job's own copy
                notes.append(f"LUT folder not writable ({exc.strerror})")
                lut_path = src
            cells.append(f"lut = {lua_long_string(str(lut_path))}")
            cells.append(f"rel = {lua_long_string(f'vrec/{style.job}/{dst.name}')}")
        rows.append(f"[{number}] = {{ {', '.join(cells)} }}")
    mark = " -- written by vrec" + "".join(f"; {n}" for n in dict.fromkeys(notes))
    lua = lua.replace(CLIPS_PLACEHOLDER, f"local CLIPS = {{ {', '.join(rows)} }}{mark}")
    moves = ", ".join(f"{{ clip = {c}, kind = {lua_long_string(k)}, frames = {n} }}"
                      for c, k, n in style.transitions)
    lua = lua.replace(TRANSITIONS_PLACEHOLDER, f"local TRANSITIONS = {{ {moves} }}{mark}")
    if style.srt is not None and style.srt_lines:
        lua = lua.replace(SUBS_PLACEHOLDER, (
            f"local SUBS = {{ path = {lua_long_string(str(style.srt))}, "
            f"first = {style.srt_first_frame}, count = {style.srt_lines} }}{mark}"))
    if style.proof_dir is not None:
        frames = ", ".join(str(f) for f in style.proof_frames)
        lua = lua.replace(PROOF_PLACEHOLDER, (
            f"local PROOF = {{ dir = {lua_long_string(str(style.proof_dir))}, "
            f"frames = {{ {frames} }} }}{mark}"))
    return lua


def style_for_job(job_dir: Path) -> ScriptStyle:
    """Everything the Resolve script should add for this job, limited to what the clips'
    spare footage allows."""
    from vrec.export.timeline import apply_style_speeds
    from vrec.export.xml_fcp7 import transition_half
    from vrec.jobs.runner import load_blueprint_for, load_mapping, load_style
    from vrec.timeutil import seconds_to_frames

    bp = load_blueprint_for(job_dir)
    plan = load_style(job_dir)
    mapping = apply_style_speeds(load_mapping(job_dir), plan)
    fps = mapping.fps
    clips: dict[int, dict[str, str | float | Path]] = {}
    moves: list[tuple[int, str, int]] = []
    if not all(p.role == "reference" for p in mapping.placements):
        clips = {i: {"fit": "fit" if p.fit.value == "fit" else "fill"}
                 for i, p in enumerate(mapping.placements, 1)}
    if plan is not None:
        number = {p.index: i for i, p in enumerate(mapping.placements, 1)}
        for c in plan.clips:
            row = clips.setdefault(number[c.index], {"fit": "fill"}) if c.index in number else {}
            if c.zoom_to != 1.0:
                row["zoom"] = c.zoom_to
            if c.fade_in:
                row["fade_in"] = c.fade_in
            if c.fade_out:
                row["fade_out"] = c.fade_out
            if c.lut and Path(c.lut).is_file():
                row["lut"] = Path(c.lut)
        for t in plan.transitions:
            half = transition_half(t, mapping.placements, fps)
            at = next((i for i, p in enumerate(mapping.placements, 1)
                       if p.timeline_start == t.at_frame), None)
            if at is not None and half >= 2:
                moves.append((at, t.kind, 2 * half))
    out = job_dir / "exports" / "fcp7xml"
    proof = out / "resolve_proof"
    proof.mkdir(parents=True, exist_ok=True)
    for pattern in ("frame_*.jpg", "result_*.jpg", "timeline_from_resolve.xml"):
        for old in proof.glob(pattern):  # an earlier import's proof would mislead
            old.unlink()
    # each clip near both ends (shows the zoom), and the middle of each transition
    picks: list[int] = []
    for p in mapping.placements[:config.PROOF_MAX_CLIPS]:
        picks += [p.timeline_start + p.frames // 4, p.timeline_start + p.frames * 3 // 4]
    picks += [mapping.placements[c - 1].timeline_start
              for c, _, _ in moves[:config.PROOF_MAX_CLIPS]]
    lines = bp.caption_lines
    return ScriptStyle(
        job=job_dir.name, clips=clips, transitions=moves,
        srt=out / "captions.srt" if lines else None,
        srt_first_frame=seconds_to_frames(lines[0].start_s, fps) if lines else 0,
        srt_lines=len(lines), proof_dir=proof.resolve(), proof_frames=sorted(set(picks)))


def install_script(target_dir: Path | None = None, xml: Path | None = None,
                   title: str | None = None, style: ScriptStyle | None = None,
                   lut_dir: Path | None = None) -> Path:
    """Copy the Lua check script (and its Python twin) into Resolve's Scripts/Utility.

    Resolve 21's script sandbox can't read files, so the newest export's timeline.xml path
    (from last_export.json, or `xml`) is written into the Lua script. Run it again after
    each export. `title` names the imported timeline. Returns the Lua script's path."""
    target_dir = target_dir or resolve_scripts_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SCRIPT, target_dir / SCRIPT.name)
    if xml is None:
        info_path = state_dir() / "last_export.json"
        if info_path.is_file():
            xml = Path(json.loads(info_path.read_text(encoding="utf-8"))["xml"])
    lua = LUA_SCRIPT.read_text(encoding="utf-8")
    if xml is not None:
        lua = lua.replace(XML_PLACEHOLDER,
                          f"local XML_PATH = {lua_long_string(str(xml))} -- written by vrec")
    if title:
        # plain characters only: Resolve rejects timeline names with | # and similar
        clean = clean_title(title)
        lua = lua.replace(TITLE_PLACEHOLDER,
                          f"local TITLE = {lua_long_string(clean)} -- written by vrec")
    if style is not None:
        lua = _bake_style(lua, style, lut_dir or resolve_lut_dir())
    (target_dir / LUA_SCRIPT.name).unlink(missing_ok=True)  # older installs used this name
    dst = target_dir / MENU_NAME
    tmp = dst.with_name(dst.name + f".{os.getpid()}.tmp")
    tmp.write_text(lua, encoding="utf-8")
    os.replace(tmp, dst)  # Resolve never sees a half-written script
    return dst


def install_for_job(job_dir: Path, target_dir: Path | None = None,
                    lut_dir: Path | None = None) -> Path:
    """Point Resolve's vrec_import_latest at a job: its timeline.xml, title, lyrics/captions
    (captions.srt) and colour-match LUTs from style.json."""
    from vrec.jobs.runner import load_job

    xml = job_dir / "exports" / "fcp7xml" / "timeline.xml"
    if not xml.is_file():
        raise InputError(f"{job_dir.name} has no Resolve timeline yet.",
                         hint=f"Run: vrec export {job_dir.name} --to resolve")
    job = load_job(job_dir)
    title = (job.source.title if job and job.source else None) or job_dir.name
    return install_script(target_dir, xml=xml.resolve(), title=title,
                          style=style_for_job(job_dir), lut_dir=lut_dir)


def read_clipboard() -> str:
    """The Windows clipboard as text ('' if unavailable). No extra packages needed."""
    if os.name != "nt":
        return ""
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout or ""


def report_from_text(text: str) -> dict[str, Any] | None:
    """Find the script's 'VREC_REPORT {...}' line in pasted or copied text."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(REPORT_MARK):
            try:
                data = json.loads(line[len(REPORT_MARK):])
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


def compare(job_dir: Path, report_text: str | None = None) -> tuple[bool, dict[str, str]]:
    """Check Resolve's import report against what was written. The report comes from
    exports/fcp7xml/resolve_import_report.json, else from `report_text` (a pasted
    VREC_REPORT line), else from the clipboard (where the Lua script copies it)."""
    xml_dir = job_dir / "exports" / "fcp7xml"
    report_path = xml_dir / "resolve_import_report.json"
    info_path = state_dir() / "last_export.json"
    report: dict[str, Any] | None = None
    if report_text is not None:
        report = report_from_text(report_text)
    else:
        report = report_from_text(read_clipboard())
        if report is None and report_path.is_file():
            report = json.loads(report_path.read_text(encoding="utf-8"))
    if report is None:
        raise InputError(
            f"No Resolve report found (no file in {xml_dir}, no VREC_REPORT line on the "
            "clipboard).",
            hint="Run `vrec resolve-script`, then in Resolve: Workspace > Scripts > "
                 "vrec_import_latest, then run this again. Or copy the VREC_REPORT line from "
                 "Resolve's console (Workspace > Console) and run this with --paste.",
        )
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.is_file() else {}
    expected = info.get("expected", {})
    checks: dict[str, str] = {}
    if not report.get("ok"):
        return False, {"import": "FAIL: " + str(report.get("error", "unknown error"))[-500:]}
    checks["import"] = f"ok: {report.get('product', 'Resolve')} built '{report['timeline']}'"
    if info.get("xml") and report.get("xml") and \
            Path(str(report["xml"])).resolve() != Path(str(info["xml"])).resolve():
        checks["export"] = (f"FAIL: the report is for {report['xml']}, but the newest export is "
                            f"{info['xml']} (run vrec resolve-script, then the Resolve script "
                            "again)")

    def cmp(name: str, got: object, want: object, tol: float = 0) -> None:
        try:
            ok = abs(float(got) - float(want)) <= tol  # type: ignore[arg-type]
        except (TypeError, ValueError):
            ok = got == want
        checks[name] = f"{'ok' if ok else 'FAIL'}: Resolve {got}, expected {want}"

    if expected:
        cmp("V1 clips", report.get("v1_clips"), expected.get("v1_clips"))
        cmp("V1 length (frames)", report.get("v1_total_frames"), expected.get("frames"), 1)
        cmp("markers", report.get("markers"), expected.get("markers"))
        cmp("width", report.get("width"), expected.get("width"))
        cmp("height", report.get("height"), expected.get("height"))
        cmp("fps", report.get("fps"), round(float(expected.get("fps", 0)), 3), 0.01)
    offline = report.get("offline_clips") or []
    checks["media"] = ("ok: all clips linked" if not offline
                       else f"FAIL: {len(offline)} offline, e.g. {offline[:3]}")
    if report.get("style"):
        checks["style"] = ("FAIL: " if report.get("style_errors") else "ok: ") + \
            str(report["style"])
    return all(v.startswith("ok") for v in checks.values()), checks
