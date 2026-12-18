"""Mail-format identification, called first by sniff() (analyser/extract/sniff.py).

``sniff_mail(head, name, opener) -> TypeInfo | None`` claims only mail formats that need mail-specific
handling and returns None for everything else (the general sniffer then decides; it already knows
RFC 822 text, mbox, .emlx, .msg/.oft (OLE), PST/OST and OLM).

Container kinds introduced here (TypeInfo.container) and handled by analyser/ingest/containers.py:
  dbx (Outlook Express 5/6 store), oe4 (Outlook Express 4 .mbx/.idx), nsf (Lotus Notes), edb (Exchange /
  ESE database), groupwise (GroupWise store files) — mail stores; tnef (winmail.dat), p7m (CMS signed
  content) — document containers. Analysis kinds (TypeInfo.ext): tnef, p7m, pgp, toc (Eudora index).
"""
from __future__ import annotations

import os
import re
import struct
from typing import BinaryIO, Callable, Optional

from .model import TypeInfo

MAIL_STORE_KINDS = {"dbx", "oe4", "nsf", "edb", "groupwise", "foxmail"}
FOXMAIL_SEP = b"\x10\x10\x10\x10\x10\x10\x10\x11\x11\x11\x11\x11\x11"
MAIL_DOC_KINDS = {"tnef", "p7m"}

DBX_MSG = b"\xcf\xad\x12\xfe\xc5\xfd\x74\x6f"
DBX_FOLDERS = b"\xcf\xad\x12\xfe\xc6\xfd\x74\x6f"
DBX_ANY = (b"\xcf\xad\x12\xfe",)
TNEF_SIG = b"\x78\x9f\x3e\x22"
ESE_SIG = b"\xef\xcd\xab\x89"
_GW_NAMES = re.compile(r"^(ngwguard\.(db|dc|fbk|rfl)|wphost\.db|wpdomain\.db|gwcheck\.db|user[0-9a-z]{3}\.db|"
                       r"msg\d{1,3}\.db|ngwdfr\.db|wpcsout|archive\.db|ngwcheck\.db)$", re.I)
_NSF_EXT = {"nsf", "ntf", "ns2", "ns3", "ns4", "ns5", "ns6", "ns7", "ns8", "ns9", "box", "nsh"}


def _ext(name: str) -> str:
    b = os.path.basename((name or "").replace("\\", "/"))
    return b.rsplit(".", 1)[1].lower() if "." in b.strip(".") else ""


def _ti(mime: str, category: str, ext: str, container: Optional[str], real_ext: str, aliases=(),
        **kw) -> TypeInfo:
    ti = TypeInfo(mime=mime, category=category, ext=ext, container=container)
    ti.ext_mismatch = bool(real_ext) and real_ext != ext and real_ext not in aliases
    for k, v in kw.items():
        setattr(ti, k, v)
    return ti


def _cms_kind(head: bytes) -> Optional[str]:
    """'signed' | 'encrypted' | 'compressed' for a DER/BER CMS ContentInfo at the start of head."""
    if head[:1] != b"\x30":
        return None
    d = head[:40]
    if b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07\x02" in d:
        return "signed"
    if b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07\x03" in d:
        return "encrypted"
    if b"\x06\x0b\x2a\x86\x48\x86\xf7\x0d\x01\x09\x10\x01\x09" in d:
        return "compressed"
    return None


def _mime_inside(head: bytes) -> bool:
    low = head[:65536].lower()
    return b"content-type:" in low and (b"mime-version:" in low or b"content-transfer-encoding:" in low
                                        or b"multipart/" in low or b"text/plain" in low)


def sniff_mail(head: bytes, name: str, opener: Optional[Callable[[], BinaryIO]] = None) -> Optional[TypeInfo]:
    try:
        return _sniff_mail(head or b"", name or "", opener)
    except Exception:
        return None


