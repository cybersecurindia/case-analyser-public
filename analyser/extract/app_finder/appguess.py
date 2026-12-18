"""Guess which app a database belongs to from its logical path (a REASON shown to the examiner, never a claim)."""
from __future__ import annotations

import re

_PATTERNS = [
    (re.compile(r"/data/(?:data|user(?:_de)?/\d+)/([A-Za-z][\w]*(?:\.[\w]+)+)/"), "Android app data folder /data/data/<package>/"),
    (re.compile(r"/Android/(?:data|media|obb)/([A-Za-z][\w]*(?:\.[\w]+)+)/"), "Android external storage folder Android/data/<package>/"),
    (re.compile(r"AppDomain(?:Group|Plugin)?-((?:group\.)?[A-Za-z][\w\-]*(?:\.[\w\-]+)+)"), "iOS backup domain AppDomain-<bundle id>"),
    (re.compile(r"/apps/([A-Za-z][\w]*(?:\.[\w]+)+)/"), "Android backup folder apps/<package>/"),
]


def guess_app(vpath: str | None) -> dict | None:
    """{"app": package / bundle id, "why": human-readable reason} or None."""
    if not vpath:
        return None
    p = vpath.replace("\\", "/")
    for rx, label in _PATTERNS:
        m = rx.search(p)
        if m:
            pkg = m.group(1)
            if pkg.startswith(("com.android.providers", "com.android.", "android")) and "/databases/" not in p:
                continue
            return {"app": pkg, "why": f"app guessed from the file path ({label}: {pkg}) - path-based, not verified"}
    return None
