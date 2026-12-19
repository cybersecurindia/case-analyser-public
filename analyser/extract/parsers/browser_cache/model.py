"""Model shared by the browser-cache readers: one ``CachedObject`` per cache entry, HTTP header parsing, body decoding
and media classification. Nothing here claims that a page was viewed: an object is only "present in the cache"."""
from __future__ import annotations

import datetime as _dt
import email.utils
import gzip
import re
import zlib
from dataclasses import dataclass, field
from typing import Optional

TS_MIN, TS_MAX = 315532800.0, 4102444800.0       # 1980 .. 2100
WEBKIT_EPOCH_US = 11644473600 * 1_000_000          # base::Time internal value: microseconds since 1601-01-01 UTC
MAX_DECODED = 256 * 1024 * 1024
PRESENT_NOTE = ("Object present in the browser cache. Presence in a cache does not by itself show that a person "
                "viewed the page or the object (browsers prefetch, preload and cache embedded resources).")

VIDEO_TYPES = ("video/", "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml")
SEGMENT_EXT = re.compile(r"\.(m4s|ts|m4v|mp4|webm|m4a|aac|cmfv|cmfa)(?:$|[?#])", re.I)
EXT_OF_TYPE = {
    "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp",
    "image/avif": "avif", "image/heic": "heic", "image/svg+xml": "svg", "image/x-icon": "ico",
    "image/vnd.microsoft.icon": "ico", "video/mp4": "mp4", "video/webm": "webm", "video/mp2t": "ts",
    "video/quicktime": "mov", "video/x-flv": "flv", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/webm": "weba",
    "audio/ogg": "ogg", "audio/aac": "aac", "text/html": "html", "application/pdf": "pdf",
    "application/json": "json", "text/plain": "txt", "application/xml": "xml", "text/xml": "xml",
    "application/vnd.apple.mpegurl": "m3u8", "application/x-mpegurl": "m3u8", "application/dash+xml": "mpd",
    "text/css": "css", "application/javascript": "js", "text/javascript": "js", "font/woff2": "woff2",
}


def webkit_time(v) -> Optional[float]:
    """Chromium base::Time internal value (microseconds since 1601) -> epoch seconds."""
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    t = (x - WEBKIT_EPOCH_US) / 1e6
    return t if TS_MIN <= t <= TS_MAX else None


