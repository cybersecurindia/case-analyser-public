"""Plain text / code / log / JSON / XML / HTML-source rendering helpers."""
from __future__ import annotations

import json
import re
from xml.dom import minidom

from .sheet import decode_text

MAX_PRETTY = 8 * 1024 * 1024


def decode_html(data: bytes) -> str:
    m = re.search(rb'<meta[^>]+charset=["\']?\s*([A-Za-z0-9_\-]+)', data[:4096], re.I)
    if m:
        try:
            return data.decode(m.group(1).decode(), "replace")
        except LookupError:
            pass
    return decode_text(data)[0]


def lines_payload(text: str, encoding: str, offset: int, limit: int, syntax: str | None, pretty_ok: bool,
                  pretty: bool, pretty_error: str | None = None) -> dict:
    lines = text.splitlines()
    total = len(lines)
    page = lines[offset: offset + limit]
    longest = max((len(x) for x in page), default=0)
    return {"format": "text", "encoding": encoding, "syntax": syntax, "total_lines": total, "offset": offset,
            "limit": limit, "lines": [x[:20000] for x in page], "truncated_lines": longest > 20000,
            "pretty_available": pretty_ok, "pretty": pretty, "pretty_error": pretty_error, "chars": len(text)}


def render_text(data: bytes, ext: str, mime: str, offset: int, limit: int, pretty: bool) -> dict:
    text, enc = decode_text(data)
    syntax = None
    e = (ext or "").lower()
    if e in ("json", "geojson", "har", "ipynb") or mime == "application/json":
        syntax = "json"
    elif e in ("xml", "plist", "xsd", "xsl", "svg", "rss", "atom", "kml", "gpx") or "xml" in (mime or ""):
        syntax = "xml"
    elif e in ("log",):
        syntax = "log"
    elif e in ("py", "js", "ts", "c", "h", "cpp", "java", "cs", "go", "rs", "sh", "ps1", "bat", "sql", "php", "rb",
               "css", "html", "htm", "yaml", "yml", "ini", "cfg", "toml"):
        syntax = e
    pretty_ok = syntax in ("json", "xml") and len(data) <= MAX_PRETTY
    err = None
    if pretty and pretty_ok:
        try:
            if syntax == "json":
                text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            else:
                if re.search(r"<!ENTITY", text[:200000], re.I):
                    raise ValueError("document declares entities (not expanded for safety)")
                # minidom never resolves external entities or DTDs from the network (expat, no external fetch)
                text = minidom.parseString(text.encode("utf-8")).toprettyxml(indent="  ")
                text = "\n".join(x for x in text.splitlines() if x.strip())
        except Exception as ex:  # noqa: BLE001
            err = f"Could not pretty-print: {str(ex)[:200]}"
            pretty = False
    else:
        pretty = False
    return lines_payload(text, enc, offset, limit, syntax, pretty_ok, pretty, err)
