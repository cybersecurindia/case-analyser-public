"""Feature modules (docs/FEATURES_B1.md). Any module here exposing `router` (FastAPI APIRouter)
is mounted under /api automatically by analyser.api.app. Modules may also expose
`on_ingest_finalise(case, actor)` hooks, called by the ingest pipeline after finalise."""
from __future__ import annotations

import importlib
import pkgutil

# Explicit list keeps PyInstaller/frozen builds deterministic; discovery adds anything new in source mode.
KNOWN = ["findings", "connections", "hashsets", "automation", "conversations", "str_report", "locations", "reports", "portable", "pictures", "pii", "review", "production", "viewer", "takeout", "exceptions", "prioritise", "fuzzy", "custom_artifacts", "images", "windows_artifacts", "court", "timezones", "carving", "phone", "basemap", "intel", "watchlists", "translations", "xlsx_export", "chronology", "dashboards", "pst_export", "wordstats", "transcripts", "socials", "devices", "signing", "signing_texts", "qa_review", "diary", "tar", "templates", "recovery", "persons", "persons_graph", "persons_profile", "colocation", "assistant", "faces", "speed", "hextemplates", "tag_stats", "artifact_tags", "bulk_tagging", "key_evidence", "app_finder", "data_export", "oxygen_images", "acquire", "threat", "plugins", "rawsearch", "volume_arrays", "os_artifacts", "exhibit", "doc_activity", "crypto_credentials", "media_artifacts", "remote_access", "targeted"]


def modules():
    names = list(KNOWN)
    try:
        for m in pkgutil.iter_modules(__path__):
            if not m.name.startswith("_") and m.name not in names:
                names.append(m.name)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for n in names:
        try:
            out.append(importlib.import_module(f"{__name__}.{n}"))
        except ModuleNotFoundError as e:
            if e.name != f"{__name__}.{n}":
                raise
    return out


def finalise_hooks():
    return [m.on_ingest_finalise for m in modules() if hasattr(m, "on_ingest_finalise")]