def ok_ts(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if TS_MIN <= x <= TS_MAX else None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_date(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return ok_ts(d.timestamp())


def parse_header_block(raw: str) -> tuple[Optional[str], list[tuple[str, str]]]:
    """'HTTP/1.1 200 OK\\r\\nA: b\\r\\n' (or NUL separated) -> (status line, [(name, value)])."""
    lines = [x for x in re.split(r"\r?\n|\x00", raw or "") if x.strip()]
    status = None
    out = []
    for ln in lines:
        if status is None and re.match(r"^HTTP/\d", ln):
            status = ln.strip()
            continue
        if ":" in ln:
            k, v = ln.split(":", 1)
            k = k.strip()
            if k and len(k) < 100 and re.fullmatch(r"[!#-'*+.0-9A-Z^-z|~-]+", k):
                out.append((k, v.strip()))
    return status, out


@dataclass
class CachedObject:
    cache_format: str                          # chromium_simple | chromium_sparse | chromium_blockfile | firefox_cache2 | safari_cachedb
    key: str                                   # cache key as stored (may contain partition prefixes)
    url: Optional[str] = None
    status_line: Optional[str] = None
    headers: list = field(default_factory=list)   # [(name, value)] in stored order
    body: Optional[bytes] = None              # stored body bytes (as stored: possibly gzip / br encoded)
    body_size: Optional[int] = None           # stored body size
    body_ref: Optional[dict] = None           # body kept outside the entry: {'file': 'f_00000a'} / {'fs_cached_data': uuid}
    sparse: list = field(default_factory=list)   # chromium sparse ranges: [(offset, bytes)]
    times: dict = field(default_factory=dict)  # cache's own timestamps, epoch seconds: request_time, response_time, ...
    provenance: dict = field(default_factory=dict)   # {'file', 'offset', 'length', ...}
    notes: list = field(default_factory=list)
    body_decoded: bool = False                # True when the cache stores the body already decoded (CFNetwork)

    # ----------------------------------------------------------------------------------------- headers
    def header(self, name: str) -> Optional[str]:
        n = name.lower()
        for k, v in self.headers:
            if k.lower() == n:
                return v
        return None

    @property
    def status(self) -> Optional[int]:
        m = re.match(r"^HTTP/[\d.]+\s+(\d{3})", self.status_line or "")
        return int(m.group(1)) if m else None

    @property
    def content_type(self) -> Optional[str]:
        ct = self.header("content-type")
        return ct.split(";")[0].strip().lower() if ct else None

    @property
    def content_encoding(self) -> Optional[str]:
        ce = self.header("content-encoding")
        return ce.strip().lower() if ce else None

    def content_range(self) -> Optional[tuple[int, int, Optional[int]]]:
        m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", self.header("content-range") or "")
        if not m:
            return None
        return int(m.group(1)), int(m.group(2)), (int(m.group(3)) if m.group(3) != "*" else None)

    # ----------------------------------------------------------------------------------------- body
    def decoded_body(self) -> tuple[Optional[bytes], Optional[str]]:
        """(decoded body, note). The stored bytes are never changed; decoding is recorded in the note."""
        if self.body is None:
            return None, None
        if self.body_decoded:
            return self.body, None
        return decode_body(self.body, self.content_encoding)

    def media_kind(self) -> str:
        """picture | video | video_segment | audio | playlist | document | other (from Content-Type, then URL)."""
        ct = self.content_type or ""
        url = (self.url or "").lower()
        if self.cache_format == "chromium_sparse" and not ct:
            return "video_segment"   # range-request pieces (Chromium uses sparse entries for media)
        if ct in ("application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml") or \
                re.search(r"\.(m3u8|mpd)(?:$|[?#])", url):
            return "playlist"
        if ct.startswith("image/"):
            return "picture"
        if ct.startswith("video/") or (ct == "application/octet-stream" and SEGMENT_EXT.search(url)):
            segment = (self.content_range() is not None or self.cache_format == "chromium_sparse"
                       or re.search(r"\.(m4s|ts|cmfv)(?:$|[?#])", url) is not None
                       or re.search(r"[?&](range|bytes|sq)=", url) is not None)
            return "video_segment" if segment else "video"
        if ct.startswith("audio/"):
            return "audio"
        if ct in ("text/html", "application/pdf", "application/json", "text/plain", "application/xml", "text/xml"):
            return "document"
        if not ct and self.body:
            b = self.body[:16]
            if b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n" or b[:4] == b"GIF8" or \
                    (b[:4] == b"RIFF" and self.body[8:12] == b"WEBP"):
                return "picture"
            if b[4:8] in (b"ftyp", b"moof", b"styp") or b[:4] == b"\x1aE\xdf\xa3":
                return "video"
        return "other"

    def ext(self) -> str:
        ct = self.content_type or ""
        if ct in EXT_OF_TYPE:
            return EXT_OF_TYPE[ct]
        m = re.search(r"\.([A-Za-z0-9]{2,5})(?:$|[?#])", (self.url or "").split("?")[0])
        return m.group(1).lower() if m else "bin"

    def summary(self) -> dict:
        """JSON-able record (used as artifact data)."""
        cr = self.content_range()
        d = {
            "cache_format": self.cache_format, "url": self.url, "key": self.key if self.key != self.url else None,
            "http_status": self.status, "status_line": self.status_line, "content_type": self.content_type,
            "content_encoding": self.content_encoding, "content_length": _int(self.header("content-length")),
            "content_range": f"{cr[0]}-{cr[1]}/{cr[2] if cr[2] is not None else '*'}" if cr else None,
            "http_date": self.header("date"), "last_modified": self.header("last-modified"),
            "http_date_utc": iso(http_date(self.header("date"))),
            "last_modified_utc": iso(http_date(self.header("last-modified"))),
            "server": self.header("server"), "etag": self.header("etag"),
            "stored_body_size": self.body_size if self.body_size is not None else
            (len(self.body) if self.body is not None else None),
            "body_ref": self.body_ref, "sparse_ranges": [[o, len(b)] for o, b in self.sparse][:200] or None,
            "media_kind": self.media_kind(),
            "cache_times": {k: iso(v) for k, v in self.times.items() if v is not None} or None,
            "response_headers": [f"{k}: {v}" for k, v in self.headers][:80] or None,
            "provenance": self.provenance or None, "notes": self.notes or None, "presence": PRESENT_NOTE,
        }
        return {k: v for k, v in d.items() if v not in (None, "", [], {})}

    def best_time(self) -> tuple[Optional[float], Optional[str]]:
        for k in ("response_time", "last_fetched", "created", "request_time", "cached"):
            if self.times.get(k) is not None:
                return self.times[k], k
        return None, None


def _int(v) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def decode_body(body: bytes, encoding: Optional[str]) -> tuple[Optional[bytes], Optional[str]]:
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return body, None
    try:
        if enc in ("gzip", "x-gzip"):
            if body[:2] != b"\x1f\x8b":
                return body, "Content-Encoding gzip declared but the stored body is not gzip data (kept as stored)"
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = d.decompress(body, MAX_DECODED)
            return out, "gzip-decoded (Content-Encoding: gzip)" + ("" if d.eof else "; stream incomplete")
        if enc == "deflate":
            try:
                out = zlib.decompress(body)
            except zlib.error:
                out = zlib.decompress(body, -zlib.MAX_WBITS)
            return out[:MAX_DECODED], "deflate-decoded (Content-Encoding: deflate)"
        if enc == "br":
            try:
                import brotli   # Google brotli bindings, MIT (optional)
            except ImportError:
                return None, "Content-Encoding br: the optional 'brotli' module is not installed; body kept as stored"
            out = brotli.decompress(body)
            return out[:MAX_DECODED], "brotli-decoded (Content-Encoding: br)"
        if enc == "zstd":
            import zstandard
            out = zstandard.ZstdDecompressor().decompress(body, max_output_size=MAX_DECODED)
            return out, "zstd-decoded (Content-Encoding: zstd)"
    except Exception as e:  # noqa: BLE001 - truncated / damaged body: keep the stored bytes
        if enc in ("gzip", "x-gzip"):
            try:
                return gzip.decompress(body)[:MAX_DECODED], "gzip-decoded"
            except Exception:  # noqa: BLE001
                pass
        return None, f"Content-Encoding {enc}: could not decode ({type(e).__name__}); body kept as stored"
    return None, f"Content-Encoding {enc}: not supported; body kept as stored"


def url_from_key(key: str) -> Optional[str]:
    """Chromium keys: '1/0/_dk_https://a.com https://a.com https://cdn/x.jpg' -> last URL; Firefox keys:
    'a,~1577836800,:https://x/y' / 'O^partitionKey=...,:https://x' -> the URL after the first ':' that starts a URL."""
    if not key:
        return None
    k = key.strip("\x00 ")
    if k.startswith(("http://", "https://")) and " " not in k:
        return k
    toks = k.split(" ")
    for t in reversed(toks):
        m = re.search(r"(https?|blob|data|ftp|chrome-extension)://\S+|data:\S+", t)
        if m:
            return m.group(0)
    m = re.search(r"(?:^|,):((?:https?|ftp|moz-extension|resource|about|data):.*)$", k)
    if m:
        return m.group(1)
    m = re.search(r"https?://\S+", k)
    return m.group(0) if m else None
