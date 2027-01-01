"""Exporter protocol + registry. Adding an exporter = one module that calls `register`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeVar

from vrec.errors import InputError
from vrec.models import Blueprint, Mapping


@dataclass
class ExportOptions:
    job_dir: Path
    burn_captions: bool = True
    progress: Callable[[str], None] = lambda _m: None


@dataclass
class ExportResult:
    exporter: str
    out_dir: Path
    files: list[Path]
    checks: dict[str, str] = field(default_factory=dict)  # check name -> "ok: ..." / "FAIL: ..."
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(not v.startswith("FAIL") for v in self.checks.values())


class Exporter(Protocol):
    name: str
    aliases: tuple[str, ...]
    file_types: tuple[str, ...]
    description: str

    def export(self, blueprint: Blueprint, mapping: Mapping, out_dir: Path,
               opts: ExportOptions) -> ExportResult: ...


_REGISTRY: dict[str, Exporter] = {}


T = TypeVar("T")


def register(cls: type[T]) -> type[T]:
    """Class decorator: instantiate the exporter and register it under its name + aliases."""
    exporter: Exporter = cls()  # type: ignore[assignment]
    for key in (exporter.name, *exporter.aliases):
        _REGISTRY[key] = exporter
    return cls


def _load_builtin() -> None:
    # Importing a module registers its exporter.
    from vrec.export import preview, xml_fcp7  # noqa: F401


def get_exporter(name: str) -> Exporter:
    _load_builtin()
    try:
        return _REGISTRY[name.strip().lower()]
    except KeyError:
        raise InputError(f"Unknown exporter {name!r}.",
                         hint=f"Choose from: {', '.join(sorted(_REGISTRY))}") from None


def all_exporters() -> list[Exporter]:
    _load_builtin()
    seen: dict[str, Exporter] = {}
    for exp in _REGISTRY.values():
        seen.setdefault(exp.name, exp)
    return list(seen.values())


def parse_targets(text: str) -> list[Exporter]:
    """'resolve,preview' -> exporters (deduplicated, order kept)."""
    out: list[Exporter] = []
    for part in text.split(","):
        if part.strip():
            exp = get_exporter(part)
            if exp not in out:
                out.append(exp)
    if not out:
        raise InputError("No exporters given.", hint="e.g. --to resolve,preview")
    return out