def _sniff_mail(head: bytes, name: str, opener) -> Optional[TypeInfo]:
    ext = _ext(name)
    base = os.path.basename(name.replace("\\", "/"))
    if not head:
        return None
    if head.startswith(FOXMAIL_SEP):
        return _ti("application/x-foxmail-box", "Mail Store", "foxmail", "foxmail", ext, ("box",))
    if head[:4] == TNEF_SIG:
        return _ti("application/ms-tnef", "Email", "tnef", "tnef", ext, ("dat", "tnef"))
    if head[:8] in (DBX_MSG, DBX_FOLDERS) or (head[:4] == DBX_ANY[0] and ext in ("dbx", "nws")):
        return _ti("application/x-outlook-express-dbx", "Mail Store", "dbx", "dbx", ext, ("nws",))
    if head[:4] in (b"JMF6", b"JMF9") and ext in ("mbx", "idx", ""):
        return _ti("application/x-outlook-express-4", "Mail Store", "oe4", "oe4", ext, ("mbx", "idx"))
    if ext in _NSF_EXT and head[:2] == b"\x1a\x00":
        return _ti("application/vnd.lotus-notes", "Mail Store", "nsf", "nsf", ext, tuple(_NSF_EXT))
    if head[4:8] == ESE_SIG and ext in ("edb", "stm", ""):
        return _ti("application/x-ese-database", "Mail Store", "edb", "edb", ext, ("stm",))
    if _GW_NAMES.match(base) or (head[:4] == b"\xffWPC" and ext == "db"):
        return _ti("application/x-groupwise", "Mail Store", "groupwise", "groupwise", ext, ("db", "dc", "fbk",
                                                                                         "rfl", ""))
    if ext == "toc" and len(head) >= 104 and b"\x00" in head[:104]:
        return _ti("application/x-eudora-toc", "Data File", "toc", None, ext)
    ck = _cms_kind(head)
    if ck:
        if ck == "encrypted":
            return _ti("application/pkcs7-mime", "Encrypted", "p7m", None, ext, ("p7m", "p7c", "p7s"), encrypted=True)
        if _mime_inside(head):
            return _ti("message/rfc822", "Email", "eml", "eml", ext, ("p7m", "eml"))
        return _ti("application/pkcs7-mime", "Data File", "p7m", "p7m", ext, ("p7m", "p7s", "p7c", "p7b", "p7z",
                                                                               "sig", "pkcs7"))
    s = head[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if s.startswith(b"-----BEGIN PGP MESSAGE-----"):
        return _ti("application/pgp-encrypted", "Encrypted", "pgp", None, ext, ("asc", "pgp", "gpg", "txt"))
    if s.startswith(b"-----BEGIN PGP SIGNED MESSAGE-----"):
        return _ti("application/pgp-signature", "Text", "pgp", None, ext, ("asc", "pgp", "txt", "sig"))
    if ext in ("gpg", "pgp") and head[:1] and head[0] & 0x80 and _pgp_binary(head):
        return _ti("application/pgp-encrypted", "Encrypted", "pgp", None, ext, ("gpg", "pgp"))
    if ext in ("mht", "mhtml") and _saved_email(head):
        return _ti("message/rfc822", "Email", "eml", "eml", ext, ("mht", "mhtml"))
    if ext not in ("mht", "mhtml", "html", "htm") and _rfc822_head(head):
        return _ti("message/rfc822", "Email", "eml", "eml", ext, ("eml", "msg", "txt", "mail", "mai", "emlx", "nws",
                                                                    "out", "news", "art", ""))
    return None


_HDR_LINE = re.compile(rb"^[!-9;-~]{1,120}:")
_KNOWN = {b"from", b"to", b"cc", b"subject", b"date", b"message-id", b"received", b"return-path",
          b"mime-version", b"content-type", b"in-reply-to", b"references", b"x-mailer", b"delivered-to",
          b"thread-index", b"reply-to", b"sender", b"newsgroups", b"path"}


def _rfc822_head(head: bytes) -> bool:
    """Lenient RFC 822 check (long Exchange header names, empty values) for text that starts with headers."""
    if head[:5] == b"From " or b"\x00" in head[:4096]:
        return False
    blk = re.split(rb"\r?\n\r?\n", head[:262144], maxsplit=1)[0]
    lines = blk.split(b"\n")
    if len(lines) < 2 or len(blk) == len(head[:262144]) and len(head) >= 262144:
        return False
    known = set()
    for ln in lines:
        ln = ln.rstrip(b"\r")
        if ln[:1] in (b" ", b"\t"):
            continue
        if not _HDR_LINE.match(ln):
            return False
        known.add(ln.split(b":", 1)[0].strip().lower())
    k = known & _KNOWN
    return len(k) >= 3 and (b"from" in k or b"received" in k or b"message-id" in k)


def _pgp_binary(head: bytes) -> bool:
    h = head[0]
    tag = (h & 0x3F) if h & 0x40 else ((h >> 2) & 0x0F)
    return tag in (1, 3, 8, 18, 4, 2, 11)


def _saved_email(head: bytes) -> bool:
    txt = head[:16384].decode("latin-1", "replace")
    hdr = re.split(r"\r?\n\r?\n", txt, maxsplit=1)[0]
    lines = {ln.split(":", 1)[0].strip().lower(): ln for ln in hdr.splitlines() if ":" in ln}
    frm = lines.get("from", "")
    return "@" in frm and "saved by" not in frm.lower() and ("to" in lines or "date" in lines)


def tnef_or_none(data: bytes) -> bool:
    return len(data) > 6 and struct.unpack_from("<I", data)[0] == 0x223E9F78
