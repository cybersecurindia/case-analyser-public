"""File signature analysis status (EnCase "Signature Analysis" / X-Ways "Type status" equivalent).

The content-based type of every item is identified at processing time by :mod:`analyser.extract.sniff` (magic bytes +
structure). This module compares that identification with the type the file NAME claims (its extension) and gives a
richer status than the binary ``items.ext_mismatch`` flag (which is kept unchanged for compatibility):

  match             the extension is the canonical extension of the identified type
  alias             the extension is a known alternative for the identified type or its format family
                    (.jpe / .jfif for JPEG, .docm / .dotx for an OOXML document, .xlsb in an OLE store, ...)
  mismatch          "bad signature": the content is a different type than the extension claims
  newly_identified  the file has no extension or an extension this tool does not know, and the content was
                    identified by its signature
  unknown_signature the extension claims a binary type, but no known signature was found in the content
  unknown           no known signature, and the extension does not claim a known binary type
  not_applicable    text formats (no signature), empty files and zero-filled content

Pure functions only (no database); analyser/features/recovery.py stores the result per item (table sig_analysis).
"""
from __future__ import annotations

from .sniff import EXT_KIND, OLE_FAMILY, TEXT_EXTS, TEXT_KINDS, TYPES, ZIP_FAMILY

STATUSES = ("match", "alias", "mismatch", "newly_identified", "unknown_signature", "unknown", "not_applicable")
LABELS = {
    "match": "Match",
    "alias": "Alias (known alternative extension)",
    "mismatch": "Mismatch (bad signature)",
    "newly_identified": "No / unknown extension - identified by signature",
    "unknown_signature": "Unknown signature (extension claims a binary type)",
    "unknown": "Unknown type",
    "not_applicable": "Not applicable (text / empty / zero-filled)",
}
SHORT = {"match": "Match", "alias": "Alias", "mismatch": "Mismatch", "newly_identified": "Newly identified",
         "unknown_signature": "Unknown signature", "unknown": "Unknown", "not_applicable": "N/A"}

# mime -> kinds (several kinds share a mime: the one the extension names is preferred)
_MIME_KINDS: dict[str, list[str]] = {}
for _k, (_m, _c, _ct, _al) in TYPES.items():
    _MIME_KINDS.setdefault(_m, []).append(_k)
_NON_SIG_MIMES = {"application/octet-stream", "application/x-empty", "", None}
_TEXTUAL_KINDS = set(TEXT_KINDS) | {"txt", "log", "csv", "json", "xml", "html", "md"}
# kinds that sniff can only recognise by extension (no magic): never a "signature" match
_EXT_ONLY_KINDS = {"mp3", "aac", "mpg", "ts"}


def true_kind(mime: str | None, name_ext: str) -> str | None:
    """Kind of the content as identified (from the stored mime), preferring the kind the extension names."""
    kinds = _MIME_KINDS.get(mime or "")
    if not kinds:
        return None
    ek = EXT_KIND.get(name_ext)
    if ek in kinds:
        return ek
    for k in kinds:
        if name_ext and (name_ext == k or name_ext in TYPES[k][3]):
            return k
    return kinds[0]


def _canonical_ext(kind: str) -> str:
    if kind == "ooxml-enc":
        return "docx"
    if kind in ("ole",):
        return "ole"
    return kind


def _same_family(kind: str, name_ext: str) -> bool:
    ek = EXT_KIND.get(name_ext)
    if ek is None:
        return False
    if kind in ZIP_FAMILY and ek in ZIP_FAMILY:
        return True
    return kind in OLE_FAMILY and ek in OLE_FAMILY


def signature_status(name_ext: str | None, mime: str | None, category: str | None, ext_mismatch,
                     size: int | None, status: str | None = None, zero_filled: bool | None = None) -> dict | None:
    """Status dict ``{status, true_ext, true_mime, true_category, detail}``; None when not determinable yet
    (item not processed / folder)."""
    ext = (name_ext or "").lower().lstrip(".")
    if category is None and mime is None:
        return None
    out = {"status": "unknown", "true_ext": None, "true_mime": mime, "true_category": category, "detail": ""}
    if size == 0 or mime == "application/x-empty":
        out.update(status="not_applicable", detail="empty file", true_category=None)
        return out
    if zero_filled:
        out.update(status="not_applicable", detail="content is zero-filled", true_mime=None, true_category=None)
        return out
    kind = true_kind(mime, ext)
    if kind is not None:
        out["true_ext"] = _canonical_ext(kind)
    if kind is not None and kind in _TEXTUAL_KINDS and kind not in ("rtf",):
        known = EXT_KIND.get(ext)
        if ext and known is not None and known not in _TEXTUAL_KINDS and ext not in TEXT_EXTS and \
                known not in ("txt", "log"):
            out.update(status="mismatch", detail=f"text content ({kind}) but the extension .{ext} claims "
                                                 f"{TYPES[known][1] if known in TYPES else known}")
            return out
        out.update(status="not_applicable", detail=f"text format ({kind}): identified by structure, no signature")
        return out
    if bool(ext_mismatch):
        claims = EXT_KIND.get(ext)
        if claims is None and kind is not None and ext not in TEXT_EXTS:
            out.update(status="newly_identified", detail=f"extension .{ext} is not known; identified as "
                                                         f".{out['true_ext']}")
            return out
        out.update(status="mismatch",
                   detail=f"content is {category or mime} (.{out['true_ext'] or '?'}) but the extension .{ext} "
                          f"claims {TYPES[claims][1] + ' (.' + claims + ')' if claims in TYPES else 'another type'}")
        return out
    if kind is not None and kind not in _EXT_ONLY_KINDS:
        if not ext:
            out.update(status="newly_identified", detail=f"no extension; identified as .{out['true_ext']}")
        elif ext == kind or ext == out["true_ext"]:
            out.update(status="match", detail="")
        elif ext in TYPES[kind][3] or EXT_KIND.get(ext) == kind:
            out.update(status="alias", detail=f".{ext} is an alternative extension of .{out['true_ext']}")
        elif EXT_KIND.get(ext) is None:
            out.update(status="newly_identified", detail=f"extension .{ext} is not known; identified as "
                                                         f".{out['true_ext']}")
        elif _same_family(kind, ext):
            out.update(status="alias", detail=f".{ext} belongs to the same format family as .{out['true_ext']}")
        else:
            out.update(status="mismatch", detail=f"content is .{out['true_ext']} but the extension is .{ext}")
        return out
    if kind in _EXT_ONLY_KINDS:
        out.update(status="match" if ext == kind or EXT_KIND.get(ext) == kind else "alias",
                   detail=f"{kind} has no reliable signature; identified by extension and frame structure")
        return out
    # no signature identified
    claims = EXT_KIND.get(ext)
    out["true_ext"] = None
    if ext and claims is not None and claims not in _TEXTUAL_KINDS and ext not in TEXT_EXTS:
        out.update(status="unknown_signature",
                   detail=f"the extension .{ext} claims {TYPES[claims][1] if claims in TYPES else claims}, but no "
                          f"known signature was found in the content")
    else:
        out.update(status="unknown", detail="no known signature" + (f"; extension .{ext} not known" if ext and
                                                                    claims is None else ""))
    return out
