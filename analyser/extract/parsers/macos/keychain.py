"""macOS keychain files (``login.keychain-db``, ``System.keychain``, legacy ``*.keychain``) — metadata parsing.

Apple's keychain database (CSSM "kych" format, unchanged by the ``-db`` rename in Sierra+). The record *attributes*
(service, account, label, creation / modification dates) are stored in the clear inside each record; only the
password *data* is encrypted under the keychain master key. This parser walks the documented
header -> schema -> tables -> records layout and extracts the cleartext attributes of each generic / internet
password record as ``crypto.credential`` artifacts.

Decryption of the password data needs the keychain master key, which is unwrapped from the user's login password
via the documented PBKDF2 + 3DES key-blob scheme. That is **not implemented here** — the value is reported as
"encrypted (not extracted)" honestly rather than guessed. Metadata is always available; it is often all an
examiner needs to establish which accounts and services existed.
"""
from __future__ import annotations

import re
import struct
from typing import Optional

from . import art

MAGIC = b"kych"
# CSSM record types (table ids)
GENERIC_PW = 0x80000000
INTERNET_PW = 0x80000001
APPLESHARE_PW = 0x80000002
CERT = 0x80001000
PUBLIC_KEY = 0x0000000F
PRIVATE_KEY = 0x00000010
SYMMETRIC_KEY = 0x00000011
TABLE_NAMES = {GENERIC_PW: "generic password", INTERNET_PW: "internet password",
               APPLESHARE_PW: "AppleShare password", CERT: "certificate", PUBLIC_KEY: "public key",
               PRIVATE_KEY: "private key", SYMMETRIC_KEY: "symmetric key"}
PW_TABLES = (GENERIC_PW, INTERNET_PW, APPLESHARE_PW)

_DATE_RE = re.compile(r"^\d{14}Z?$")           # CSSM date attribute, e.g. 20231115093000Z
_PRINTABLE = re.compile(rb"[\x20-\x7e]{3,}")


def is_keychain(head: bytes) -> bool:
    return head[:4] == MAGIC


def _u32(b, off):
    return struct.unpack_from(">I", b, off)[0]


def parse(data: bytes, name: str, limit: int = 20000) -> Optional[dict]:
    if not is_keychain(data):
        return None
    try:
        # FileHeader: magic(4) version(4) ... schemaOffset at 0x0C, authOffset at 0x10
        schema_off = _u32(data, 0x0C)
        table_count = _u32(data, schema_off + 4)
        table_offsets = [schema_off + _u32(data, schema_off + 8 + 4 * i) for i in range(min(table_count, 256))]
    except (struct.error, IndexError):
        return None
    counts: dict[str, int] = {}
    arts: list[dict] = []
    for toff in table_offsets:
        try:
            table_id = _u32(data, toff + 4)
            record_count = _u32(data, toff + 8)
        except struct.error:
            continue
        label = TABLE_NAMES.get(table_id, f"type 0x{table_id:08x}")
        counts[label] = counts.get(label, 0) + record_count
        if table_id not in PW_TABLES:
            continue
        # record offset array follows a fixed header (records start at toff+0x1C in the common layout)
        rec_ptr_base = toff + 0x1C
        for i in range(min(record_count, limit)):
            try:
                rec_off = toff + _u32(data, rec_ptr_base + 4 * i)
                rec_size = _u32(data, rec_off)
            except struct.error:
                break
            rec = data[rec_off:rec_off + min(rec_size, 1 << 20)]
            arts.append(_record_artifact(rec, label, name, len(arts)))
            if len(arts) >= limit:
                break
    if not arts and not counts:
        return None
    summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
    text = f"macOS keychain {name}\nRecords: {summary}"
    meta = {"crypto_artifact": "credential", "keychain": {"record_counts": counts, "file": name},
            "support_level": "partial",
            "support_note": "Keychain metadata (service / account / label / dates) extracted; password data is "
                            "encrypted and not decrypted (keychain master-key unwrap not implemented)."}
    return {"artifacts": arts, "text": text, "meta": meta}


def _record_artifact(rec: bytes, kind: str, name: str, idx: int) -> dict:
    """Extract the cleartext attribute strings of a password record. Field mapping is heuristic (strings are
    classified into dates vs. names) because the per-type attribute order is not resolved from the schema."""
    strings = [s.decode("ascii", "replace") for s in _PRINTABLE.findall(rec)]
    dates = sorted({s for s in strings if _DATE_RE.match(s)})
    names = [s for s in strings if not _DATE_RE.match(s) and not s.startswith("ssgp")]
    # the longest readable strings are usually service / account / label
    names_sorted = sorted(set(names), key=len, reverse=True)[:6]
    d = {"kind": "keychain_item", "record_type": kind, "file_name": name,
         "attributes": names_sorted, "dates": dates,
         "password": "[encrypted: keychain master-key unwrap not implemented]", "decrypted": False}
    if dates:
        d["created"] = _fmt_date(dates[0])
        if len(dates) > 1:
            d["modified"] = _fmt_date(dates[-1])
    label = names_sorted[0] if names_sorted else kind
    return art("crypto.credential", _epoch(dates[0]) if dates else None,
               f"Keychain {kind}: {label}", d, f"keychain:{name}:{idx}", "keychain")


def _fmt_date(s: str) -> str:
    s = s.rstrip("Z")
    if len(s) >= 14:
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}T{s[8:10]}:{s[10:12]}:{s[12:14]}Z"
    return s


def _epoch(s: str) -> Optional[float]:
    import datetime as _dt
    s = s.rstrip("Z")
    try:
        return _dt.datetime(int(s[0:4]), int(s[4:6]), int(s[6:8]), int(s[8:10]), int(s[10:12]),
                            int(s[12:14]), tzinfo=_dt.timezone.utc).timestamp()
    except (ValueError, IndexError):
        return None


__all__ = ["is_keychain", "parse"]
