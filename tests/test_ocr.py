"""OCR: scanned PDFs, mixed PDFs, multipage TIFF scans, screenshots; end-to-end search via real ingest."""
from __future__ import annotations

import glob
import io
import os
import time

import pytest
from PIL import Image, ImageDraw, ImageFont

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract import ocr

pytest.importorskip("pypdfium2")
ENGINES = ocr.available_engines()
if not ENGINES:
    pytest.skip("no OCR engine installed (Tesseract or rapidocr)", allow_module_level=True)
HAVE_TESS = any(e["name"] == "tesseract" for e in ENGINES)
HAVE_HIN = HAVE_TESS and "hin" in (ocr.tesseract_info() or {}).get("languages", [])


def _font(size: int, devanagari: bool = False):
    pats = (["**/NotoSansDevanagari-Regular.ttf", "**/Lohit-Devanagari.ttf", "**/*Devanagari*.ttf"]
            if devanagari else ["**/DejaVuSans.ttf", "**/LiberationSans-Regular.ttf", "**/arial.ttf",
                                "**/NotoSans-Regular.ttf"])
    roots = ["/usr/share/fonts", os.path.expanduser("~/.fonts"), r"C:\Windows\Fonts"]
    for pat in pats:
        for r in roots:
            hits = glob.glob(os.path.join(r, pat), recursive=True)
            if hits:
                return ImageFont.truetype(hits[0], size)
    if devanagari:
        return None
    return ImageFont.load_default(size=size)


def _page(lines, hindi: str | None = None, size=(1700, 2200)) -> Image.Image:
    """A 'scanned' A4-ish page at ~200 DPI with large clear text."""
    im = Image.new("L", size, 255)
    d = ImageDraw.Draw(im)
    f = _font(56)
    y = 150
    for line in lines:
        d.text((120, y), line, font=f, fill=0)
        y += 110
    if hindi:
        fh = _font(64, devanagari=True)
        if fh is not None:
            d.text((120, y + 40), hindi, font=fh, fill=0)
    return im


def _scanned_pdf(pages) -> bytes:
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", resolution=200, save_all=True, append_images=pages[1:])
    return buf.getvalue()


def _mixed_pdf() -> bytes:
    fpdf = pytest.importorskip("fpdf")
    from pypdf import PdfReader, PdfWriter
    p = fpdf.FPDF()
    p.add_page()
    p.set_font("Helvetica", size=14)
    p.multi_cell(0, 8, "Typed page: the courier leaves Mumbai on Friday with the consignment. " * 3)
    w = PdfWriter()
    for src in (p.output(), _scanned_pdf([_page(["Scanned annex: ledger of kilimanjaro payments"])])):
        for pg in PdfReader(io.BytesIO(bytes(src))).pages:
            w.add_page(pg)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _tiff() -> bytes:
    pages = [_page(["Fax page one: quartermaster invoice"]).convert("1"),
             _page(["Fax page two: zeppelin warehouse keys"]).convert("1")]
    buf = io.BytesIO()
    pages[0].save(buf, format="TIFF", save_all=True, append_images=pages[1:], compression="group4")
    return buf.getvalue()


def _screenshot() -> bytes:
    im = Image.new("RGB", (1280, 720), (245, 245, 245))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, 1280, 60), fill=(40, 80, 160))
    f = _font(40)
    d.text((40, 120), "Transfer confirmed to account", font=f, fill=(20, 20, 20))
    d.text((40, 200), "Reference: pelican harbour drop", font=f, fill=(20, 20, 20))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _run(data: bytes, name: str, **kw):
    ti = sniff(data[:65536], name, lambda: io.BytesIO(data))
    return analyse(lambda: io.BytesIO(data), name, len(data), ti, AnalyseOptions(**kw))


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


# ------------------------------------------------------------------ unit

def test_capabilities_report():
    cap = ocr.capabilities()
    assert cap["available"] and cap["engines"]
    e = cap["engines"][0]
    assert e["name"] in ("tesseract", "rapidocr") and e["version"] and e["languages"]
    assert ocr.resolve_langs("en+hi+xx", ["eng", "hin"]) == "eng+hin"
    assert ocr.resolve_langs("xx", ["eng"]) == "eng"


def test_scanned_pdf_english_and_hindi():
    data = _scanned_pdf([_page(["CONFIDENTIAL shipment invoice 4471", "Payment to Rajesh Kumar"],
                               hindi="नकद भुगतान रिपोर्ट" if HAVE_HIN else None)])
    a = _run(data, "scan.pdf")
    assert a.status is None, a.status_detail
    t = _norm(a.text)
    assert "shipment" in t and "rajesh" in t, a.text
    m = a.meta["ocr"]
    assert m["pages_ocr"] == 1 and m["engine"] == ENGINES[0]["name"]
    assert "no_text_layer" not in a.meta
    if HAVE_HIN:
        assert "भुगतान" in a.text, a.text


