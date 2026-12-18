"""OpenPGP (RFC 4880 / 9580) parsing for PGP/MIME and inline PGP. No decryption, no key handling.

* ``find_inline(text)`` -> list of blocks: signed cleartext (text + signer key id), armoured messages
  (encrypted: recipient key ids; signed-only: literal content + key id), detached signatures.
* ``parse_packets(binary)`` -> dict with key ids, literal content (when not encrypted) and creation time.
"""
from __future__ import annotations

import base64
import bz2
import datetime as _dt
import re
import zlib

ARMOR = re.compile(r"-----BEGIN PGP (MESSAGE|SIGNATURE|SIGNED MESSAGE|PUBLIC KEY BLOCK|PRIVATE KEY BLOCK)-----"
                   r"(.*?)(?:-----END PGP \1-----|\Z)", re.S)
CLEAR = re.compile(r"-----BEGIN PGP SIGNED MESSAGE-----\r?\n(.*?)\r?\n\r?\n(.*?)\r?\n"
                   r"-----BEGIN PGP SIGNATURE-----(.*?)-----END PGP SIGNATURE-----", re.S)
PUBALG = {1: "RSA", 2: "RSA", 3: "RSA", 16: "ElGamal", 17: "DSA", 18: "ECDH", 19: "ECDSA", 22: "EdDSA",
          25: "X25519", 27: "Ed25519"}


def dearmor(block: str) -> bytes:
    lines = block.replace("\r", "").split("\n")
    # skip armour headers (Version:, Comment:, Hash: ...) up to the blank line
    i = 0
    while i < len(lines) and lines[i].strip() and ":" in lines[i] and not re.fullmatch(r"[A-Za-z0-9+/=]+",
                                                                                      lines[i].strip()):
        i += 1
    body = [ln.strip() for ln in lines[i:] if ln.strip() and not ln.startswith("=") and not ln.startswith("-----")]
    s = "".join(body)
    return base64.b64decode(re.sub(r"[^A-Za-z0-9+/]", "", s) + "===")


def _packets(data: bytes, depth: int = 0):
    pos = 0
    n = len(data)
    while pos < n:
        h = data[pos]
        if not h & 0x80:
            return
        pos += 1
        if h & 0x40:  # new format
            tag = h & 0x3F
            body = bytearray()
            while True:
                if pos >= n:
                    return
                l1 = data[pos]
                if l1 < 192:
                    ln, pos = l1, pos + 1
                    partial = False
                elif l1 < 224:
                    ln, pos = ((l1 - 192) << 8) + data[pos + 1] + 192, pos + 2
                    partial = False
                elif l1 == 255:
                    ln, pos = int.from_bytes(data[pos + 1:pos + 5], "big"), pos + 5
                    partial = False
                else:
                    ln, pos = 1 << (l1 & 0x1F), pos + 1
                    partial = True
                body += data[pos:pos + ln]
                pos += ln
                if not partial:
                    break
            yield tag, bytes(body)
        else:
            tag = (h >> 2) & 0x0F
            lt = h & 3
            if lt == 3:
                ln = n - pos
            else:
                k = (1, 2, 4)[lt]
                ln = int.from_bytes(data[pos:pos + k], "big")
                pos += k
            yield tag, data[pos:pos + ln]
            pos += ln


def parse_packets(data: bytes, depth: int = 0, res: dict | None = None) -> dict:
    res = res if res is not None else {"key_ids": [], "recipient_key_ids": [], "encrypted": False,
                                       "signed": False}
    if depth > 8:
        return res
    try:
        for tag, body in _packets(data):
            if tag == 1 and len(body) >= 10:        # public-key encrypted session key
                res["encrypted"] = True
                kid = body[1:9].hex().upper()
                res["recipient_key_ids"].append({"key_id": kid, "algorithm": PUBALG.get(body[9], str(body[9]))})
            elif tag == 3:                           # symmetric-key encrypted session key
                res["encrypted"] = True
                res["symmetric"] = True
            elif tag in (9, 18, 20):                 # encrypted data
                res["encrypted"] = True
            elif tag == 2:                           # signature
                res["signed"] = True
                _sig(body, res)
            elif tag == 4 and len(body) >= 13:       # one-pass signature
                res["signed"] = True
                kid = body[4:12].hex().upper()
                if kid not in res["key_ids"]:
                    res["key_ids"].append(kid)
            elif tag == 8 and body:                  # compressed data
                alg, payload = body[0], body[1:]
                try:
                    if alg == 0:
                        inner = payload
                    elif alg == 1:
                        inner = zlib.decompress(payload, -15)
                    elif alg == 2:
                        inner = zlib.decompress(payload)
                    elif alg == 3:
                        inner = bz2.decompress(payload)
                    else:
                        continue
                    parse_packets(inner, depth + 1, res)
                except Exception:
                    res.setdefault("notes", []).append("compressed packet not decoded")
            elif tag == 11 and len(body) >= 6:       # literal data
                fl = body[1]
                name = body[2:2 + fl].decode("utf-8", "replace")
                res["literal_name"] = name or None
                res["content"] = body[2 + fl + 4:]
    except Exception as e:  # noqa: BLE001
        res.setdefault("notes", []).append(f"packet parse stopped: {type(e).__name__}")
    return res


