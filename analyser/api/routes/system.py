"""GET /api/system — optional-capability report (OCR engines/languages, archive support) for the UI."""
from __future__ import annotations

import importlib.util
import shutil
import threading
import time

from fastapi import APIRouter

router = APIRouter()
_CACHE: dict = {}
_LOCK = threading.Lock()
TTL = 60.0


def _archives() -> dict:
    """Best-effort archive/mail-store support probe (the containers module may refine this)."""
    def has(mod: str) -> bool:
        try:
            return importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            return False
    try:  # precise detection (Program Files, env overrides, RAR codec) from the ingest layer
        from analyser.ingest.archivetools import status
        st = status()
        z = st.get("7z")
        rar_ok = has("rarfile") and bool(st.get("unrar") or st.get("unar") or st.get("bsdtar") or (z and z.get("rar_codec")))
        return {"zip": True, "tar": True, "gzip": True, "bzip2": True, "xz": True, "7z": has("py7zr"),
                "rar": rar_ok, "pst": has("pypff") or bool(st.get("readpst")), "ost": has("pypff"),
                "mbox": True, "cab_iso_other": bool(z), "tools": st}
    except Exception:  # noqa: BLE001
        pass
    tools = {t: bool(shutil.which(t)) for t in ("unrar", "7z", "bsdtar")}
    return {"zip": True, "tar": True, "gzip": True, "bzip2": True, "xz": True,
            "7z": has("py7zr"), "rar": has("rarfile") and (tools["unrar"] or tools["7z"] or tools["bsdtar"]),
            "pst": has("pypff") or has("libratom"), "mbox": True, "tools": tools}


def system_report() -> dict:
    with _LOCK:
        if _CACHE.get("t", 0) + TTL > time.monotonic():
            return _CACHE["v"]
        try:
            from analyser.extract.ocr import capabilities
            ocr = capabilities()
        except Exception as e:  # noqa: BLE001
            ocr = {"available": False, "engines": [], "languages": [], "hint": f"OCR probe failed: {e}"}
        v = {"ocr": ocr, "archives": _archives()}
        _CACHE.update(t=time.monotonic(), v=v)
        return v


@router.get("/system")
def system():
    from analyser.edition import edition_info
    info = edition_info()
    return {**system_report(), "edition": info["edition"], "edition_info": info}
