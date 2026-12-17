"""Low-level file builders for the fictional demo dataset (generation only)."""
from __future__ import annotations

import io
import os
import random
import sqlite3
import zipfile
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid  # noqa: F401
import email.policy

from PIL import Image, ImageDraw, ImageFont

FIXED_ZIP_TIME = (2024, 1, 1, 0, 0, 0)


def write(path: str, data: bytes, when: datetime | None = None) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if when is not None:
        ts = when.timestamp()
        os.utime(path, (ts, ts))
    return path


def touch_time(path: str, when: datetime):
    ts = when.timestamp()
    os.utime(path, (ts, ts))


# ---------------------------------------------------------------- PDF

def _latin(s: str) -> str:
    rep = {"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
           "\u20ac": "EUR ", "\u2026": "...", "\u2192": "->"}
    for a, b in rep.items():
        s = s.replace(a, b)
    return s.encode("latin-1", "replace").decode("latin-1")


def pdf_document(title: str, author: str, created: datetime, blocks: list, subject: str = "",
                 creator: str = "Meridian ERP 4.2") -> bytes:
    """blocks: list of ('h', text) | ('p', text) | ('kv', [(k, v)]) | ('table', header, rows, widths)."""
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_title(_latin(title))
    pdf.set_author(_latin(author))
    pdf.set_creator(creator)
    pdf.set_subject(_latin(subject or title))
    pdf.set_creation_date(created)
    pdf.set_auto_page_break(True, 15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, _latin(title), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    for b in blocks:
        kind = b[0]
        if kind == "h":
            pdf.set_font("Helvetica", "B", 12)
            pdf.ln(3)
            pdf.cell(0, 7, _latin(b[1]), new_x="LMARGIN", new_y="NEXT")
        elif kind == "p":
            pdf.set_font("Helvetica", "", 10)
            pdf.multi_cell(0, 5, _latin(b[1]), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
        elif kind == "kv":
            pdf.set_font("Helvetica", "", 10)
            for k, v in b[1]:
                pdf.set_font("Helvetica", "B", 10)
                pdf.cell(55, 6, _latin(k))
                pdf.set_font("Helvetica", "", 10)
                pdf.multi_cell(0, 6, _latin(v), new_x="LMARGIN", new_y="NEXT")
        elif kind == "table":
            header, rows, widths = b[1], b[2], b[3]
            pdf.set_font("Helvetica", "B", 9)
            for h, w in zip(header, widths):
                pdf.cell(w, 7, _latin(h), border=1)
            pdf.ln()
            pdf.set_font("Helvetica", "", 9)
            for r in rows:
                for c, w in zip(r, widths):
                    pdf.cell(w, 6, _latin(str(c)), border=1)
                pdf.ln()
            pdf.ln(2)
    return bytes(pdf.output())


# ---------------------------------------------------------------- Office

def _normalize_zip(data: bytes, modified: datetime | None = None) -> bytes:
    """Re-write an OOXML package with fixed member timestamps -> byte-identical output across runs."""
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=(2024, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            raw = src.read(info.filename)
            if modified is not None and info.filename == "docProps/core.xml":
                import re as _re
                stamp = modified.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                raw = _re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              rb"\g<1>" + stamp.encode() + rb"\g<2>", raw)
            z.writestr(zi, raw)
    return buf.getvalue()


def docx_document(title: str, author: str, created: datetime, paragraphs: list[str],
                  last_modified_by: str | None = None, modified: datetime | None = None) -> bytes:
    import docx
    d = docx.Document()
    cp = d.core_properties
    cp.author = author
    cp.title = title
    cp.created = created.astimezone(timezone.utc).replace(tzinfo=None)
    cp.modified = (modified or created).astimezone(timezone.utc).replace(tzinfo=None)
    cp.last_modified_by = last_modified_by or author
    cp.comments = ""
    d.add_heading(title, 0)
    for p in paragraphs:
        if p.startswith("# "):
            d.add_heading(p[2:], 1)
        else:
            d.add_paragraph(p)
    buf = io.BytesIO()
    d.save(buf)
    return _normalize_zip(buf.getvalue())


def xlsx_document(author: str, created: datetime, sheets: list[tuple[str, list[str], list[list]]],
                  title: str = "") -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    wb.properties.creator = author
    wb.properties.lastModifiedBy = author
    wb.properties.title = title
    wb.properties.created = created.astimezone(timezone.utc).replace(tzinfo=None)
    wb.properties.modified = created.astimezone(timezone.utc).replace(tzinfo=None)
    for name, header, rows in sheets:
        ws = wb.create_sheet(name)
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)
        for i, h in enumerate(header):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = max(12, min(40, len(str(h)) + 6))
    buf = io.BytesIO()
    wb.save(buf)
    return _normalize_zip(buf.getvalue(), modified=created)


def pptx_document(author: str, created: datetime, title: str, slides: list[tuple[str, list[str], str]]) -> bytes:
    from pptx import Presentation
    prs = Presentation()
    cp = prs.core_properties
    cp.author = author
    cp.title = title
    cp.created = created.astimezone(timezone.utc).replace(tzinfo=None)
    cp.modified = created.astimezone(timezone.utc).replace(tzinfo=None)
    cp.last_modified_by = author
    first = prs.slides.add_slide(prs.slide_layouts[0])
    first.shapes.title.text = title
    first.placeholders[1].text = "Confidential - for invited investors only"
    for heading, bullets, notes in slides:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = heading
        tf = s.placeholders[1].text_frame
        tf.text = bullets[0]
        for b in bullets[1:]:
            tf.add_paragraph().text = b
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    buf = io.BytesIO()
    prs.save(buf)
    return _normalize_zip(buf.getvalue())


def rtf_document(title: str, author: str, created: datetime, paragraphs: list[str]) -> bytes:
    def esc(t: str) -> str:
        out = []
        for ch in t:
            if ch in "\\{}":
                out.append("\\" + ch)
            elif ord(ch) > 127:
                out.append("\\u%d?" % (ord(ch) if ord(ch) < 32768 else ord(ch) - 65536))
            else:
                out.append(ch)
        return "".join(out)
    c = created
    info = (r"{\info{\title %s}{\author %s}{\creatim\yr%d\mo%d\dy%d\hr%d\min%d}}" %
            (esc(title), esc(author), c.year, c.month, c.day, c.hour, c.minute))
    body = r"{\rtf1\ansi\deff0{\fonttbl{\f0 Calibri;}}" + info + "\n" + r"\f0\fs24 {\b " + esc(title) + r"}\par\par" + "\n"
    for p in paragraphs:
        body += esc(p) + r"\par" + "\n"
    body += "}"
    return body.encode("ascii")


# ---------------------------------------------------------------- images

def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # pragma: no cover
        return ImageFont.load_default()


def _to_rational(deg: float):
    d = abs(deg)
    dd = int(d)
    mm = int((d - dd) * 60)
    ss = round(((d - dd) * 60 - mm) * 60, 2)
    return (float(dd), float(mm), float(ss))


def scene_image(rng: random.Random, kind: str, w: int, h: int, label: str = "") -> Image.Image:
    """Draw a simple, plausible-looking photo scene (no real brands)."""
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    sky_top = (rng.randint(90, 140), rng.randint(140, 180), rng.randint(190, 235))
    for y in range(h):
        t = y / h
        if kind in ("warehouse", "boxes", "note"):
            c = (int(70 + 60 * t), int(65 + 55 * t), int(60 + 45 * t))
        else:
            c = (int(sky_top[0] + (200 - sky_top[0]) * t * 0.6), int(sky_top[1] + (210 - sky_top[1]) * t * 0.6),
                 int(sky_top[2] + (220 - sky_top[2]) * t * 0.5))
        d.line([(0, y), (w, y)], fill=c)
    ground = int(h * 0.62)
    if kind in ("port", "container"):
        d.rectangle([0, ground, w, h], fill=(95, 98, 102))
        colors = [(170, 40, 35), (30, 80, 150), (40, 120, 60), (200, 140, 30), (120, 120, 125), (150, 60, 120)]
        cw, ch = w // 9, h // 12
        for col in range(10):
            stack = rng.randint(2, 5)
            for k in range(stack):
                x0 = col * cw - rng.randint(0, 20)
                y0 = ground - (k + 1) * ch
                fill = rng.choice(colors)
                d.rectangle([x0, y0, x0 + cw - 4, y0 + ch - 3], fill=fill, outline=(30, 30, 30))
                for rib in range(x0 + 6, x0 + cw - 6, 9):
                    d.line([(rib, y0 + 3), (rib, y0 + ch - 6)], fill=tuple(max(0, v - 30) for v in fill))
        # crane
        cx = rng.randint(w // 2, w - w // 6)
        d.rectangle([cx, int(h * 0.12), cx + 18, ground], fill=(210, 180, 40))
        d.rectangle([cx - w // 5, int(h * 0.12), cx + w // 7, int(h * 0.12) + 16], fill=(210, 180, 40))
        if kind == "container":
            x0, y0 = w // 6, ground - int(h * 0.32)
            d.rectangle([x0, y0, x0 + int(w * 0.6), ground + 30], fill=(30, 85, 150), outline=(10, 10, 10), width=4)
            for rib in range(x0 + 10, x0 + int(w * 0.6) - 10, 16):
                d.line([(rib, y0 + 6), (rib, ground + 24)], fill=(20, 60, 110), width=3)
            d.rectangle([x0 + 40, y0 + 30, x0 + 40 + int(w * 0.28), y0 + 30 + h // 14], fill=(240, 240, 240))
            d.text((x0 + 50, y0 + 34), label, fill=(0, 0, 0), font=_font(max(18, h // 20)))
    elif kind == "warehouse":
        d.rectangle([0, ground, w, h], fill=(120, 115, 105))
        d.rectangle([w // 8, h // 5, w - w // 8, ground], fill=(150, 150, 155), outline=(60, 60, 60), width=5)
        d.rectangle([w // 3, int(h * 0.32), 2 * w // 3, ground], fill=(80, 80, 85))
        d.text((w // 3 + 20, int(h * 0.24)), label or "UNIT 7", fill=(20, 20, 20), font=_font(max(20, h // 14)))
    elif kind == "boxes":
        d.rectangle([0, ground, w, h], fill=(110, 100, 90))
        for i in range(14):
            x0 = rng.randint(0, w - w // 5)
            y0 = rng.randint(h // 4, ground)
            bw, bh = rng.randint(w // 8, w // 5), rng.randint(h // 9, h // 6)
            d.rectangle([x0, y0, x0 + bw, y0 + bh], fill=(186, 150, 100), outline=(90, 70, 40), width=3)
            d.text((x0 + 8, y0 + 8), label or "PUMP HOUSING", fill=(30, 20, 10), font=_font(max(14, h // 40)))
    elif kind == "airport":
        d.rectangle([0, ground, w, h], fill=(80, 82, 85))
        for i in range(0, w, w // 10):
            d.rectangle([i, ground + h // 6, i + w // 20, ground + h // 6 + 8], fill=(240, 240, 240))
        bx = rng.randint(w // 6, w // 2)
        d.ellipse([bx, ground - h // 6, bx + w // 2, ground - h // 12], fill=(235, 235, 240))
        d.polygon([(bx + w // 5, ground - h // 8), (bx + w // 3, ground - h // 3), (bx + w // 3 + 30, ground - h // 8)],
                  fill=(215, 215, 220))
    elif kind == "city":
        d.rectangle([0, ground, w, h], fill=(140, 130, 115))
        for i in range(12):
            x0 = rng.randint(0, w)
            bh = rng.randint(h // 6, h // 2)
            d.rectangle([x0, ground - bh, x0 + rng.randint(60, 180), ground],
                        fill=(rng.randint(150, 210), rng.randint(130, 190), rng.randint(100, 160)))
    elif kind == "note":
        d.rectangle([w // 6, h // 8, w - w // 6, h - h // 8], fill=(250, 248, 230))
        y = h // 8 + 30
        for line in label.split("\n"):
            d.text((w // 6 + 30, y), line, fill=(20, 30, 120), font=_font(max(20, h // 22)))
            y += max(28, h // 16)
    noise = Image.effect_noise((w, h), rng.randint(18, 30)).convert("RGB")
    img = Image.blend(img, noise, 0.16)
    return img


def jpeg_with_exif(img: Image.Image, when: datetime | None, make: str | None, model: str | None,
                   gps: tuple[float, float] | None, quality: int = 88, software: str | None = None,
                   artist: str | None = None) -> bytes:
    exif = Image.Exif()
    if make:
        exif[0x010F] = make
    if model:
        exif[0x0110] = model
    if software:
        exif[0x0131] = software
    if artist:
        exif[0x013B] = artist
    if when:
        s = when.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x0132] = s
        sub = exif.get_ifd(0x8769)
        sub[0x9003] = s  # DateTimeOriginal
        sub[0x9004] = s  # DateTimeDigitized
    if gps:
        lat, lon = gps
        g = exif.get_ifd(0x8825)
        g[0] = b"\x02\x02\x00\x00"
        g[1] = "N" if lat >= 0 else "S"
        g[2] = _to_rational(lat)
        g[3] = "E" if lon >= 0 else "W"
        g[4] = _to_rational(lon)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, exif=exif.tobytes() if len(exif) else b"")
    return buf.getvalue()


def png_screenshot(lines: list[str], w: int = 1080, h: int = 2160, dark: bool = False) -> bytes:
    bg = (18, 18, 20) if dark else (245, 246, 248)
    fg = (235, 235, 235) if dark else (25, 25, 30)
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 90], fill=(40, 40, 46) if dark else (225, 228, 235))
    d.text((40, 28), "09:41", fill=fg, font=_font(34))
    y = 160
    for ln in lines:
        if ln.startswith("##"):
            d.text((50, y), ln[2:].strip(), fill=fg, font=_font(56))
            y += 100
        else:
            d.text((50, y), ln, fill=fg, font=_font(38))
            y += 64
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------- e-mail

def build_email(*, msg_id: str, frm: str, to: list[str], cc: list[str], subject: str, body: str,
                when: datetime, in_reply_to: str | None = None, references: list[str] | None = None,
                attachments: list[tuple[str, bytes, str]] = (), mailer: str = "Microsoft Outlook 16.0",
                boundary_seed: str = "") -> bytes:
    m = EmailMessage(policy=email.policy.SMTP)
    m["From"] = frm
    m["To"] = ", ".join(to)
    if cc:
        m["Cc"] = ", ".join(cc)
    m["Subject"] = subject
    m["Date"] = format_datetime(when)
    m["Message-ID"] = msg_id
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    if references:
        m["References"] = " ".join(references)
    m["MIME-Version"] = "1.0"
    m["X-Mailer"] = mailer
    m.set_content(body, charset="utf-8")
    for fname, data, mime in attachments:
        maintype, subtype = mime.split("/", 1)
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=fname)
    if attachments:
        import hashlib
        m.set_boundary("----=_Part_" + hashlib.md5((msg_id + boundary_seed).encode()).hexdigest()[:24])
    return m.as_bytes(policy=email.policy.SMTP)


# ---------------------------------------------------------------- archives

def zip_bytes(members: list[tuple[str, bytes]], when=FIXED_ZIP_TIME) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members:
            zi = zipfile.ZipInfo(name, date_time=when)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    return buf.getvalue()


def sevenzip_bytes(members: list[tuple[str, bytes]], password: str | None = None,
                   header_encryption: bool = False) -> bytes:
    import py7zr
    buf = io.BytesIO()
    kw = {}
    if password:
        kw["password"] = password
        kw["header_encryption"] = header_encryption
    with py7zr.SevenZipFile(buf, "w", **kw) as z:
        for name, data in members:
            z.writestr(data, name)
    return buf.getvalue()


# ---------------------------------------------------------------- browsers

WEBKIT_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


def webkit_ts(dt: datetime) -> int:
    return int((dt - WEBKIT_EPOCH).total_seconds() * 1_000_000)


def prtime(dt: datetime) -> int:
    return int(dt.timestamp() * 1_000_000)


CHROME_SCHEMA = """
CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR);
CREATE TABLE urls(id INTEGER PRIMARY KEY AUTOINCREMENT,url LONGVARCHAR,title LONGVARCHAR,visit_count INTEGER DEFAULT 0 NOT NULL,typed_count INTEGER DEFAULT 0 NOT NULL,last_visit_time INTEGER NOT NULL,hidden INTEGER DEFAULT 0 NOT NULL);
CREATE TABLE visits(id INTEGER PRIMARY KEY AUTOINCREMENT,url INTEGER NOT NULL,visit_time INTEGER NOT NULL,from_visit INTEGER,transition INTEGER DEFAULT 0 NOT NULL,segment_id INTEGER,visit_duration INTEGER DEFAULT 0 NOT NULL,incremented_omnibox_typed_score BOOLEAN DEFAULT FALSE NOT NULL,opener_visit INTEGER,originator_cache_guid TEXT,originator_visit_id INTEGER,originator_from_visit INTEGER,originator_opener_visit INTEGER,is_known_to_sync BOOLEAN DEFAULT FALSE NOT NULL,consider_for_ntp_most_visited BOOLEAN DEFAULT FALSE NOT NULL,external_referrer_url TEXT,visited_link_id INTEGER);
CREATE TABLE keyword_search_terms (keyword_id INTEGER NOT NULL,url_id INTEGER NOT NULL,term LONGVARCHAR NOT NULL,normalized_term LONGVARCHAR NOT NULL);
CREATE TABLE downloads (id INTEGER PRIMARY KEY,guid VARCHAR NOT NULL,current_path LONGVARCHAR NOT NULL,target_path LONGVARCHAR NOT NULL,start_time INTEGER NOT NULL,received_bytes INTEGER NOT NULL,total_bytes INTEGER NOT NULL,state INTEGER NOT NULL,danger_type INTEGER NOT NULL,interrupt_reason INTEGER NOT NULL,hash BLOB NOT NULL,end_time INTEGER NOT NULL,opened INTEGER NOT NULL,last_access_time INTEGER NOT NULL,transient INTEGER NOT NULL,referrer VARCHAR NOT NULL,site_url VARCHAR NOT NULL,embedder_download_data VARCHAR NOT NULL,tab_url VARCHAR NOT NULL,tab_referrer_url VARCHAR NOT NULL,http_method VARCHAR NOT NULL,by_ext_id VARCHAR NOT NULL,by_ext_name VARCHAR NOT NULL,by_web_app_id VARCHAR NOT NULL,etag VARCHAR NOT NULL,last_modified VARCHAR NOT NULL,mime_type VARCHAR(255) NOT NULL,original_mime_type VARCHAR(255) NOT NULL);
CREATE TABLE downloads_url_chains (id INTEGER NOT NULL,chain_index INTEGER NOT NULL,url LONGVARCHAR NOT NULL, PRIMARY KEY (id, chain_index));
CREATE INDEX visits_url_index ON visits (url);
CREATE INDEX urls_url_index ON urls (url);
"""


def chrome_history(path: str, visits: list[tuple[datetime, str, str, int]], searches: list[tuple[datetime, str]],
                   downloads: list[tuple[datetime, str, str, int, str]]):
    """visits: (when, url, title, transition) ; searches: (when, term) ; downloads: (when, url, target_path, size, mime)"""
    if os.path.exists(path):
        os.remove(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(CHROME_SCHEMA)
    con.execute("INSERT INTO meta VALUES('version','67'),('last_compatible_version','16'),('mmap_status','-1')")
    url_ids: dict[str, int] = {}
    events = [(w, u, t, tr, None) for (w, u, t, tr) in visits]
    for w, term in searches:
        from urllib.parse import quote_plus
        u = "https://www.google.com/search?q=" + quote_plus(term)
        events.append((w, u, f"{term} - Google Search", 1, term))
    events.sort(key=lambda e: e[0])
    for w, u, t, tr, term in events:
        if u not in url_ids:
            cur = con.execute("INSERT INTO urls(url,title,visit_count,typed_count,last_visit_time,hidden) VALUES(?,?,0,0,?,0)",
                              (u, t, webkit_ts(w)))
            url_ids[u] = cur.lastrowid
        uid = url_ids[u]
        con.execute("UPDATE urls SET visit_count=visit_count+1,last_visit_time=?,typed_count=typed_count+? WHERE id=?",
                    (webkit_ts(w), 1 if tr == 1 else 0, uid))
        con.execute("INSERT INTO visits(url,visit_time,from_visit,transition,segment_id,visit_duration) VALUES(?,?,0,?,0,?)",
                    (uid, webkit_ts(w), 0x30000000 | tr, 45_000_000))
        if term:
            con.execute("INSERT INTO keyword_search_terms VALUES(2,?,?,?)", (uid, term, term.lower()))
    for i, (w, u, target, size, mime) in enumerate(downloads, 1):
        con.execute("INSERT INTO downloads VALUES(?,?,?,?,?,?,?,1,0,0,X'',?,1,?,0,?,?,'','','','GET','','','','','',?,?)",
                    (i, f"6f1c2a1e-0000-4000-8000-{i:012d}", target, target, webkit_ts(w), size, size,
                     webkit_ts(w) + 3_000_000, webkit_ts(w) + 60_000_000, u.rsplit("/", 1)[0] + "/", u.split("/")[2],
                     mime, mime))
        con.execute("INSERT INTO downloads_url_chains VALUES(?,0,?)", (i, u))
    con.commit()
    con.close()


FIREFOX_SCHEMA = """
CREATE TABLE moz_origins ( id INTEGER PRIMARY KEY, prefix TEXT NOT NULL, host TEXT NOT NULL, frecency INTEGER NOT NULL, UNIQUE (prefix, host) );
CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, rev_host LONGVARCHAR, visit_count INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0 NOT NULL, typed INTEGER DEFAULT 0 NOT NULL, frecency INTEGER DEFAULT -1 NOT NULL, last_visit_date INTEGER , guid TEXT, foreign_count INTEGER DEFAULT 0 NOT NULL, url_hash INTEGER DEFAULT 0 NOT NULL , description TEXT, preview_image_url TEXT, site_name TEXT, origin_id INTEGER REFERENCES moz_origins(id), recalc_frecency INTEGER NOT NULL DEFAULT 0, alt_frecency INTEGER, recalc_alt_frecency INTEGER NOT NULL DEFAULT 0);
CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, from_visit INTEGER, place_id INTEGER, visit_date INTEGER, visit_type INTEGER, session INTEGER, source INTEGER DEFAULT 0 NOT NULL, triggeringPlaceId INTEGER);
CREATE TABLE moz_bookmarks (id INTEGER PRIMARY KEY, type INTEGER, fk INTEGER DEFAULT NULL, parent INTEGER, position INTEGER, title LONGVARCHAR, keyword_id INTEGER, folder_type TEXT, dateAdded INTEGER, lastModified INTEGER, guid TEXT, syncStatus INTEGER NOT NULL DEFAULT 0, syncChangeCounter INTEGER NOT NULL DEFAULT 1);
CREATE TABLE moz_inputhistory (place_id INTEGER NOT NULL, input LONGVARCHAR NOT NULL, use_count INTEGER, PRIMARY KEY (place_id, input));
"""


def firefox_places(path: str, visits: list[tuple[datetime, str, str]], bookmarks: list[tuple[datetime, str, str]]):
    if os.path.exists(path):
        os.remove(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(FIREFOX_SCHEMA)
    pid: dict[str, int] = {}
    origins: dict[tuple, int] = {}

    def place(u, t, w):
        if u in pid:
            return pid[u]
        scheme, rest = u.split("://", 1)
        host = rest.split("/")[0]
        key = (scheme + "://", host)
        if key not in origins:
            origins[key] = con.execute("INSERT INTO moz_origins(prefix,host,frecency) VALUES(?,?,100)", key).lastrowid
        cur = con.execute("INSERT INTO moz_places(url,title,rev_host,visit_count,hidden,typed,frecency,last_visit_date,guid,origin_id) "
                          "VALUES(?,?,?,0,0,0,100,?,?,?)",
                          (u, t, host[::-1] + ".", prtime(w), f"demo{len(pid):08d}", origins[key]))
        pid[u] = cur.lastrowid
        return pid[u]

    for w, u, t in sorted(visits):
        p = place(u, t, w)
        con.execute("UPDATE moz_places SET visit_count=visit_count+1,last_visit_date=? WHERE id=?", (prtime(w), p))
        con.execute("INSERT INTO moz_historyvisits(from_visit,place_id,visit_date,visit_type,session) VALUES(0,?,?,1,0)",
                    (p, prtime(w)))
    t0 = prtime(datetime(2023, 9, 1, tzinfo=timezone.utc))
    con.executemany("INSERT INTO moz_bookmarks(id,type,fk,parent,position,title,dateAdded,lastModified,guid) VALUES(?,?,?,?,?,?,?,?,?)", [
        (1, 2, None, 0, 0, "", t0, t0, "root________"),
        (2, 2, None, 1, 0, "menu", t0, t0, "menu________"),
        (3, 2, None, 1, 1, "toolbar", t0, t0, "toolbar_____"),
    ])
    for i, (w, u, t) in enumerate(bookmarks):
        p = place(u, t, w)
        con.execute("INSERT INTO moz_bookmarks(type,fk,parent,position,title,dateAdded,lastModified,guid) VALUES(1,?,3,?,?,?,?,?)",
                    (p, i, t, prtime(w), prtime(w), f"bmk{i:09d}"))
    con.commit()
    con.close()


# ---------------------------------------------------------------- scanned documents (image-only)

DEVANAGARI_FONTS = [
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
    "/usr/share/fonts/truetype/fonts-deva-extra/kalimati.ttf",
    "/usr/share/fonts/noto/NotoSansDevanagari-Regular.ttf",
    "/Library/Fonts/Devanagari Sangam MN.ttc",
    "/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc",
    r"C:\Windows\Fonts\Nirmala.ttf", r"C:\Windows\Fonts\NirmalaUI.ttf", r"C:\Windows\Fonts\mangal.ttf",
]


def devanagari_font_path() -> str | None:
    """A TTF able to render Hindi; None if the machine has none (Hindi scan is then skipped)."""
    for pth in DEVANAGARI_FONTS:
        if os.path.exists(pth):
            return pth
    return None


def _scan_font(size: int, devanagari: bool = False):
    if devanagari:
        pth = devanagari_font_path()
        if pth:
            try:  # complex-script shaping (matras, conjuncts) needs libraqm
                from PIL import features
                layout = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
                return ImageFont.truetype(pth, size, layout_engine=layout)
            except Exception:  # pragma: no cover
                return ImageFont.truetype(pth, size)
    # Pillow's bundled scalable font -> identical rendering on every machine (determinism)
    return _font(size)


def scan_image(lines: list, seed: str, *, width: int = 1654, height: int = 2339, rotate: float = 0.6,
               paper: int = 238, noise: int = 14, devanagari: bool = False, ruled: bool = False,
               stamp: str | None = None) -> Image.Image:
    """Render text as a 'scanned' A4 page at 200 dpi: grey paper, speckle noise, slight skew, soft edges.

    lines: str | ('h', str) | ('big', str) | ('', '') blank.  Returns a greyscale PIL image.
    """
    from PIL import ImageFilter
    rng = random.Random("scan:" + seed)
    img = Image.new("L", (width, height), paper)
    d = ImageDraw.Draw(img)
    if ruled:
        for y in range(260, height - 150, 74):
            d.line([(120, y + 52), (width - 120, y + 52)], fill=paper - 45, width=2)
        d.line([(200, 120), (200, height - 120)], fill=paper - 60, width=2)
    body, head, big = _scan_font(36, devanagari), _scan_font(54, devanagari), _scan_font(46, devanagari)
    y = 200
    x0 = 230 if ruled else 160
    for ln in lines:
        kind, txt = (ln if isinstance(ln, tuple) else ("p", ln))
        if kind == "h":
            d.text((x0, y), txt, fill=20, font=head)
            y += 100
        elif kind == "big":
            d.text((x0 + rng.randint(-8, 8), y), txt, fill=35, font=big)
            y += 74
        elif not txt:
            y += 40
        else:
            d.text((x0, y), txt, fill=rng.randint(15, 40), font=body)
            y += 74 if ruled else 58
    if stamp:
        sw, sh = 520, 150
        st = Image.new("L", (sw, sh), 255)
        sd = ImageDraw.Draw(st)
        sd.rectangle([4, 4, sw - 5, sh - 5], outline=90, width=6)
        sd.text((30, 40), stamp, fill=90, font=_scan_font(54))
        st = st.rotate(-8, expand=True, fillcolor=255)
        img.paste(st, (width - st.width - 180, height - st.height - 300),
                  Image.eval(st, lambda v: 255 - v).point(lambda v: min(255, v * 2)))
    # speckle noise (deterministic)
    px = img.load()
    for _ in range(width * height // 400):
        xx, yy = rng.randrange(width), rng.randrange(height)
        px[xx, yy] = max(0, min(255, px[xx, yy] + rng.randint(-noise * 4, noise)))
    img = img.rotate(rotate, resample=Image.BICUBIC, expand=False, fillcolor=paper - 25)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    # darker scanner edge on the left
    d = ImageDraw.Draw(img)
    for i in range(18):
        d.line([(i, 0), (i, height)], fill=60 + i * 9)
    return img


def _jpeg(img: Image.Image, quality: int = 72) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def scanned_pdf(pages: list, title: str, created: datetime, creator: str = "DocuScan Pro 3.2 (fictional)",
                text_pages: dict | None = None) -> bytes:
    """Image-only PDF (one JPEG per page, no text layer) = what a scanner/copier produces.

    pages: list of PIL images.  text_pages: {index: blocks} inserts a born-digital text page
    (pdf_document-style blocks) at that position -> MIXED PDF (some pages need OCR, some don't).
    """
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_title(_latin(title))
    pdf.set_creator(creator)
    pdf.set_producer(creator)
    pdf.set_creation_date(created)
    pdf.set_auto_page_break(False)
    text_pages = text_pages or {}
    seq = []
    for i, im in enumerate(pages):
        if i in text_pages:
            seq.append(("t", text_pages[i]))
        seq.append(("i", im))
    for i in text_pages:
        if i >= len(pages):
            seq.append(("t", text_pages[i]))
    for kind, obj in seq:
        pdf.add_page()
        if kind == "i":
            pdf.image(io.BytesIO(_jpeg(obj)), x=0, y=0, w=210, h=297)
        else:
            pdf.set_auto_page_break(True, 15)
            pdf.set_font("Helvetica", "B", 15)
            for b in obj:
                if b[0] == "h":
                    pdf.set_font("Helvetica", "B", 15)
                    pdf.cell(0, 10, _latin(b[1]), new_x="LMARGIN", new_y="NEXT")
                elif b[0] == "kv":
                    for k, v in b[1]:
                        pdf.set_font("Helvetica", "B", 10)
                        pdf.cell(55, 6, _latin(k))
                        pdf.set_font("Helvetica", "", 10)
                        pdf.multi_cell(0, 6, _latin(v), new_x="LMARGIN", new_y="NEXT")
                else:
                    pdf.set_font("Helvetica", "", 10)
                    pdf.multi_cell(0, 5, _latin(b[1]), new_x="LMARGIN", new_y="NEXT")
                    pdf.ln(1)
            pdf.set_auto_page_break(False)
    return bytes(pdf.output())


def multipage_tiff(pages: list, dpi: int = 200) -> bytes:
    buf = io.BytesIO()
    first = pages[0].convert("L")
    first.save(buf, "TIFF", save_all=True, append_images=[p.convert("L") for p in pages[1:]],
               compression="tiff_deflate", dpi=(dpi, dpi))
    return buf.getvalue()


def chat_screenshot(title: str, bubbles: list[tuple[bool, str, str]], w: int = 1080, h: int = 2160) -> bytes:
    """Phone screenshot of a messenger chat. bubbles: (outgoing, text, time)."""
    img = Image.new("RGB", (w, h), (236, 229, 221))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 60], fill=(7, 94, 84))
    d.text((40, 12), "06:16", fill=(255, 255, 255), font=_font(32))
    d.rectangle([0, 60, w, 200], fill=(7, 94, 84))
    d.text((140, 100), title, fill=(255, 255, 255), font=_font(48))
    d.ellipse([40, 95, 110, 165], fill=(180, 190, 200))
    y = 260
    f, ft = _font(40), _font(28)
    for out, text, t in bubbles:
        lines = []
        for para in text.split("\n"):
            cur = ""
            for word in para.split():
                if len(cur) + len(word) > 30:
                    lines.append(cur)
                    cur = word
                else:
                    cur = (cur + " " + word).strip()
            lines.append(cur)
        bh = 40 + 54 * len(lines) + 30
        bw = 40 + max(26 * max(len(x) for x in lines), 160)
        x = w - bw - 40 if out else 40
        d.rounded_rectangle([x, y, x + bw, y + bh], 18, fill=(220, 248, 198) if out else (255, 255, 255))
        for i, ln in enumerate(lines):
            d.text((x + 22, y + 20 + 54 * i), ln, fill=(20, 20, 20), font=f)
        d.text((x + bw - 100, y + bh - 38), t, fill=(110, 110, 110), font=ft)
        y += bh + 30
    d.rectangle([0, h - 130, w, h], fill=(245, 245, 245))
    d.text((60, h - 90), "Type a message", fill=(150, 150, 150), font=_font(36))
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
