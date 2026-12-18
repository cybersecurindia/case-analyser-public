"""WhatsApp encrypted local backups: msgstore.db.crypt12 / .crypt14 / .crypt15 (also msgstore-YYYY-MM-DD.N.db.cryptNN).

File decoder (registered with ``file_decoder``; the analyse file hook dispatches it). Format (public knowledge,
community-documented; no WhatsApp source):
  crypt14 / crypt15  byte 0 = length N of a protobuf "backup prefix"; optional byte 0x01 (feature-table flag); then
                     N bytes of protobuf: field 1 key type, field 2 = crypt14 cipher info (field 6 = 16-byte IV),
                     field 3 = crypt15 IV (field 1 = 16-byte IV). Then AES-256-GCM ciphertext of a zlib-compressed
                     SQLite database, then the 16-byte GCM tag and, in most files, a 16-byte MD5 of everything
                     before it.
  crypt12            67-byte header (IV at 51..67), ciphertext, 16-byte tag, 4 bytes.
Keys come from the case password list (``ctx.passwords``), each entry tried in turn:
  * the 158-byte ``key`` file of the device (/data/data/com.whatsapp/files/key) as hex or base64 -> its last 32 bytes
    are the AES key (crypt12 / crypt14);
  * 64 hex digits (32 bytes): for crypt15 the end-to-end backup root key shown to the user (the 64-digit key) or
    the content of ``encrypted_backup.key`` - the AES key is HKDF-SHA256(salt = 32 zero bytes, info = "backup
    encryption", 32 bytes); the raw 32 bytes are also tried (crypt12/14 key given directly, or an already
    derived key);
  * a Java-serialised key file (starts AC ED 00 05) as hex or base64 -> its last 32 bytes.
A key is accepted only when the first decrypted block inflates to a SQLite header; the GCM tag (and the MD5 when
present) is then verified over the whole file and reported in the item's meta (``integrity``). A file that cannot
be decrypted is reported with a status note, never silently skipped. The decrypted database is decoded by the
msgstore decoder (whatsapp.py) in a temporary file that is deleted afterwards; its SHA-256 is recorded.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import sqlite3
import tempfile
import zlib
from typing import Optional

from .. import file_decoder
from ...socials import protobuf as pb
from . import whatsapp
from ._common import PLATFORM

CHUNK = 1 << 20
_HEXRE = re.compile(r"^[0-9a-fA-F]+$")
_NAME = re.compile(r"\.crypt(1[2-5])$", re.I)


def _version_hint(ctx) -> Optional[int]:
    for v in (getattr(ctx, "name", "") or "", getattr(ctx, "path", "") or ""):
        m = _NAME.search(v.strip())
        if m:
            return int(m.group(1))
    return None


def parse_prefix(head: bytes) -> Optional[dict]:
    """crypt14/15 header -> {version, iv, start, key_type, c14:{...}} or None."""
    if len(head) < 20:
        return None
    n = head[0]
    for off in (2, 1) if head[1] == 1 else (1,):
        blob = head[off:off + n]
        if len(blob) != n:
            continue
        try:
            d = pb.as_dict(blob)
        except pb.ProtoError:
            continue
        if 2 in d and isinstance(d[2][0], bytes):
            try:
                c = pb.as_dict(d[2][0])
            except pb.ProtoError:
                continue
            iv = c.get(6, [None])[0]
            if isinstance(iv, bytes) and len(iv) == 16:
                return {"version": 14, "iv": iv, "start": off + n, "key_type": d.get(1, [None])[0],
                        "server_salt": c.get(3, [b""])[0], "google_id_salt": c.get(4, [b""])[0],
                        "key_version": c.get(2, [b""])[0]}
        if 3 in d and isinstance(d[3][0], bytes):
            try:
                c = pb.as_dict(d[3][0])
            except pb.ProtoError:
                continue
            iv = c.get(1, [None])[0]
            if isinstance(iv, bytes) and len(iv) == 16:
                return {"version": 15, "iv": iv, "start": off + n, "key_type": d.get(1, [None])[0]}
    return None


def _match(head: bytes, ctx) -> bool:
    if parse_prefix(head):
        return True
    return _version_hint(ctx) == 12 and len(head) >= 67 and head[:2] == b"\x00\x01"


def hkdf_backup_key(root: bytes) -> bytes:
    prk = hmac.new(b"\x00" * 32, root, hashlib.sha256).digest()
    return hmac.new(prk, b"backup encryption" + b"\x01", hashlib.sha256).digest()


def _decode_secret(p: str) -> Optional[bytes]:
    s = re.sub(r"[\s:\-]", "", str(p or ""))
    if not s:
        return None
    if _HEXRE.match(s) and len(s) % 2 == 0:
        try:
            return bytes.fromhex(s)
        except ValueError:
            return None
    try:
        b = base64.b64decode(s + "=" * (-len(s) % 4), validate=True)
        return b if len(b) >= 32 else None
    except (ValueError, TypeError):
        return None


def candidate_keys(passwords, version: int) -> list[tuple[bytes, str]]:
    """(AES key, how it was obtained) for every password-list entry that can be a WhatsApp backup key."""
    out = []
    for i, p in enumerate(passwords or []):
        b = _decode_secret(p)
        if not b:
            continue
        label = f"password list entry {i + 1}"
        if b[:4] == b"\xac\xed\x00\x05" or len(b) in (131, 158):
            k = b[-32:]
            if version == 15:
                out += [(hkdf_backup_key(k), f"{label}: key file, HKDF-derived"), (k, f"{label}: key file")]
            else:
                out.append((k, f"{label}: key file (last 32 bytes)"))
        elif len(b) == 32:
            if version == 15:
                out += [(hkdf_backup_key(b), f"{label}: 64-digit root key, HKDF-derived"), (b, f"{label}: raw key")]
            else:
                out += [(b, f"{label}: raw key"), (hkdf_backup_key(b), f"{label}: HKDF-derived")]
    seen, uniq = set(), []
    for k, how in out:
        if k not in seen:
            seen.add(k)
            uniq.append((k, how))
    return uniq


def _gcm(key: bytes, iv: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.GCM(iv)).decryptor()


def _probe(key: bytes, iv: bytes, first: bytes) -> bool:
    """True when the first ciphertext block decrypts to a zlib stream that inflates to a SQLite header."""
    try:
        pt = _gcm(key, iv).update(first)
        out = zlib.decompressobj().decompress(pt, 64)
    except Exception:  # noqa: BLE001 - wrong key -> garbage
        return False
    return out.startswith(b"SQLite format 3\x00")


def _read_at(opener, off: int, n: int) -> bytes:
    with opener() as f:
        f.seek(off)
        return f.read(n)


@file_decoder("whatsapp_backup", PLATFORM, _match)
def parse_backup(opener, size, limit, ctx):
    head = _read_at(opener, 0, 512)
    pre = parse_prefix(head)
    if pre:
        version, iv, start = pre["version"], pre["iv"], pre["start"]
    else:
        version, iv, start = 12, head[51:67], 67
    hint = _version_hint(ctx)
    meta = {"encrypted": True, "backup_format": f"crypt{version}", "file_name_suffix": f"crypt{hint}" if hint else None,
            "cipher": "AES-256-GCM", "iv_hex": iv.hex(), "file_size": size}
    if pre and pre.get("key_type") is not None:
        meta["key_type_raw"] = pre["key_type"]
    passwords = list(getattr(ctx, "passwords", None) or [])
    if not passwords:
        return [], [], {**meta, "status_note": "encrypted WhatsApp backup: no key in the case password list (add the "
                                               "device 'key' file as hex, or the 64-digit backup key)"}
    first = _read_at(opener, start, 4096)
    key = how = None
    for k, h in candidate_keys(passwords, version):
        if _probe(k, iv, first):
            key, how = k, h
            break
    if key is None:
        return [], [], {**meta, "status_note": "encrypted WhatsApp backup: none of the supplied keys decrypts it"}
    meta["key_source"] = how
    tmp = None
    try:
        tmp, integrity, sha = _decrypt_to_file(opener, size, start, version, key, iv)
        meta.update(integrity=integrity, decrypted_sha256=sha)
        conn = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            if not whatsapp._match(tables, conn, ctx):
                return [], [], {**meta, "status_note": "decrypted, but the database is not a WhatsApp msgstore"}
            r = whatsapp.parse_msgstore(conn, tables, limit, ctx)
        finally:
            conn.close()
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
    if not r:
        return [], [], {**meta, "status_note": "decrypted msgstore holds no records"}
    arts, comms, m = r
    for a in arts:
        a["data"]["source_container"] = f"{meta['backup_format']} backup (decrypted)"
    m.update(meta)
    m["decrypted"] = True
    return arts, comms, m


def _decrypt_to_file(opener, size: int, start: int, version: int, key: bytes, iv: bytes):
    """Stream-decrypt + inflate to a temp file. Returns (path, integrity dict, sha256 of the database)."""
    md5_ok = None
    if version in (14, 15) and size >= start + 32:
        h = hashlib.md5()  # noqa: S324 - format checksum, not security
        with opener() as f:
            left = size - 16
            while left > 0:
                b = f.read(min(CHUNK, left))
                if not b:
                    break
                h.update(b)
                left -= len(b)
            tail = f.read(16)
        md5_ok = h.digest() == tail
    if version == 12:
        ct_end, tag_off = size - 20, size - 20
    elif md5_ok:
        ct_end, tag_off = size - 32, size - 32
    else:
        ct_end, tag_off = size - 16, size - 16
    tag = _read_at(opener, tag_off, 16)
    dec = _gcm(key, iv)
    z = zlib.decompressobj()
    sha = hashlib.sha256()
    fd, path = tempfile.mkstemp(prefix="wa-backup-", suffix=".db")
    with os.fdopen(fd, "wb") as out, opener() as f:
        f.seek(start)
        left = ct_end - start
        while left > 0:
            b = f.read(min(CHUNK, left))
            if not b:
                break
            left -= len(b)
            pt = z.decompress(dec.update(b)) if not z.eof else b""
            if pt:
                out.write(pt)
                sha.update(pt)
        if not z.eof:
            rest = z.flush()
            out.write(rest)
            sha.update(rest)
    tag_ok = None
    try:
        dec.finalize_with_tag(tag)
        tag_ok = True
    except Exception:  # noqa: BLE001 - InvalidTag
        tag_ok = False
    integrity = {"gcm_tag_verified": tag_ok, "md5_trailer_matches": md5_ok, "zlib_complete": z.eof}
    return path, integrity, sha.hexdigest()