@pytest.mark.skipif(not HAVE_HIN, reason="Tesseract Hindi pack not installed")
def test_hindi_scan_language_detected():
    pg = Image.new("L", (1700, 1200), 255)
    d = ImageDraw.Draw(pg)
    fh = _font(64, devanagari=True)
    if fh is None:
        pytest.skip("no Devanagari font")
    for i, line in enumerate(["यह एक गोपनीय रिपोर्ट है", "नकद भुगतान मुंबई में किया गया", "पुलिस जांच जारी है"]):
        d.text((100, 150 + i * 140), line, font=fh, fill=0)
    a = _run(_scanned_pdf([pg]), "hindi.pdf")
    assert "भुगतान" in a.text, a.text
    assert a.lang == "hi"


def test_mixed_pdf_only_textless_pages_ocrd():
    a = _run(_mixed_pdf(), "mixed.pdf")
    assert a.meta["pages"] == 2 and a.meta["ocr"]["pages_ocr"] == 1 and a.meta["scanned_pages"] == 1
    t = a.text
    assert "courier leaves Mumbai" in t
    assert "kilimanjaro" in t.lower()
    assert t.index("Page 1") < t.index("Mumbai") < t.index("Page 2 (OCR)") < t.lower().index("kilimanjaro")


def test_ocr_disabled_and_unavailable(monkeypatch):
    data = _scanned_pdf([_page(["nothing to see here"])])
    a = _run(data, "scan.pdf", ocr=False)
    assert a.meta.get("no_text_layer") and a.meta.get("ocr_skipped") and "ocr" not in a.meta
    monkeypatch.setattr(ocr, "get_engine", lambda *a, **k: None)
    a = _run(data, "scan.pdf")
    assert a.status is None
    assert a.meta.get("no_text_layer") and a.meta.get("ocr_unavailable")


def test_multipage_tiff_scan():
    a = _run(_tiff(), "fax.tif")
    t = a.text.lower()
    assert "quartermaster" in t and "zeppelin" in t, a.text
    assert a.meta["ocr"]["pages_ocr"] == 2 and a.meta["ocr"]["source"] == "scan"


def test_screenshot_only_with_ocr_images():
    data = _screenshot()
    a = _run(data, "shot.png")
    assert "ocr" not in a.meta and "pelican" not in a.text.lower()
    a = _run(data, "shot.png", ocr_images=True)
    assert "pelican" in a.text.lower(), a.text
    assert a.meta["ocr"]["source"] == "picture"
    # tiny images and flat photos are skipped cheaply
    tiny = io.BytesIO()
    Image.new("RGB", (120, 80), (255, 255, 255)).save(tiny, format="PNG")
    a = _run(tiny.getvalue(), "tiny.png", ocr_images=True)
    assert "ocr" not in a.meta


# ------------------------------------------------------------------ end-to-end (real ingest + search API)

def test_ingest_and_search_ocr_text(tmp_path):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    src = tmp_path / "evidence"
    (src / "scans").mkdir(parents=True)
    (src / "scans" / "letter.pdf").write_bytes(_scanned_pdf([_page(["Meet at the albatross jetty at midnight"])]))
    (src / "scans" / "mixed.pdf").write_bytes(_mixed_pdf())
    (src / "fax.tiff").write_bytes(_tiff())
    (src / "screen.png").write_bytes(_screenshot())
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as client:
        sysrep = client.get("/api/system").json()
        assert sysrep["ocr"]["available"] and sysrep["ocr"]["engines"]
        c = client.post("/api/cases", json={"name": "OCR", "examiner": "t"}).json()["id"]
        r = client.post(f"/api/cases/{c}/evidence", json={"path": str(src), "label": "Scans",
                                                          "options": {"ocr_images": True, "workers": 2}})
        assert r.status_code == 200, r.text
        job = r.json()["job_id"]
        end, j = time.time() + 240, None
        while time.time() < end:
            j = client.get(f"/api/cases/{c}/jobs/{job}").json()
            if j["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.25)
        assert j and j["status"] == "done", j

        def names(q):
            res = client.post(f"/api/cases/{c}/search", json={"q": q})
            assert res.status_code == 200, res.text
            return {i["name"] for i in res.json()["items"]}
        assert "letter.pdf" in names("albatross jetty")
        assert "mixed.pdf" in names("kilimanjaro")
        assert "fax.tiff" in names("zeppelin")
        assert "screen.png" in names("pelican")
        assert {"letter.pdf", "mixed.pdf", "fax.tiff", "screen.png"} <= names("has:ocr")
        ov = client.get(f"/api/cases/{c}/overview").json()
        assert any("OCR" in i["title"] for i in ov["insights"]), ov["insights"]