def _sig(body: bytes, res: dict) -> None:
    v = body[0]
    if v == 3 and len(body) >= 19:
        kid = body[7:15].hex().upper()
        res.setdefault("signature_created", _ts(int.from_bytes(body[3:7], "big")))
        if kid not in res["key_ids"]:
            res["key_ids"].append(kid)
        return
    if v in (4, 5, 6) and len(body) >= 6:
        lenb = 4 if v == 6 else 2
        p = 4
        for _ in range(2):  # hashed, unhashed subpackets
            ln = int.from_bytes(body[p:p + lenb], "big")
            sp = body[p + lenb:p + lenb + ln]
            p += lenb + ln
            q = 0
            while q < len(sp):
                l1 = sp[q]
                if l1 < 192:
                    sl, q = l1, q + 1
                elif l1 < 255:
                    sl, q = ((l1 - 192) << 8) + sp[q + 1] + 192, q + 2
                else:
                    sl, q = int.from_bytes(sp[q + 1:q + 5], "big"), q + 5
                st = sp[q] & 0x7F if q < len(sp) else 0
                val = sp[q + 1:q + sl]
                if st == 16 and len(val) == 8:
                    kid = val.hex().upper()
                    if kid not in res["key_ids"]:
                        res["key_ids"].append(kid)
                elif st == 33 and len(val) >= 21:
                    fp = val[1:].hex().upper()
                    res.setdefault("fingerprints", [])
                    if fp not in res["fingerprints"]:
                        res["fingerprints"].append(fp)
                    if len(fp) == 40 and fp[-16:] not in res["key_ids"]:
                        res["key_ids"].append(fp[-16:])
                elif st == 2 and len(val) == 4:
                    res.setdefault("signature_created", _ts(int.from_bytes(val, "big")))
                q += sl


def _ts(v: int) -> str | None:
    try:
        return _dt.datetime.fromtimestamp(v, _dt.timezone.utc).isoformat()
    except Exception:
        return None


def parse_armored(text: str) -> dict:
    try:
        return parse_packets(dearmor(text))
    except Exception as e:  # noqa: BLE001
        return {"key_ids": [], "recipient_key_ids": [], "encrypted": False, "signed": False,
                "notes": [f"armour not decoded: {type(e).__name__}"]}


def find_inline(text: str) -> list[dict]:
    """Inline PGP blocks in a text body."""
    out = []
    for m in CLEAR.finditer(text or ""):
        sig = parse_armored(m.group(3))
        clear = "\n".join(ln[2:] if ln.startswith("- ") else ln for ln in m.group(2).replace("\r", "").split("\n"))
        hm = re.search(r"Hash:\s*(\S+)", m.group(1))
        out.append({"scheme": "OpenPGP (inline)", "type": "signed", "key_ids": sig.get("key_ids", []),
                    "hash": hm.group(1) if hm else None, "signature_created": sig.get("signature_created"),
                    "text": clear, "span": (m.start(), m.end())})
    for m in ARMOR.finditer(text or ""):
        kind = m.group(1)
        if kind == "SIGNED MESSAGE" or any(b["span"][0] <= m.start() < b["span"][1] for b in out):
            continue
        r = parse_armored(m.group(2))
        d = {"scheme": "OpenPGP (inline)", "span": (m.start(), m.end()), "key_ids": r.get("key_ids", [])}
        if kind == "MESSAGE":
            d["type"] = "encrypted" if r.get("encrypted") else ("signed" if r.get("signed") else "message")
            d["recipient_key_ids"] = r.get("recipient_key_ids", [])
            if not r.get("encrypted") and r.get("content") is not None:
                d["text"] = r["content"].decode("utf-8", "replace")
        elif kind == "SIGNATURE":
            d["type"] = "detached signature"
            d["signature_created"] = r.get("signature_created")
        else:
            d["type"] = kind.lower()
        out.append(d)
    return out
