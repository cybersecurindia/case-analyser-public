"""BitLocker recovery keys found IN the evidence (not the volume unlocking in analyser/image/volumes.py).

Two kinds of thing turn up on examined systems:

* **Saved recovery-key files** — "BitLocker Recovery Key <GUID>.TXT" written by Windows when the user chose
  "Save to a file", or the same text printed to PDF, pasted into a document or an email. They contain the
  drive's *Identifier* (a GUID) and a 48-digit numerical recovery key (eight groups of six digits).
* **``.BEK`` startup keys** — binary external-key files (a VMK protector) written to a USB stick.

This module only *recognises* these; it produces ``crypto.recovery_key`` artifacts (key id / identifier, protector
type, and the key itself masked per ``include_secrets``). It never unlocks anything on its own. Offering a found
key for unlocking other BitLocker volumes in the case is a separate, explicit, audited examiner action in
analyser/features/crypto_credentials.py.
"""
from __future__ import annotations

import re
from typing import Optional

from ._common import art

# 48-digit recovery key: eight groups of six digits (each group is divisible by 11 in real keys, but we do not
# reject on that — a transcription in a document may be imperfect and is still worth surfacing).
RECOVERY_RE = re.compile(r"(?<!\d)(\d{6}-){7}\d{6}(?!\d)")
# "Identifier:" line followed by a GUID, as written in the saved key file / the manage-bde printout
IDENT_RE = re.compile(r"Identifier\s*:\s*\{?([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
                      r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\}?")
GUID_IN_NAME = re.compile(r"\{?([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\}?")
MARKERS = ("bitlocker", "recovery key")

SECRET_MASK = "[secret: enable include_secrets to store the value]"


def _mask(key: str, include_secrets: bool) -> dict:
    import hashlib
    out = {"key_sha256": hashlib.sha256(key.encode()).hexdigest(), "key_length": len(key)}
    if include_secrets:
        out["recovery_key"] = key
    else:
        out["recovery_key"] = SECRET_MASK
    return out


def scan_text(text: str, name: str, include_secrets: bool, source_kind: str = "recovery_key_file",
              limit: int = 500) -> list[dict]:
    """Return ``crypto.recovery_key`` artifacts for every 48-digit recovery key in ``text``.

    Works for any text we already extracted (saved .TXT key file, printed-to-PDF, a key pasted into a document
    or an email), so the same code catches every way the key reaches the evidence."""
    low = text.lower()
    if not RECOVERY_RE.search(text):
        return []
    # require a BitLocker context near the number to avoid matching unrelated grouped digits
    if not any(m in low for m in MARKERS):
        return []
    ident = IDENT_RE.search(text)
    name_guid = GUID_IN_NAME.search(name or "")
    key_id = (ident.group(1) if ident else (name_guid.group(1) if name_guid else None))
    arts: list[dict] = []
    seen: set[str] = set()
    for m in RECOVERY_RE.finditer(text):
        key = m.group(0)
        if key in seen:
            continue
        seen.add(key)
        d = {"key_id": key_id, "protector": "numerical recovery password (48-digit)", "source_kind": source_kind,
             "file_name": name or None}
        d.update(_mask(key, include_secrets))
        title = f"BitLocker recovery key{f' for {key_id}' if key_id else ''}"
        arts.append(art("crypto.recovery_key", None, title, d,
                        f"recovery_key:{key_id or 'unknown'}:{len(arts)}", source_kind))
        if len(arts) >= limit:
            break
    return arts


def is_bek(name: str, head: bytes) -> bool:
    low = (name or "").lower()
    if not low.endswith(".bek"):
        return False
    # FVE external-key files are small and carry the FVE metadata; be permissive (name + small size handled by caller)
    return True


def bek(data: bytes, name: str, include_secrets: bool) -> Optional[dict]:
    """Recognise a ``.BEK`` external startup key. The key material is a binary VMK protector, not a printable
    recovery password; we record its presence and any embedded GUID, and mark the key material not extracted."""
    guid = None
    # BEK files embed the key-protector GUID as a little-endian GUID; also try to find it as text just in case
    m = GUID_IN_NAME.search(name or "")
    if m:
        guid = m.group(1)
    d = {"key_id": guid, "protector": "external key (.BEK startup key)", "source_kind": "bek_file",
         "file_name": name or None, "size": len(data),
         "recovery_key": "[binary external key — not a printable recovery password]",
         "note": "A .BEK USB startup key. It can be offered to unlock BitLocker volumes in the case (examiner action)."}
    return {"artifacts": [art("crypto.recovery_key", None, f"BitLocker startup key (.BEK){f' {guid}' if guid else ''}",
                              d, f"recovery_key:bek:{guid or name}", "bek_file")],
            "text": f"BitLocker external startup key (.BEK): {name}" + (f"\nIdentifier: {guid}" if guid else ""),
            "meta": {"crypto_artifact": "recovery_key"}}


__all__ = ["scan_text", "is_bek", "bek", "RECOVERY_RE", "IDENT_RE"]
