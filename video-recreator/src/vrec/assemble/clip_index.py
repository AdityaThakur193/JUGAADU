"""Probe my clips and score their motion. Results are cached per file (path + size + mtime)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np

from vrec import config
from vrec.assemble.moments import scan_clip
from vrec.errors import ClipsError, VrecError
from vrec.ingest.probe import probe
from vrec.models import ClipInfo
from vrec.timeutil import aspect_label

INDEX_FILE = "clip_index.json"


def list_clips(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise ClipsError(f"Clips folder not found: {folder}")
    clips = sorted(
        (p for p in folder.rglob("*")
         if p.suffix.lower() in config.CLIP_EXTENSIONS and p.is_file()
         and not p.name.startswith(".")),
        key=lambda p: (p.name.lower(), str(p).lower()),
    )
    if not clips:
        raise ClipsError(
            f"No video clips in {folder} or its subfolders.",
            hint=f"Supported types: {', '.join(config.CLIP_EXTENSIONS)}",
        )
    return clips


def index_clip(path: Path) -> ClipInfo:
    p = probe(path)
    if p.frame_count <= 0:
        raise ClipsError(f"{path.name}: no video frames.")
    scan = scan_clip(path, p.width, p.height, float(Fraction(*p.fps_rational)), p.frame_count)
    diffs = scan.motion
    step = max(1, -(-len(diffs) // config.CLIP_MOTION_MAX_SAMPLES))  # ceil division
    # Sample by averaging blocks of `step` frames so short bursts of motion still count.
    if diffs.size:
        pad = (-diffs.size) % step
        blocks = np.pad(diffs, (0, pad), mode="edge").reshape(-1, step).mean(axis=1)
        quality = np.pad(scan.quality, (0, pad), mode="edge").reshape(-1, step).mean(axis=1)
    else:
        blocks = quality = np.zeros(1)
    st = path.stat()
    return ClipInfo(
        path=str(path.resolve()),
        name=path.name,
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
        fps_rational=p.fps_rational,
        frame_count=p.frame_count,
        duration_s=p.duration_s,
        width=p.width,
        height=p.height,
        aspect=aspect_label(p.width, p.height),
        has_audio=p.has_audio,
        motion_energy=round(float(diffs[1:].mean()) if diffs.size > 1 else 0.0, 5),
        motion=[round(float(v), 5) for v in blocks],
        motion_step=step,
        quality=[round(float(v), 3) for v in quality],
        looks=scan.looks,
        index_version=config.CLIP_INDEX_VERSION,
    )


def _load_cache(cache_file: Path) -> dict[str, ClipInfo]:
    if not cache_file.is_file():
        return {}
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return {k: ClipInfo.model_validate(v) for k, v in raw.items()}
    except (ValueError, TypeError):
        return {}


def build_index(
    folder: Path,
    cache_file: Path,
    force: bool = False,
    progress: Callable[[str], None] = lambda _m: None,
) -> tuple[list[ClipInfo], list[str]]:
    """Index every clip in `folder`. Unreadable clips are skipped with a warning."""
    cache = {} if force else _load_cache(cache_file)
    clips: list[ClipInfo] = []
    warnings: list[str] = []
    paths = list_clips(folder)
    todo: list[Path] = []
    for path in paths:
        st = path.stat()
        hit = cache.get(str(path.resolve()))
        if not (hit and hit.size_bytes == st.st_size and hit.mtime_ns == st.st_mtime_ns
                and hit.index_version == config.CLIP_INDEX_VERSION):
            todo.append(path)

    def index(path: Path) -> ClipInfo | str:
        try:
            return index_clip(path)
        except VrecError as exc:
            return f"skipped {path.name}: {exc.message}"

    failed: set[str] = set()
    with ThreadPoolExecutor(max_workers=config.MOMENT_WORKERS) as pool:
        for n, (path, got) in enumerate(zip(todo, pool.map(index, todo), strict=True), 1):
            progress(f"watching your clips: {n}/{len(todo)}")
            key = str(path.resolve())
            if isinstance(got, str):
                warnings.append(got)
                failed.add(key)
            else:
                cache[key] = got
    clips += [cache[k] for p in paths if (k := str(p.resolve())) not in failed]
    tmp = cache_file.with_name(f"{cache_file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({k: v.model_dump() for k, v in cache.items()}), encoding="utf-8")
    os.replace(tmp, cache_file)
    if not clips:
        raise ClipsError(f"None of the {len(paths)} clips in {folder} could be read.")
    return clips, warnings
