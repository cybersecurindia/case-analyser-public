"""VeraCrypt / TrueCrypt volumes: "possibly encrypted" detection and read-only decryption with a known password.

Detection. A VeraCrypt/TrueCrypt volume has no signature: without the password it is indistinguishable from
random data (or a securely wiped area). A partition / disk with no recognised structure, a size that is a
multiple of 512 and >= 292 KiB, and near-maximal entropy in several sampled blocks is therefore reported as
"possibly an encrypted container (VeraCrypt/TrueCrypt or similar)" - an investigative lead, never a finding.
MBR system encryption is suggested when the boot sector contains the VeraCrypt / TrueCrypt boot loader.

Decryption (documented VeraCrypt volume format, https://veracrypt.fr/en/VeraCrypt%20Volume%20Format%20Specification.html):
  header = first 512 bytes (also tried: hidden-volume header at 64 KiB, backup headers at the end; system
  encryption: sector 62 of the drive). salt = header[0:64]; header key = KDF(password [+keyfiles], salt);
  header[64:512] is XTS-decrypted (data unit 0); success = magic "VERA" / "TRUE" + both CRC-32s match.
  Master key = decrypted header[256:...]; data units are 512-byte sectors numbered from the start of the host
  (partition / container; for system encryption: the drive).

KDFs: PBKDF2-HMAC with SHA-512, SHA-256, BLAKE2s-256, RIPEMD-160 (legacy / TrueCrypt), SHA-1 (old TrueCrypt)
from hashlib; Argon2id (VeraCrypt 1.26.x+) from ``cryptography``. Whirlpool and Streebog are NOT available
(not in hashlib/OpenSSL here and no permissively licensed vetted implementation is bundled) - reported.
Ciphers: AES-256 (XTS from ``cryptography``) and Camellia-256 (XTS built on ``cryptography``'s Camellia block
cipher). Serpent, Twofish, Kuznyechik and all cascades are NOT supported - reported as such.

PIM: iterations = 15000 + PIM*1000 (non-system) / PIM*2048 (system, SHA-256/BLAKE2s/Streebog); PIM 0 = defaults.
Keyfiles: VeraCrypt keyfile pool (CRC-32 mixing of the first 1 MiB of each keyfile into a 64/128-byte pool added
to the password bytes).

Passwords come from the case password list. Optional PIM / keyfiles use the entry syntax::

    secret                      plain password, default PIM
    secret|pim=485              with PIM
    secret|keyfiles=/k/a.jpg,/k/b.bin|pim=10
"""
from __future__ import annotations

import hashlib
import math
import struct
import threading
import zlib

from .errors import ImageReadError

UNIT = 512
HEADER = 512
DATA_OFFSET = 131072
BOOT_HEADER_OFFSET = 62 * 512
MIN_SIZE = 292 * 1024
KEYFILE_MAX_READ = 1024 * 1024
MAX_PKCS5_OUT = 192

# (name, hashlib name or 'argon2', default iterations (normal, system), truecrypt iterations (normal, system))
PRFS = [("sha512", "sha512", (500000, 500000), (1000, None)),
        ("sha256", "sha256", (500000, 200000), (None, None)),
        ("blake2s", "blake2s256", (500000, 200000), (None, None)),
        ("ripemd160", "ripemd160", (655331, 327661), (2000, 1000)),
        ("sha1", "sha1", (None, None), (2000, None)),
        ("argon2id", "argon2", (None, None), (None, None))]
UNSUPPORTED_PRFS = ["whirlpool", "streebog"]
#: KDFs tried (None = all of PRFS). Tests / administrators may narrow it (e.g. ("sha512",)) to save time.
ENABLED_PRFS: tuple[str, ...] | None = None
UNSUPPORTED_CIPHERS = ["serpent", "twofish", "kuznyechik", "cascades (e.g. AES-Twofish-Serpent)"]


# --------------------------------------------------------------------------- password entries

