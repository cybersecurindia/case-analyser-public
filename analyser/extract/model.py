"""Plain dataclasses exchanged between workers and the ingest parent (picklable)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TypeInfo:
    mime: str = "application/octet-stream"
    category: str = "Unknown"
    ext: str = ""                      # detected canonical extension ('' if unknown)
    container: Optional[str] = None    # zip|7z|rar|tar|gzip|bzip2|xz|mbox|pst|eml|msg|office|None
    ext_mismatch: bool = False
    encrypted: bool = False


@dataclass
class AnalyseOptions:
    max_text_chars: int = 5_000_000
    max_read_bytes: int = 256 * 1024 * 1024
    passwords: list = field(default_factory=list)
    extract_entities: bool = True
    thumbnails: bool = True
    max_entities: int = 500
    max_sheet_rows: int = 20_000
    max_db_rows: int = 200
    max_artifacts: int = 200_000
    # OCR (analyser/extract/ocr.py)
    ocr: bool = True                 # OCR scanned PDF pages and multipage/bilevel TIFF scans
    ocr_images: bool = False         # also OCR pictures that look like screenshots/scans
    ocr_max_pages: int = 200         # per document
    ocr_timeout: int = 60            # seconds per page
    ocr_langs: str = "eng+hin"       # Tesseract languages (filtered to installed packs)
    ocr_engine: str = "auto"         # auto | tesseract | rapidocr


@dataclass
class Analysis:
    text: str = ""
    meta: dict = field(default_factory=dict)
    doc_time: Optional[float] = None
    email: Optional[dict] = None
    artifacts: list = field(default_factory=list)
    comms: list = field(default_factory=list)
    entities: list = field(default_factory=list)
    thumb: Optional[bytes] = None
    simhash: Optional[str] = None
    lang: Optional[str] = None
    status: Optional[str] = None
    status_detail: Optional[str] = None
