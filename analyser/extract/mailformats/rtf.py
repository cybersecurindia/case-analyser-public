"""RTF bodies of Outlook items.

* ``deencapsulate(rtf)`` -> ('html'|'text'|None, str): MS-OXRTFEX de-encapsulation of HTML or plain text
  that Outlook wrapped in RTF (``\\fromhtml1`` / ``\\fromtext``).
* ``rtf_to_text(rtf)`` -> str: readable text of ordinary RTF (destinations such as font/colour tables,
  pictures, objects and ``\\*`` groups are skipped; ``\\'hh`` and ``\\uN`` are decoded).
"""
from __future__ import annotations

import codecs
import re

_TOKEN = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|(\r\n|\r|\n)|([^\\{}\r\n]+)",
                    re.S)
_SKIP_DEST = {b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"objdata", b"themedata",
              b"colorschememapping", b"datastore", b"latentstyles", b"listtable", b"listoverridetable",
              b"rsidtbl", b"generator", b"filetbl", b"revtbl", b"xmlnstbl", b"header", b"footer", b"headerl",
              b"headerr", b"footerl", b"footerr", b"fldinst", b"bkmkstart", b"bkmkend", b"pgdsctbl",
              b"mmathPr", b"wgrffmtfilter", b"listtext", b"pntext", b"pntxta", b"pntxtb", b"nonshppict",
              b"blipuid", b"shpinst"}


def _cp_codec(cp: int | None) -> str:
    if not cp:
        return "cp1252"
    if cp == 65001:
        return "utf-8"
    try:
        return codecs.lookup(f"cp{cp}").name
    except LookupError:
        return "cp1252"


class _Out:
    def __init__(self, codec: str):
        self.codec = codec
        self.parts: list[str] = []
        self.pending = bytearray()

    def byte(self, b: int):
        self.pending.append(b)

    def text(self, s: str):
        self.flush()
        self.parts.append(s)

    def raw(self, b: bytes):
        self.pending += b

    def flush(self):
        if self.pending:
            self.parts.append(bytes(self.pending).decode(self.codec, "replace"))
            self.pending = bytearray()

    def value(self) -> str:
        self.flush()
        return "".join(self.parts)


def _walk(rtf: bytes, mode: str) -> str:
    """mode: 'html' (\\fromhtml1), 'text' (\\fromtext) or 'plain' (ordinary RTF)."""
    m = re.search(rb"\\ansicpg(\d+)", rtf[:4096])
    out = _Out(_cp_codec(int(m.group(1)) if m else None))
    # group state: (skip, htmltag, uc)
    skip, htmltag, uc = False, False, 1
    stack: list[tuple] = []
    suppress = False          # \htmlrtf ... \htmlrtf0
    pending_skip = 0          # bytes to skip after \uN
    first_in_group = False
    star = False
    for tok in _TOKEN.finditer(rtf):
        word, arg, hexb, sym, brace, nl, text = tok.groups()
        if brace == b"{":
            stack.append((skip, htmltag, uc, suppress if mode == "plain" else None))
            first_in_group, star = True, False
            continue
        if brace == b"}":
            if stack:
                skip, htmltag, uc, _s = stack.pop()
            first_in_group, star = False, False
            continue
        if nl is not None:
            continue  # raw line breaks are not content in RTF
        if sym is not None:
            if sym == b"*":
                star = True
                continue
            first_in_group = False
            if skip:
                continue
            if mode == "html" and suppress and not htmltag:
                continue
            if sym in (b"\\", b"{", b"}"):
                out.raw(sym)
            elif sym == b"~":
                out.text("\u00a0")
            elif sym == b"-":
                pass
            elif sym == b"_":
                out.text("-")
            elif sym in (b"\r", b"\n"):
                out.text("\n")
            continue
        if word is not None:
            was_first, was_star = first_in_group, star
            first_in_group, star = False, False
            if word == b"htmlrtf":
                if mode == "html":
                    suppress = arg != b"0"
                continue
            if word == b"htmltag" or word == b"mhtmltag":
                if was_first or was_star:
                    if word == b"mhtmltag":
                        skip = True
                    elif mode == "html":
                        htmltag, skip = True, False
                    else:
                        skip = True
                continue
            if was_first and (was_star or word in _SKIP_DEST):
                if word not in (b"htmltag",):
                    skip = True
                continue
            if word == b"uc":
                uc = int(arg or b"1")
                continue
            if skip:
                continue
            if mode == "html" and suppress and not htmltag:
                continue
            if pending_skip:
                pending_skip = 0
            if word == b"u" and arg is not None:
                v = int(arg)
                if v < 0:
                    v += 65536
                out.text(chr(v))
                pending_skip = uc
                continue
            if word in (b"par", b"line", b"row", b"sect", b"page"):
                out.text("\r\n" if mode == "html" else "\n")
            elif word == b"tab" or word == b"cell":
                out.text("\t")
            elif word == b"lquote":
                out.text("\u2018")
            elif word == b"rquote":
                out.text("\u2019")
            elif word == b"ldblquote":
                out.text("\u201c")
            elif word == b"rdblquote":
                out.text("\u201d")
            elif word == b"bullet":
                out.text("\u2022")
            elif word == b"endash":
                out.text("\u2013")
            elif word == b"emdash":
                out.text("\u2014")
            continue
        if hexb is not None:
            first_in_group = False
            if pending_skip:
                pending_skip -= 1
                continue
            if skip or (mode == "html" and suppress and not htmltag):
                continue
            out.byte(int(hexb, 16))
            continue
        if text is not None:
            first_in_group = False
            if pending_skip:
                k = min(pending_skip, len(text))
                text = text[k:]
                pending_skip -= k
            if skip or not text:
                continue
            if mode == "html" and suppress and not htmltag:
                continue
            out.raw(text)
    return out.value()


def deencapsulate(rtf) -> tuple[str | None, str]:
    """Return ('html', html) / ('text', text) for encapsulated bodies, (None, plain) for ordinary RTF."""
    b = rtf.encode("latin-1", "replace") if isinstance(rtf, str) else bytes(rtf or b"")
    head = b[:2048]
    if b"\\fromhtml" in head:
        return "html", _walk(b, "html")
    if b"\\fromtext" in head:
        return "text", _walk(b, "text").replace("\r\n", "\n")
    return None, rtf_to_text(b)


def rtf_to_text(rtf) -> str:
    b = rtf.encode("latin-1", "replace") if isinstance(rtf, str) else bytes(rtf or b"")
    t = _walk(b, "plain")
    t = re.sub(r"[ \t]+\n", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()
