"""Acquisition log, in the spirit of FTK Imager's ``<image>.txt``: case information, source details, image
settings, segment list, acquisition and verification hashes, timings, read errors, tool / OS version.
The TXT is authoritative (UTF-8, CRLF); the PDF is a monospace rendering of the same text."""
from __future__ import annotations

import time


def _t(ts) -> str:
    if not ts:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(ts)) + \
        time.strftime("  (UTC %Y-%m-%d %H:%M:%S)", time.gmtime(ts))


def _size(n) -> str:
    if n is None:
        return "-"
    n = int(n)
    for unit, k in (("TiB", 1 << 40), ("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if n >= k:
            return f"{n:,} bytes ({n / k:.2f} {unit})"
    return f"{n:,} bytes"


def _dur(a, b) -> str:
    if not a or not b:
        return "-"
    s = int(round(b - a))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


FORMAT_NAMES = {"e01": "E01 (Expert Witness Compression Format v1, EnCase 6 layout)",
                "raw": "Raw (dd), split segments .001, .002 ...",
                "zip": "Logical image: ZIP (ZIP64) container with per-file hash manifest"}


def render_text(rec: dict) -> str:
    L: list[str] = []
    a = L.append
    a(f"Created by {rec.get('tool')} {rec.get('tool_version')} - imaging module {rec.get('module')}")
    a(f"Operating system: {rec.get('os')}")
    a("")
    a("Case Information:")
    m = rec.get("metadata") or {}
    a(f"Case Number:        {m.get('case_number') or ''}")
    a(f"Evidence Number:    {m.get('evidence_number') or ''}")
    a(f"Unique Description: {m.get('description') or ''}")
    a(f"Examiner:           {m.get('examiner') or ''}")
    a(f"Notes:              {m.get('notes') or ''}")
    a("-" * 78)
    s = rec.get("source") or {}
    a("")
    a(f"Information for {s.get('path')}:")
    a("")
    a("[Source]")
    a(f" Source type:        {s.get('source_type') or s.get('kind')}")
    a(f" Source path:        {s.get('path')}")
    if s.get("opened_as") and s.get("opened_as") != s.get("path"):
        a(f" Opened as:          {s.get('opened_as')}")
    a(" Access:             read-only (the source was never opened for writing)")
    for k, label in (("model", "Drive model"), ("serial", "Drive serial number"), ("bus", "Drive interface type"),
                     ("removable", "Removable drive"), ("image_format", "Source image format")):
        if s.get(k) not in (None, ""):
            a(f" {label + ':':<20}{s.get(k)}")
    if s.get("stored_hashes"):
        for k, v in s["stored_hashes"].items():
            a(f" Source image stored {k.upper()}: {v}")
    if rec.get("format") != "zip":
        a(f" Bytes per sector:   {rec.get('options', {}).get('sector_size')}")
        a(f" Source data size:   {_size(rec.get('source_size'))}")
        ss = rec.get("options", {}).get("sector_size") or 512
        a(f" Sector count:       {(rec.get('media_size') or 0) // ss:,}")
    if s.get("partitions"):
        a(" Partitions:")
        for p in s["partitions"]:
            a(f"   {p.get('path') or p.get('number')}: start sector {p.get('start_sector')}, {_size(p.get('size'))}")
    a("")
    a("[Image]")
    a(f" Image type:         {FORMAT_NAMES.get(rec.get('format'), rec.get('format'))}")
    o = rec.get("options") or {}
    if rec.get("format") == "e01":
        lvl = o.get("compression_level")
        a(f" Compression:        zlib level {lvl}" + (" (none)" if lvl == 0 else ""))
        a(f" Sectors per chunk:  {o.get('sectors_per_chunk')}")
    if rec.get("format") in ("e01", "raw"):
        a(f" Segment size:       {_size(o.get('segment_size')) if o.get('segment_size') else 'not split'}")
        a(f" Read retries:       {o.get('read_retries')} (failed sectors are zero-filled and listed below)")
    if rec.get("format") == "zip":
        a(f" Compression:        {o.get('compression')}")
    a(f" Destination:        {rec.get('dest_dir')}")
    a(" Image file(s):")
    for seg in rec.get("segments") or []:
        a(f"   {seg['path']}  ({_size(seg['size'])})")
    if rec.get("partial_files"):
        a(" Incomplete files left on disk:")
        for p in rec["partial_files"]:
            a(f"   {p}")
    a("")
    a("[Computed Hashes]" if rec.get("format") != "zip" else "[Computed Hashes of the logical image file]")
    h = rec.get("acquisition_hashes") or {}
    a(f" MD5 checksum:       {h.get('md5', '-')}")
    a(f" SHA1 checksum:      {h.get('sha1', '-')}")
    a(f" SHA256 checksum:    {h.get('sha256', '-')}")
    if rec.get("source_hashes"):
        sh = rec["source_hashes"]
        a(" Hashes of the source bytes without sector padding:")
        a(f"   MD5 {sh.get('md5')}  SHA1 {sh.get('sha1')}  SHA256 {sh.get('sha256')}")
    if rec.get("format") == "zip":
        z = rec.get("logical") or {}
        a("")
        a("[Logical contents]")
        a(f" Files:              {z.get('files', 0):,}  ({_size(z.get('bytes'))})")
        a(f" Folders:            {z.get('folders', 0):,}")
        a(f" Symbolic links:     {z.get('symlinks', 0):,} (recorded, not followed)")
        a(f" Unreadable files:   {z.get('unreadable', 0):,}")
        a(f" Manifest SHA256:    {z.get('manifest_sha256')}")
    a("")
    a("Image Information:")
    a(f" Acquisition started:  {_t(rec.get('started_at'))}")
    a(f" Acquisition finished: {_t(rec.get('finished_at'))}")
    a(f" Duration:             {_dur(rec.get('started_at'), rec.get('finished_at'))}")
    a(f" Result:               {rec.get('status')}")
    if rec.get("error"):
        a(f" Error:                {rec['error']}")
    a("")
    v = rec.get("verification")
    a("Image Verification Results:")
    if not v:
        a(" Not verified (verification was switched off or the acquisition did not complete).")
    else:
        a(f" Verification started:  {_t(v.get('started_at'))}")
        a(f" Verification finished: {_t(v.get('finished_at'))}")
        a(f" Read back with:        {v.get('reader')}")
        if v.get("error"):
            a(f" Error: {v['error']}")
        for k in ("md5", "sha1", "sha256"):
            c = (v.get("compare") or {}).get(k)
            if c:
                a(f" {k.upper():<7}{c['verified']} : {'verified' if c['match'] else 'MISMATCH'}")
        if v.get("stored_in_image"):
            a(" Hashes stored inside the image: "
              + ", ".join(f"{k.upper()} {val}" for k, val in v["stored_in_image"].items())
              + (" : match" if v.get("stored_match") else " : MISMATCH"))
        if "size_match" in v:
            a(f" Media size read back:  {_size(v.get('media_size'))}" + ("" if v["size_match"] else " : MISMATCH"))
        if v.get("files_checked") is not None:
            a(f" Files re-hashed from the container: {v.get('files_checked'):,}, mismatches: "
              f"{len(v.get('file_mismatches') or [])}")
        a(f" Verification result:   {str(v.get('result')).upper()}")
    a("")
    bad = rec.get("bad_sector_ranges") or []
    if rec.get("format") != "zip":
        a(f"Bad sectors (zero-filled in the image): {rec.get('bad_sector_count', 0)}")
        for b in bad[:1000]:
            a(f"   sectors {b['first_sector']} - {b['first_sector'] + b['count'] - 1} ({b['count']})")
        if len(bad) > 1000:
            a(f"   ... {len(bad) - 1000} more ranges in the JSON record")
        for e in (rec.get("read_errors") or [])[:50]:
            a(f"   {e}")
    else:
        for e in (rec.get("read_errors") or [])[:500]:
            a(f"   {e}")
    if rec.get("warnings"):
        a("")
        a("Warnings:")
        for w in rec["warnings"]:
            a(f" - {w}")
    a("")
    a("Hash definitions: the acquisition hashes are computed over the data as written to the image (zero-filled "
      "unreadable sectors included); the verification hashes are computed by re-reading the finished image. "
      "SHA-256 is not part of the E01 v1 format; it is recorded here and in the JSON record.")
    return "\n".join(L) + "\n"


def render_pdf(text: str, path: str, title: str = "Acquisition log") -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    from analyser.features.report_render.pdf_render import MONO, markup, register_fonts
    register_fonts()
    st = ParagraphStyle("log", fontName=MONO, fontSize=7.4, leading=9.4)
    story = []
    for line in text.splitlines():
        mk, _ = markup(line or " ", base=MONO)
        story.append(Paragraph(mk or "&nbsp;", st))
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=title, author="Case Analyser", invariant=1)
    doc.build(story)
