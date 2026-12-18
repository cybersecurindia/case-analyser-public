"""Signal: Android encrypted backups (``signal-YYYY-MM-DD-hh-mm-ss.backup``) and Signal Desktop.

Android backup (open format of Signal-Android FullBackupExporter / FullBackupImporter):
  * file = sequence of frames; frame 0 = 4-byte big-endian length + plaintext ``BackupFrame{header{iv(16),
    salt(32), version}}``;
  * key: ``hash = passphrase``; SHA-512 over ``salt`` then 250,000 rounds of ``hash = SHA512(hash || passphrase)``
    (the first round also absorbs the salt); first 32 bytes -> HKDF-SHA256(salt = 32 zero bytes,
    info = "Backup Export", 64 bytes) -> cipher key (AES-256) || MAC key (HMAC-SHA256);
  * each later frame: IV = big-endian counter (starting at the header IV's first 4 bytes, +1 per frame / blob)
    || header IV[4:16]; AES-256-CTR; MAC = first 10 bytes of HMAC-SHA256 over the ciphertext. Version 0: plaintext
    4-byte length; version >= 1: the 4-byte length is itself encrypted with the frame's cipher stream and MACed;
  * attachment / avatar / sticker blobs follow their frame: own IV (counter), HMAC over IV || ciphertext.
  BackupFrame fields: 1 header, 2 SqlStatement{1 statement, 2 parameters{1 string, 2 uint64, 3 double, 4 blob,
  5 null}}, 3 preference, 4 attachment{1 rowId, 2 attachmentId, 3 length}, 5 version, 6 end, 7 avatar{1 name,
  2 length, 3 recipientId}, 8 sticker{1 rowId, 2 length}, 9 keyValue{1 key, 2 blob, 3 bool, 4 float, 5 int,
  6 long, 7 string}.
  The SQL statements are replayed (CREATE TABLE / CREATE INDEX / INSERT only; ATTACH, PRAGMA and anything else is
  refused) into a private temporary database, which is then read like any Signal database (message / sms / mms,
  recipient, thread, groups, part / attachment). Attachment blobs are decrypted only to be hashed (SHA-256 recorded on
  the message); their content is not stored as items.
  The 30-digit passphrase comes from the case password list (spaces / dashes ignored). Without it: status
  'encrypted' with a note.

Signal Desktop: ``config.json`` holds the SQLCipher key (``"key"`` = 64 hex digits; newer versions keep only
  ``"encryptedKey"``, protected by the OS - DPAPI on Windows, Keychain on macOS, libsecret on Linux - and not readable
  offline). ``sql/db.sqlite`` is SQLCipher 4 (AES-256-CBC pages, HMAC-SHA512, raw key). With the key in the case
  password list the database is decrypted here in pure Python (``cryptography``, Apache-2.0/BSD; no SQLCipher
  binding is needed) and read; otherwise status 'encrypted - needs key'.

Validated against test vectors produced by implementing the encryption side (tests/test_socials.py); not yet
against backups made by the Signal apps themselves.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
from typing import Optional

from . import protobuf as pb
from ._common import art, comm_fanout, msg_art, result

PLATFORM = "Signal"
ME = "(account owner)"
SQLITE_MAGIC = b"SQLite format 3\x00"


class BadMac(ValueError):
    pass


# ====================================================================== Android backup: crypto
def parse_header(head: bytes) -> Optional[dict]:
    if len(head) < 8:
        return None
    n = int.from_bytes(head[:4], "big")
    if not 20 <= n <= 512 or len(head) < 4 + n:
        return None
    try:
        d = pb.as_dict(head[4:4 + n])
        if list(d) != [1]:
            return None
        h = pb.as_dict(d[1][0])
        iv, salt = h.get(1, [b""])[0], h.get(2, [b""])[0]
        if len(iv) != 16 or len(salt) != 32:
            return None
        return {"iv": bytes(iv), "salt": bytes(salt), "version": int(h.get(3, [0])[0]), "header_len": 4 + n}
    except (pb.ProtoError, TypeError, IndexError):
        return None


def norm_passphrase(p: str) -> Optional[str]:
    s = re.sub(r"[\s\-]", "", str(p or ""))
    return s if re.fullmatch(r"\d{30}", s) else None


def backup_key(passphrase: str, salt: bytes) -> bytes:
    inp = passphrase.encode("ascii")
    h = inp
    d = hashlib.sha512()
    if salt:
        d.update(salt)
    for _ in range(250000):
        d.update(h)
        d.update(inp)
        h = d.digest()
        d = hashlib.sha512()
    return h[:32]


def hkdf(ikm: bytes, info: bytes, length: int, salt: bytes = b"\x00" * 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def derive(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    k = hkdf(backup_key(passphrase, salt), b"Backup Export", 64)
    return k[:32], k[32:]


def _ctr(key: bytes, iv: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()


class BackupReader:
    def __init__(self, f, hdr: dict, cipher_key: bytes, mac_key: bytes):
        self.f, self.h, self.ck, self.mk = f, hdr, cipher_key, mac_key
        self.counter = int.from_bytes(hdr["iv"][:4], "big")
        self.version = hdr["version"]
        f.seek(hdr["header_len"])

    def _next_iv(self) -> bytes:
        iv = (self.counter & 0xFFFFFFFF).to_bytes(4, "big") + self.h["iv"][4:]
        self.counter += 1
        return iv

    def _read(self, n: int) -> bytes:
        b = self.f.read(n)
        if len(b) != n:
            raise EOFError("truncated backup")
        return b

    def frame(self) -> Optional[bytes]:
        iv = self._next_iv()
        dec = _ctr(self.ck, iv)
        mac = hmac.new(self.mk, digestmod=hashlib.sha256)
        if self.version >= 1:
            el = self.f.read(4)
            if len(el) < 4:
                return None
            mac.update(el)
            n = int.from_bytes(dec.update(el), "big")
        else:
            el = self.f.read(4)
            if len(el) < 4:
                return None
            n = int.from_bytes(el, "big")
        if n < 10 or n > 256 * 1024 * 1024:
            raise BadMac("implausible frame length (wrong passphrase or damaged file)")
        data = self._read(n)
        body, theirs = data[:-10], data[-10:]
        mac.update(body)
        if not hmac.compare_digest(mac.digest()[:10], theirs):
            raise BadMac("frame MAC mismatch (wrong passphrase or damaged file)")
        return dec.update(body) + dec.finalize()

    def blob(self, length: int) -> str:
        """Decrypt and verify an attachment / avatar / sticker blob; returns the SHA-256 of the plaintext."""
        iv = self._next_iv()
        dec = _ctr(self.ck, iv)
        mac = hmac.new(self.mk, iv, hashlib.sha256)
        sha = hashlib.sha256()
        left = length
        while left:
            c = self._read(min(left, 1 << 20))
            left -= len(c)
            mac.update(c)
            sha.update(dec.update(c))
        if not hmac.compare_digest(mac.digest()[:10], self._read(10)):
            raise BadMac("attachment MAC mismatch")
        return sha.hexdigest()


# ====================================================================== Android backup: replay + read
_SQL_OK = re.compile(r"(?is)^\s*(CREATE\s+TABLE|CREATE\s+(UNIQUE\s+)?INDEX|INSERT\s+INTO)\b")


def _authorizer(action, *_a):
    # 24 ATTACH, 25 DETACH, 19 PRAGMA (except table_info used by us after replay), 31 FUNCTION is allowed
    return sqlite3.SQLITE_DENY if action in (24, 25) else sqlite3.SQLITE_OK


def _param(p: bytes):
    d = pb.as_dict(p)
    if 1 in d:
        return d[1][0].decode("utf-8", "replace")
    if 2 in d:
        v = d[2][0]
        return v - (1 << 64) if v >= 1 << 63 else v
    if 3 in d:
        return pb.double(d[3][0])
    if 4 in d:
        return bytes(d[4][0])
    return None


def decrypt_backup(opener, passphrase: str, limit: int, db_path: str) -> dict:
    """Replay the backup into db_path. Returns counters, key-values and attachment hashes."""
    with opener() as f:
        hdr = parse_header(f.read(4096))
        if not hdr:
            raise ValueError("not a Signal backup")
        ck, mk = derive(passphrase, hdr["salt"])
        rd = BackupReader(f, hdr, ck, mk)
        conn = sqlite3.connect(db_path)
        conn.set_authorizer(_authorizer)
        stats = {"statements": 0, "skipped_statements": 0, "attachments": 0, "avatars": 0, "stickers": 0,
                 "preferences": 0, "key_values": 0, "db_version": None, "backup_version": hdr["version"],
                 "end_frame": False}
        kv: dict = {}
        hashes: dict = {}
        try:
            while True:
                fr = rd.frame()
                if fr is None:
                    break
                d = pb.as_dict(fr)
                if 2 in d:
                    st = pb.as_dict(d[2][0])
                    sql = st.get(1, [b""])[0].decode("utf-8", "replace")
                    params = [_param(p) for p in st.get(2, [])]
                    if _SQL_OK.match(sql) and "sqlite_" not in sql.lower() and \
                            not re.search(r"(?i)\bvirtual\b", sql):
                        try:
                            conn.execute(sql, params)
                            stats["statements"] += 1
                        except sqlite3.Error:
                            stats["skipped_statements"] += 1
                    else:
                        stats["skipped_statements"] += 1
                if 4 in d:
                    a = pb.as_dict(d[4][0])
                    sha = rd.blob(int(a.get(3, [0])[0]))
                    hashes[(int(a.get(1, [0])[0]), int(a.get(2, [0])[0]))] = sha
                    stats["attachments"] += 1
                if 7 in d:
                    a = pb.as_dict(d[7][0])
                    rd.blob(int(a.get(2, [0])[0]))
                    stats["avatars"] += 1
                if 8 in d:
                    a = pb.as_dict(d[8][0])
                    rd.blob(int(a.get(2, [0])[0]))
                    stats["stickers"] += 1
                if 3 in d:
                    stats["preferences"] += 1
                if 5 in d:
                    stats["db_version"] = pb.as_dict(d[5][0]).get(1, [None])[0]
                if 9 in d:
                    k = pb.as_dict(d[9][0])
                    key = k.get(1, [b""])[0].decode("utf-8", "replace")
                    val = None
                    for fn in (7, 6, 5, 3):
                        if fn in k:
                            val = k[fn][0].decode("utf-8", "replace") if fn == 7 else k[fn][0]
                            break
                    if key and val is not None and len(kv) < 500:
                        kv[key] = val
                    stats["key_values"] += 1
                if 6 in d:
                    stats["end_frame"] = True
                    break
        finally:
            conn.commit()
            conn.close()
    return {"stats": stats, "kv": kv, "hashes": hashes}


def _cols(conn, t) -> set:
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}
    except sqlite3.Error:
        return set()


OUT_TYPES = {2, 11, 21, 22, 23, 24, 25, 26, 27}


def read_android_db(conn, limit: int, owner: str, hashes: dict) -> tuple[list, list, dict]:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    rc = _cols(conn, "recipient")
    name_cols = [c for c in ("system_joined_name", "system_display_name", "profile_joined_name", "signal_profile_name",
                             "e164", "phone", "aci", "uuid", "email") if c in rc]
    rec: dict = {}
    if "recipient" in tables:
        num = "e164" if "e164" in rc else "phone" if "phone" in rc else "NULL"
        for row in conn.execute(f"SELECT _id, {num}, {', '.join(name_cols) or 'NULL'} FROM recipient"):
            rid, e164 = row[0], row[1]
            nm = next((x for x in row[2:] if x), None)
            rec[rid] = {"id": e164 or nm or f"recipient {rid}", "name": nm or e164 or f"recipient {rid}"}
    if "groups" in tables and {"title", "recipient_id"} <= _cols(conn, "groups"):
        for title, rid in conn.execute("SELECT title, recipient_id FROM groups"):
            if rid in rec and title:
                rec[rid] = {"id": f"group:{title}", "name": title, "group": True}
    tc = _cols(conn, "thread")
    tcol = "recipient_id" if "recipient_id" in tc else "thread_recipient_id" if "thread_recipient_id" in tc else \
        "recipient_ids" if "recipient_ids" in tc else None
    threads = {}
    if tcol:
        for tid, rid in conn.execute(f"SELECT _id, {tcol} FROM thread"):
            try:
                threads[tid] = rec.get(int(rid)) or {"id": str(rid), "name": str(rid)}
            except (TypeError, ValueError):
                threads[tid] = {"id": str(rid), "name": str(rid)}
    parts: dict = {}
    for pt in ("attachment", "part"):
        if pt in tables:
            pc = _cols(conn, pt)
            mid = "message_id" if "message_id" in pc else "mid" if "mid" in pc else None
            if not mid:
                continue
            sel = [c if c in pc else "NULL" for c in ("_id", "unique_id", "content_type" if "content_type" in pc
                                                      else "ct", "file_name", "data_size")]
            for row in conn.execute(f"SELECT {mid}, {', '.join(sel)} FROM {pt}"):
                m, aid, uid, ct, fn, size = row
                parts.setdefault(m, []).append({"name": fn, "mime": ct, "size": size,
                                                "sha256": hashes.get((aid, uid or 0)) or hashes.get((aid, 0)) or
                                                next((h for (r, _u), h in hashes.items() if r == aid), None)})
    msgs = []
    if "message" in tables:
        mc = _cols(conn, "message")
        frm = "from_recipient_id" if "from_recipient_id" in mc else "recipient_id" if "recipient_id" in mc else \
            "address" if "address" in mc else "NULL"
        sent = "date_sent" if "date_sent" in mc else "date"
        typ = "type" if "type" in mc else "msg_box" if "msg_box" in mc else "0"
        msgs += [("message", *r) for r in conn.execute(
            f"SELECT _id, thread_id, {frm}, {sent}, {typ}, body FROM message ORDER BY {sent}, _id")]
    for t, tcols in (("sms", ("address", "date_sent", "type")), ("mms", ("address", "date", "msg_box"))):
        if t in tables:
            c = _cols(conn, t)
            sel = [x if x in c else "NULL" for x in tcols]
            msgs += [(t, *r) for r in conn.execute(f"SELECT _id, thread_id, {', '.join(sel)}, body FROM {t}")]
    arts, comms = [], []
    for table, mid, tid, frm, ts_ms, typ, body in msgs:
        if len(arts) >= limit:
            break
        thr = threads.get(tid) or {"id": f"thread {tid}", "name": f"thread {tid}"}
        out = (int(typ or 0) & 0x1F) in OUT_TYPES
        try:
            snd = rec.get(int(frm)) if frm is not None else None
        except (TypeError, ValueError):
            snd = None
        sender = owner if out else (snd or thr)["id"]
        ts = (float(ts_ms) / 1000.0) if ts_ms else None
        att = parts.get(mid) if table != "sms" else None
        idx = len(arts)
        arts.append(msg_art(PLATFORM, thr["name"], sender, body or "", ts, f"backup:{table};id={mid}",
                            direction="out" if out else "in", chat_type="group" if thr.get("group") else "direct",
                            attachments=[a.get("name") or a.get("mime") or "attachment" for a in att or []],
                            attachment_details=att, message_type=typ, ts_raw=ts_ms))
        comm_fanout(comms, "chat", sender, [thr["id"]] if out else [owner], ts, idx, thr["name"])
    return arts, comms, {"recipients": len(rec), "threads": len(threads), "messages": len(arts)}


def parse_backup(opener, name: str, passwords: list, limit: int) -> dict:
    cands = [p for p in (norm_passphrase(x) for x in passwords or []) if p]
    note = ("Signal Android encrypted backup. Decryption needs the 30-digit backup passphrase shown when backups were "
            "enabled on the phone; add it to the case password list and retry the encrypted items (Process > Problems).")
    base_meta = {"social_platform": PLATFORM, "social_kind": "android backup", "support_level": "detected",
                 "social_encrypted": True,
                 "support_note": note}
    if not cands:
        return {"status": "encrypted", "status_detail": "Signal backup: passphrase required", "meta": base_meta}
    last_err = None
    for i, p in enumerate(cands):
        fd, tmp = tempfile.mkstemp(prefix="ca_sig_", suffix=".sqlite")
        os.close(fd)
        try:
            try:
                r = decrypt_backup(opener, p, limit, tmp)
            except BadMac as e:
                last_err = e
                continue
            conn = sqlite3.connect(tmp)
            try:
                kv = r["kv"]
                owner_num = kv.get("account.e164") or kv.get("account.phone_number")
                owner = owner_num or ME
                arts, comms, m = read_android_db(conn, limit, owner, r["hashes"])
            finally:
                conn.close()
            acct = {k: v for k, v in kv.items() if k.startswith(("account.", "registration.", "profile."))
                    and isinstance(v, (str, int, float))}
            arts.insert(0, art("social.account", None, f"Signal account {owner_num or ''}",
                               {"phone": owner_num, "username": kv.get("account.username"),
                                "aci": kv.get("account.aci"), "source": "backup key-values", "fields": acct,
                                "backup": r["stats"]}, "backup;account", PLATFORM))
            for c in comms:
                c["artifact_index"] += 1
            res = result(PLATFORM, "android backup (decrypted)", arts, comms,
                         [a["title"] for a in arts], {**m, "backup": r["stats"], "decrypted": True,
                                                       "password_index": i, "support_level": "full",
                                                       "support_note": "Signal backup decrypted with the passphrase "
                                                                       "from the case password list."})
            return res
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return {"status": "encrypted", "status_detail": f"Signal backup: none of the supplied passphrases worked ({last_err})",
            "meta": base_meta}


# ====================================================================== Signal Desktop
def detect_config(hl: str) -> Optional[str]:
    if re.search(r'"key"\s*:\s*"[0-9a-f]{64}"', hl) or ('"encryptedkey"' in hl and len(hl) < 4096):
        return "signal_config"
    return None


def parse_config(obj, name: str) -> Optional[dict]:
    if not isinstance(obj, dict) or not (obj.get("key") or obj.get("encryptedKey")):
        return None
    has_plain = bool(re.fullmatch(r"[0-9a-fA-F]{64}", str(obj.get("key") or "")))
    note = ("Signal Desktop database key in clear: add it to the case password list (64 hex digits) and retry the "
            "encrypted items to decrypt sql/db.sqlite." if has_plain else
            "Signal Desktop database key is protected by the operating system (encryptedKey: DPAPI on Windows, "
            "Keychain on macOS, libsecret on Linux). It cannot be recovered from the files alone; the decrypted key "
            "must be obtained from the live system or the user's OS credentials.")
    a = art("social.account", None, "Signal Desktop configuration",
            {"source": "config.json", "key_in_clear": has_plain, "key_protected_by_os": not has_plain,
             "key": obj.get("key") if has_plain else None, "note": note}, "desktop;config", PLATFORM)
    return result(PLATFORM, "desktop config", [a], None, [note], {"support_note": note})


def sqlcipher_key(p: str) -> Optional[bytes]:
    s = str(p or "").strip()
    m = re.fullmatch(r"(?:x'|0x)?([0-9a-fA-F]{64})'?", s)
    return bytes.fromhex(m.group(1)) if m else None


PAGE = 4096
RESERVE = 80          # IV 16 + HMAC-SHA512 64


def _hmac_key(key: bytes, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3A for b in salt), 2, 32)


def _page_ok(key: bytes, hkey: bytes, page: bytes, pgno: int) -> bool:
    off = 16 if pgno == 1 else 0
    body = page[off:PAGE - RESERVE + 16]
    mac = hmac.new(hkey, body + pgno.to_bytes(4, "little"), hashlib.sha512).digest()
    return hmac.compare_digest(mac, page[PAGE - RESERVE + 16:PAGE - RESERVE + 80])


def sqlcipher_decrypt(opener, key: bytes, out_path: str) -> int:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    with opener() as f, open(out_path, "wb") as out:
        first = f.read(PAGE)
        salt = first[:16]
        hkey = _hmac_key(key, salt)
        if not _page_ok(key, hkey, first, 1):
            raise BadMac("SQLCipher page 1 HMAC mismatch (wrong key or not SQLCipher 4 defaults)")
        pgno, page = 1, first
        while page:
            if len(page) < PAGE:
                break
            if pgno > 1 and not _page_ok(key, hkey, page, pgno):
                raise BadMac(f"SQLCipher page {pgno} HMAC mismatch")
            off = 16 if pgno == 1 else 0
            iv = page[PAGE - RESERVE:PAGE - RESERVE + 16]
            d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            plain = d.update(page[off:PAGE - RESERVE]) + d.finalize()
            out.write((SQLITE_MAGIC if pgno == 1 else b"") + plain + b"\x00" * RESERVE)
            pgno += 1
            page = f.read(PAGE)
    return pgno - 1


def is_desktop_db(name: str, head: bytes, size: int) -> bool:
    return (name or "").lower() == "db.sqlite" and not head.startswith(SQLITE_MAGIC) and size >= PAGE and \
        size % 1024 == 0


def read_desktop_db(conn, limit: int) -> tuple[list, list, dict]:
    convs = {}
    cc = _cols(conn, "conversations")
    sel = [c if c in cc else "NULL" for c in ("id", "e164", "name", "profileName", "type", "json")]
    for cid, e164, nm, prof, typ, js in conn.execute(f"SELECT {', '.join(sel)} FROM conversations"):
        try:
            j = json.loads(js) if js else {}
        except ValueError:
            j = {}
        title = nm or j.get("name") or prof or j.get("profileName") or e164 or j.get("e164") or cid
        convs[cid] = {"id": e164 or j.get("e164") or (f"group:{title}" if typ == "group" else title), "name": title,
                      "group": typ == "group", "service_id": j.get("serviceId") or j.get("uuid")}
    by_sid = {v["service_id"]: v for v in convs.values() if v.get("service_id")}
    mc = _cols(conn, "messages")
    sel = [c if c in mc else "NULL" for c in ("id", "conversationId", "sent_at", "received_at", "type", "body",
                                               "source", "sourceServiceId" if "sourceServiceId" in mc else "sourceUuid",
                                               "json")]
    arts, comms = [], []
    for mid, cid, sent, recv, typ, body, src, ssid, js in conn.execute(
            f"SELECT {', '.join(sel)} FROM messages ORDER BY sent_at, rowid"):
        if len(arts) >= limit:
            break
        c = convs.get(cid) or {"id": str(cid), "name": str(cid)}
        try:
            j = json.loads(js) if js else {}
        except ValueError:
            j = {}
        out = typ == "outgoing"
        snd = by_sid.get(ssid) if ssid else None
        if isinstance(src, (int, float)):        # 'source STRING' has numeric affinity: +91... stored as a number
            src = f"+{int(src)}"
        sender = ME if out else (src or (snd or {}).get("id") or c["id"])
        ts = (float(sent or recv) / 1000.0) if (sent or recv) else None
        att = [{"path": a.get("path"), "name": a.get("fileName"), "mime": a.get("contentType"), "size": a.get("size")}
               for a in j.get("attachments") or [] if isinstance(a, dict)]
        idx = len(arts)
        arts.append(msg_art(PLATFORM, c["name"], sender, body or "", ts, f"desktop:messages;id={mid}",
                            direction="out" if out else "in", message_type=typ, chat_type="group" if c.get("group")
                            else "direct", attachments=[a["path"] or a["name"] for a in att if a["path"] or a["name"]],
                            attachment_details=att or None))
        comm_fanout(comms, "chat", sender, [c["id"]] if out else [ME], ts, idx, c["name"])
    return arts, comms, {"conversations": len(convs), "messages": len(arts)}


def parse_desktop_db(opener, name: str, passwords: list, limit: int) -> dict:
    keys = [k for k in (sqlcipher_key(p) for p in passwords or []) if k]
    note = ("Signal Desktop database (SQLCipher 4). Decryption needs the 64-hex-digit key from config.json "
            "(\"key\"); when config.json holds only \"encryptedKey\" the key must first be unwrapped with the OS "
            "credentials (DPAPI / Keychain / libsecret). Add the key to the case password list and retry the encrypted items "
            "(Process > Problems).")
    meta = {"social_platform": PLATFORM, "social_kind": "desktop database", "support_level": "detected",
            "social_encrypted": True,
            "support_note": note}
    err = None
    for i, k in enumerate(keys):
        fd, tmp = tempfile.mkstemp(prefix="ca_sigd_", suffix=".sqlite")
        os.close(fd)
        try:
            try:
                pages = sqlcipher_decrypt(opener, k, tmp)
            except BadMac as e:
                err = e
                continue
            conn = sqlite3.connect(pathlike_ro(tmp), uri=True)
            try:
                arts, comms, m = read_desktop_db(conn, limit)
            finally:
                conn.close()
            return result(PLATFORM, "desktop database (decrypted)", arts, comms, [a["title"] for a in arts],
                          {**m, "pages": pages, "decrypted": True, "password_index": i, "support_level": "full",
                           "support_note": "Signal Desktop database decrypted with the key from the case password "
                                           "list (SQLCipher 4 defaults)."})
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return {"status": "encrypted", "status_detail": "Signal Desktop database: encrypted - needs key" +
            (f" (supplied keys did not match: {err})" if err else ""), "meta": meta}


def pathlike_ro(p: str) -> str:
    import pathlib
    return pathlib.Path(p).as_uri() + "?mode=ro"