def parse_secret(entry: str) -> dict:
    """'pw|pim=5|keyfiles=a,b' -> {'password': 'pw', 'pim': 5, 'keyfiles': ['a', 'b']}."""
    parts = str(entry).split("|")
    out = {"password": parts[0], "pim": 0, "keyfiles": []}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        k = k.strip().lower()
        if k == "pim" and v.strip().isdigit():
            out["pim"] = int(v.strip())
        elif k == "keyfiles":
            out["keyfiles"] = [x for x in v.split(",") if x]
        else:                       # a literal '|' in the password
            out["password"] += "|" + p
    return out


def apply_keyfiles(password: bytes, keyfiles: list) -> bytes:
    """VeraCrypt keyfile pool mixing (Keyfiles.c semantics). ``keyfiles``: paths or bytes."""
    if not keyfiles:
        return password
    size = 64 if len(password) <= 64 else 128
    pool = bytearray(size)
    for kf in keyfiles:
        data = kf if isinstance(kf, (bytes, bytearray)) else open(kf, "rb").read(KEYFILE_MAX_READ)
        data = bytes(data[:KEYFILE_MAX_READ])
        reg = 0xFFFFFFFF
        pos = 0
        for b in data:
            reg = zlib.crc32(bytes((b,)), reg ^ 0xFFFFFFFF) ^ 0xFFFFFFFF     # raw CRC register (UPDC32)
            for sh in (24, 16, 8, 0):
                pool[pos] = (pool[pos] + ((reg >> sh) & 0xFF)) & 0xFF
                pos += 1
            if pos >= size:
                pos = 0
    pw = bytearray(password) + bytearray(max(0, size - len(password)))
    for i in range(size):
        pw[i] = (pw[i] + pool[i]) & 0xFF
    return bytes(pw)


def iterations(prf: str, pim: int, system: bool, truecrypt: bool) -> int | None:
    row = next(r for r in PRFS if r[0] == prf)
    if truecrypt:
        return row[3][1 if system else 0] if not pim else None
    if prf in ("sha1",):
        return None
    if pim:
        if system and prf in ("sha256", "blake2s", "streebog"):
            return pim * 2048
        if system and prf == "ripemd160":
            return pim * 2048
        return 15000 + pim * 1000
    return row[2][1 if system else 0]


