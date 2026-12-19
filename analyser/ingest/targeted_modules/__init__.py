"""Targeted-processing modules (analyser/ingest/targeted.py; docs/validation/targeted-processing.md).

A module says which files of an evidence source are worth reading when the examiner only wants one question answered
("who connected to this computer remotely and which files moved?"). Every ``<id>.py`` in this package defines
``MODULE = TargetModule(...)``; the registry below discovers them (explicit KNOWN list first, for frozen builds).

Adding a module (e.g. ``usb_devices``, ``browser_history``, ``chats``) is three steps:
  1. create ``analyser/ingest/targeted_modules/<id>.py`` with ``MODULE = TargetModule(id=..., label=..., ...)``:
     ``path_patterns`` (platform-tagged, case-insensitive globs - see ``PathPattern``), ``features`` (names of the
     finalise hooks in analyser/features/ the module needs), ``artifact_types`` (what it produces, for the UI) and,
     if its parsers need them, ``needs`` (e.g. {"ocr"} / {"thumbnails"} / {"entities"});
  2. append the id to ``KNOWN`` below;
  3. add a case to tests/test_targeted_processing.py (a synthetic image with matching + noise files).
Nothing else changes: the wizard lists modules from GET /api/process/targeted-modules.
"""
from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field

PLATFORMS = ("windows", "macos", "linux", "android", "ios", "any")


@dataclass(frozen=True)
class PathPattern:
    """``glob`` is matched case-insensitively against '/'-separated paths at ANY path-segment boundary (so
    'ProgramData/AnyDesk/**' also matches inside a VSS volume, Windows.old or a UFDR member path). '**' = any number
    of segments, '*' = anything inside one segment, '?' = one character."""
    glob: str
    platform: str = "any"
    description: str = ""
    source: str = "module"          # where the pattern came from (module / parser module name)


@dataclass(frozen=True)
class TargetModule:
    id: str
    label: str
    description: str
    version: str
    path_patterns: tuple = ()               # tuple[PathPattern, ...]
    always_hives: bool = False              # registry hives always analysed (they are small and central)
    features: tuple = ()                    # finalise hooks (analyser/features/<name>.py) the module needs
    artifact_types: tuple = ()
    needs: frozenset = field(default_factory=frozenset)   # optional heavy steps: ocr / thumbnails / entities / carving
    examples: str = ""                      # short list for the UI ("AnyDesk, TeamViewer, ...")
    short: str = ""                         # short label ("Remote access")
    pattern_sources: tuple = ()             # parser modules whose PATH_PATTERNS were imported (audit)


KNOWN = ["remote_access"]


def _load(name: str):
    try:
        m = importlib.import_module(f"{__name__}.{name}")
    except ImportError:
        return None
    return getattr(m, "MODULE", None)


def all_modules() -> dict[str, TargetModule]:
    names = list(KNOWN)
    try:
        for m in pkgutil.iter_modules(__path__):
            if not m.name.startswith("_") and m.name not in names:
                names.append(m.name)
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, TargetModule] = {}
    for n in names:
        mod = _load(n)
        if isinstance(mod, TargetModule):
            out[mod.id] = mod
    return out


def get(mid: str) -> TargetModule | None:
    return all_modules().get(mid)