def _argon2(pw: bytes, salt: bytes, pim: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    p = pim or 12
    mem = min(64 + (p - 1) * 32, 1024) * 1024
    t = 3 + (p - 1) // 3 if p <= 31 else 13 + (p - 31)
    return Argon2id(salt=salt, length=MAX_PKCS5_OUT, iterations=t, lanes=1, memory_cost=mem).derive(pw)


def derive(prf: str, pw: bytes, salt: bytes, iters: int, pim: int = 0) -> bytes:
    if prf == "argon2id":
        return _argon2(pw, salt, pim)
    hname = next(r[1] for r in PRFS if r[0] == prf)
    return hashlib.pbkdf2_hmac(hname, pw, salt, iters, MAX_PKCS5_OUT)


# --------------------------------------------------------------------------- XTS

def _gf_mul_alpha(t: int) -> int:
    t <<= 1
    if t >> 128:
        t = (t & ((1 << 128) - 1)) ^ 0x87
    return t


class _Cipher:
    """XTS decrypt/encrypt of whole data units for one cipher (key = primary || secondary, 64 bytes)."""

    def __init__(self, name: str, key: bytes):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self.name = name
        self.key = key
        self._C, self._alg, self._modes = Cipher, algorithms, modes
        if name == "camellia":
            try:
                from cryptography.hazmat.decrepit.ciphers.algorithms import Camellia
            except ImportError:      # older cryptography
                Camellia = algorithms.Camellia
            self._k1 = Cipher(Camellia(key[:32]), modes.ECB())
            self._k2 = Cipher(Camellia(key[32:64]), modes.ECB())

    def _xts(self, data: bytes, unit: int, decrypt: bool) -> bytes:
        tweak = unit.to_bytes(16, "little")
        if self.name == "aes":
            c = self._C(self._alg.AES(self.key[:64]), self._modes.XTS(tweak))
            ctx = c.decryptor() if decrypt else c.encryptor()
            return ctx.update(data) + ctx.finalize()
        e2 = self._k2.encryptor()
        t = int.from_bytes(e2.update(tweak) + e2.finalize(), "little")
        n = len(data) // 16
        tws = []
        for _ in range(n):
            tws.append(t)
            t = _gf_mul_alpha(t)
        x = b"".join(tw.to_bytes(16, "little") for tw in tws)
        xi = int.from_bytes(x, "little")
        pre = (int.from_bytes(data[:n * 16], "little") ^ xi).to_bytes(n * 16, "little")
        ctx = self._k1.decryptor() if decrypt else self._k1.encryptor()
        mid = ctx.update(pre) + ctx.finalize()
        return (int.from_bytes(mid, "little") ^ xi).to_bytes(n * 16, "little")

    def decrypt(self, data: bytes, unit: int) -> bytes:
        return self._xts(data, unit, True)

    def encrypt(self, data: bytes, unit: int) -> bytes:
        return self._xts(data, unit, False)


CIPHERS = ("aes", "camellia")


def _try_cipher(name: str, dk: bytes):
    try:
        return _Cipher(name, dk[:64])
    except ValueError:              # cryptography refuses XTS keys whose halves are equal
        return None


# --------------------------------------------------------------------------- header

def _crc(b: bytes) -> int:
    return zlib.crc32(b) & 0xFFFFFFFF


def _candidates(secret: dict, system: bool, prfs) -> list[tuple[str, bool, int | None]]:
    out = []
    for prf, _h, _d, _t in PRFS:
        if prfs and prf not in prfs:
            continue
        for tc in (False, True):
            if prf == "argon2id":
                if not tc and not system:
                    out.append((prf, False, None))
                continue
            it = iterations(prf, secret.get("pim", 0), system, tc)
            if it is not None:
                out.append((prf, tc, it))
    return out


def _derive_safe(prf: str, pw: bytes, salt: bytes, it, pim: int) -> bytes | None:
    try:
        return derive(prf, pw, salt, it or 0, pim)
    except Exception:  # noqa: BLE001 - digest not available in this OpenSSL build / memory
        return None


def decrypt_header(enc: bytes, secret: dict, *, system: bool = False, prfs=None, ciphers=CIPHERS) -> dict | None:
    """Try every supported KDF x cipher. Returns the parsed header dict (incl. 'cipher' object) or None.

    The (deliberately slow) key derivations run in parallel threads (hashlib / OpenSSL release the GIL); the
    results are checked in the fixed PRFS order, so the outcome is deterministic."""
    if len(enc) < HEADER:
        return None
    salt = enc[:64]
    pw = apply_keyfiles(secret["password"].encode("utf-8"), secret.get("keyfiles") or [])
    cands = _candidates(secret, system, prfs or ENABLED_PRFS)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(cands)))) as pool:
        dks = list(pool.map(lambda c: _derive_safe(c[0], pw, salt, c[2], secret.get("pim", 0)), cands))
    for (prf, tc, it), dk in zip(cands, dks):
        if dk is None:
            continue
        for cn in ciphers:
            hc = _try_cipher(cn, dk)
            if hc is None:
                continue
            dec = hc.decrypt(enc[64:HEADER], 0)
            if dec[0:4] not in (b"VERA", b"TRUE"):
                continue
            if _crc(dec[256 - 64:HEADER - 64]) != struct.unpack_from(">I", dec, 72 - 64)[0]:
                continue
            if _crc(dec[0:252 - 64]) != struct.unpack_from(">I", dec, 252 - 64)[0]:
                continue
            h = _parse(dec)
            h.update(prf=prf, header_cipher=cn, truecrypt_iterations=tc, iterations=it,
                     kdf=("Argon2id" if prf == "argon2id" else f"PBKDF2-HMAC-{prf.upper()}"))
            h["cipher"] = _try_cipher(cn, dec[256 - 64:256 - 64 + 64])
            if h["cipher"] is None:
                continue
            return h
    return None


def _parse(dec: bytes) -> dict:
    g = lambda off, fmt: struct.unpack_from(fmt, dec, off - 64)[0]  # noqa: E731
    return {"format": "VeraCrypt" if dec[:4] == b"VERA" else "TrueCrypt", "header_version": g(68, ">H"),
            "required_program_version": f"{g(70, '>H'):x}", "hidden_volume_size": g(92, ">Q"),
            "volume_size": g(100, ">Q"), "encrypted_area_start": g(108, ">Q"),
            "encrypted_area_size": g(116, ">Q"), "flags": g(124, ">I"),
            "sector_size": g(128, ">I") or 512, "system_encryption": bool(g(124, ">I") & 1)}


class DecryptedSource:
    """Plaintext view. ``mode='volume'``: bytes [area_start, area_start+area_size) of ``src`` decrypted
    (size = area_size). ``mode='disk'``: same size as ``src``; the encrypted area is decrypted in place and the
    rest passes through (system encryption, incl. partially encrypted drives)."""

    def __init__(self, src, cipher: _Cipher, area_start: int, area_size: int, mode: str = "volume", name: str = ""):
        self.src, self.cipher, self.start, self.area = src, cipher, area_start, area_size
        self.mode = mode
        self.size = area_size if mode == "volume" else src.size
        self.name = name or "VeraCrypt"
        self._lock = threading.Lock()

    def _dec_abs(self, aoff: int, n: int) -> bytes:
        """Decrypt host bytes [aoff, aoff+n) (inside the encrypted area)."""
        a0 = aoff - (aoff % UNIT)
        a1 = aoff + n
        a1 = a1 + (-a1 % UNIT)
        raw = self.src.read_at(a0, a1 - a0)
        if len(raw) < a1 - a0:
            raw = raw + b"\0" * (a1 - a0 - len(raw))
        out = bytearray()
        for k in range(0, len(raw), UNIT):
            out += self.cipher.decrypt(raw[k:k + UNIT], (a0 + k) // UNIT)
        return bytes(out[aoff - a0:aoff - a0 + n])

    def read_at(self, offset: int, size: int) -> bytes:
        if offset >= self.size or size <= 0:
            return b""
        size = min(size, self.size - offset)
        if self.mode == "volume":
            return self._dec_abs(self.start + offset, size)
        out, pos, end = [], offset, offset + size
        a_end = self.start + self.area
        while pos < end:
            if pos < self.start:
                n = min(end, self.start) - pos
                out.append(self.src.read_at(pos, n))
            elif pos < a_end:
                n = min(end, a_end) - pos
                out.append(self._dec_abs(pos, n))
            else:
                n = end - pos
                out.append(self.src.read_at(pos, n))
            pos += n
        return b"".join(out)


# --------------------------------------------------------------------------- detection / unlock

def entropy(b: bytes) -> float:
    if not b:
        return 0.0
    counts = [0] * 256
    for x in b:
        counts[x] += 1
    n = len(b)
    return -sum(c / n * math.log2(c / n) for c in counts if c)


def looks_encrypted(src, samples: int = 4, block: int = 65536) -> dict | None:
    """Entropy / size heuristic. Returns a report dict when the source looks like random data, else None."""
    size = src.size
    if size < MIN_SIZE or size % 512:
        return None
    # the first sample skips 4 KiB: a damaged / wiped primary header must not hide a container whose backup header
    # is intact
    offs = sorted({4096, *(max(4096, ((size - block) * k // max(1, samples - 1)) // 512 * 512)
                           for k in range(samples))})
    ents = []
    for o in offs:
        try:
            b = src.read_at(o, block)
        except ImageReadError:
            return None
        if len(b) < 4096:
            continue
        ents.append(round(entropy(b), 4))
    if not ents or min(ents) < 7.99:
        return None
    return {"heuristic": "entropy+size", "sampled_offsets": offs, "entropy_bits_per_byte": ents,
            "note": "Possibly an encrypted container (VeraCrypt/TrueCrypt or similar): no known structure and "
                    "near-random content. This cannot be proven without the password; wiped (random-filled) "
                    "areas look the same."}


def boot_loader(sector0: bytes) -> str | None:
    if b"VeraCrypt" in sector0:
        return "VeraCrypt"
    if b"TrueCrypt" in sector0:
        return "TrueCrypt"
    return None


_CACHE: dict = {}          # (sha256 of the header sectors, secrets) -> (header dict, cipher) | None; per process
_CACHE_LOCK = threading.Lock()


def unlock_volume(src, secrets: list[str], name: str = "") -> tuple[DecryptedSource | None, dict]:
    """Try normal, hidden and backup headers of a partition/container with every secret. Results (incl. failures)
    are cached in memory per process, keyed by the header bytes, so re-discovering the same volume (worker
    processes, include_vss) does not repeat the deliberately slow key derivation."""
    try:
        key_material = src.read_at(0, HEADER) + src.read_at(65536, HEADER) + (
            src.read_at(src.size - DATA_OFFSET, HEADER) if src.size > 2 * DATA_OFFSET else b"")
    except ImageReadError:
        key_material = b""
    ck = (hashlib.sha256(key_material).hexdigest(), tuple(secrets))
    with _CACHE_LOCK:
        hit = _CACHE.get(ck)
    if hit is None and ck in _CACHE:
        return None, {"tried_secrets": len(secrets), "unsupported_prfs": UNSUPPORTED_PRFS,
                      "unsupported_ciphers": UNSUPPORTED_CIPHERS, "cached": True}
    if hit is not None:
        h, cipher = hit
        area = h["encrypted_area_size"] or h["volume_size"]
        return DecryptedSource(src, cipher, h["encrypted_area_start"], area, "volume", name or "VeraCrypt volume"), \
            dict(h)
    ds, h = _unlock_volume(src, secrets, name)
    with _CACHE_LOCK:
        if len(_CACHE) > 256:
            _CACHE.clear()
        _CACHE[ck] = (dict(h), ds.cipher) if ds is not None else None
    return ds, h


def _unlock_volume(src, secrets: list[str], name: str = "") -> tuple[DecryptedSource | None, dict]:
    tried = []
    size = src.size
    locs = [("normal", 0), ("hidden", 65536)]
    if size > 2 * DATA_OFFSET:
        locs += [("backup", size - DATA_OFFSET), ("hidden backup", size - 65536)]
    heads = {}
    for lbl, off in locs:
        try:
            heads[lbl] = src.read_at(off, HEADER)
        except ImageReadError:
            pass
    for s in secrets:
        sec = parse_secret(s)
        for lbl, off in locs:
            enc = heads.get(lbl)
            if not enc:
                continue
            if lbl in ("backup", "hidden backup") and not _backup_needed(heads):
                continue
            h = decrypt_header(enc, sec)
            if h:
                h["header_location"] = lbl
                if h["system_encryption"]:
                    h["note"] = "header flags system encryption; decrypted as a volume"
                start = h["encrypted_area_start"]
                area = h["encrypted_area_size"] or h["volume_size"]
                ds = DecryptedSource(src, h.pop("cipher"), start, area, "volume", name or "VeraCrypt volume")
                h["unlocked_with"] = "password" + (" + keyfiles" if sec["keyfiles"] else "") + (
                    f" (PIM {sec['pim']})" if sec["pim"] else "")
                return ds, h
        tried.append(s)
    return None, {"tried_secrets": len(secrets), "unsupported_prfs": UNSUPPORTED_PRFS,
                  "unsupported_ciphers": UNSUPPORTED_CIPHERS}


def _backup_needed(heads: dict) -> bool:
    """Backup headers are tried only when the primary header area is blank (damaged / wiped primary)."""
    h = heads.get("normal") or b""
    return not any(h)


def unlock_system(disk, secrets: list[str]) -> tuple[DecryptedSource | None, dict]:
    """MBR system encryption: header at sector 62; returns a whole-disk view with the area decrypted."""
    try:
        enc = disk.read_at(BOOT_HEADER_OFFSET, HEADER)
    except ImageReadError:
        return None, {}
    for s in secrets:
        sec = parse_secret(s)
        h = decrypt_header(enc, sec, system=True)
        if h:
            h["header_location"] = "system (sector 62)"
            ds = DecryptedSource(disk, h.pop("cipher"), h["encrypted_area_start"], h["encrypted_area_size"], "disk",
                                 "VeraCrypt system encryption")
            h["unlocked_with"] = "password" + (" + keyfiles" if sec["keyfiles"] else "")
            if h["encrypted_area_size"] < h["volume_size"]:
                h["partially_encrypted"] = True
            return ds, h
    return None, {"tried_secrets": len(secrets)}
