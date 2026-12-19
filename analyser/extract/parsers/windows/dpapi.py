"""Windows DPAPI (Data Protection API) master-key and blob decryption — clean-room implementation.

This is the documented Microsoft DPAPI format (MS-DPAPI; public papers by Picod & Bursztein, Burzstein's
"Reversing DPAPI", and Passcape's documentation). The algorithm is re-implemented here from those public
descriptions; **no GPL code is used**. The ``cryptography`` package (BSD/Apache) provides the primitives.

Nothing here runs by default. Decryption happens only when the examiner has supplied the user's Windows password
(or, for SYSTEM-protected secrets, the LSA ``DPAPI_SYSTEM`` secret) from the case password list, and every such use
is audited by the feature layer. Values obtained are still subject to ``include_secrets`` (masked + SHA-256 by
default). We never brute force; a password is tried only if it is on the case list.

Public API
----------
* ``parse_masterkey_file(data)``                  -> MasterKeyFile (GUID + encrypted master-key blob fields)
* ``derive_prekey_sha1(password, sid)``           -> 20-byte user key (local account, modern SHA1 path)
* ``derive_prekey_ntlm(ntlm_hash, sid)``          -> user key from an NTLM hash (no plaintext password)
* ``decrypt_masterkey(mkf, prekey)``              -> 64-byte master key, or None if the key is wrong
* ``parse_blob(data)``                            -> DPAPIBlob
* ``decrypt_blob(blob, masterkey, entropy=None)`` -> plaintext bytes, or None

The test suite (tests/test_crypto_credentials_dpapi.py) carries an independent *encryption* implementation so the
decryption here is exercised against blobs it did not itself create.
"""
from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass
from typing import Optional

# CALG_* algorithm identifiers that appear in master-key files and blobs
CALG_SHA1 = 0x8004
CALG_SHA256 = 0x800C
CALG_SHA512 = 0x800E
CALG_3DES = 0x6603
CALG_AES128 = 0x660E
CALG_AES192 = 0x660F
CALG_AES256 = 0x6610

_HASH = {CALG_SHA1: hashlib.sha1, CALG_SHA256: hashlib.sha256, CALG_SHA512: hashlib.sha512}
_HASH_BLOCK = {CALG_SHA1: 64, CALG_SHA256: 64, CALG_SHA512: 128}
_CIPHER_KEYLEN = {CALG_3DES: 24, CALG_AES128: 16, CALG_AES192: 24, CALG_AES256: 32}
_CIPHER_IVLEN = {CALG_3DES: 8, CALG_AES128: 16, CALG_AES192: 16, CALG_AES256: 16}

ALGO_NAMES = {CALG_SHA1: "SHA1", CALG_SHA256: "SHA256", CALG_SHA512: "SHA512",
              CALG_3DES: "3DES", CALG_AES128: "AES-128", CALG_AES192: "AES-192", CALG_AES256: "AES-256"}


# --------------------------------------------------------------------------- primitives
def _cipher_decrypt(alg: int, key: bytes, iv: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    if alg == CALG_3DES:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        algo = TripleDES(key)
    else:
        from cryptography.hazmat.primitives.ciphers import algorithms
        algo = algorithms.AES(key)
    dec = Cipher(algo, modes.CBC(iv)).decryptor()
    return dec.update(data) + dec.finalize()


def _pbkdf2(hash_alg: int, password: bytes, salt: bytes, iterations: int, dklen: int) -> bytes:
    return hashlib.pbkdf2_hmac(_HASH[hash_alg]().name, password, salt, iterations, dklen)


def _derive_session_key(session_key: bytes, hash_alg: int, want: int) -> bytes:
    """Key-material expansion used by DPAPI blobs when the cipher key is longer than the hash output
    (the documented "CryptSessionKeyXP" ipad/opad expansion)."""
    digest = _HASH[hash_alg]
    if want <= digest().digest_size:
        return session_key
    block = _HASH_BLOCK[hash_alg]
    k = session_key
    if len(k) > block:
        k = digest(k).digest()
    k = k.ljust(block, b"\x00")
    ipad = bytes(b ^ 0x36 for b in k)
    opad = bytes(b ^ 0x5C for b in k)
    return digest(ipad).digest() + digest(opad).digest()


# --------------------------------------------------------------------------- master-key file
@dataclass
class MasterKeyFile:
    guid: str
    version: int
    salt: bytes
    rounds: int
    hash_alg: int
    crypt_alg: int
    data: bytes          # encrypted master key (+ verification HMAC)
    policy: int = 0

    @property
    def hash_name(self) -> str:
        return ALGO_NAMES.get(self.hash_alg, hex(self.hash_alg))

    @property
    def crypt_name(self) -> str:
        return ALGO_NAMES.get(self.crypt_alg, hex(self.crypt_alg))


def is_masterkey_file(data: bytes) -> bool:
    if len(data) < 0x90:
        return False
    try:
        ver, = struct.unpack_from("<L", data, 0)
    except struct.error:
        return False
    if ver not in (1, 2):
        return False
    # bytes 4..76 hold the GUID as a UTF-16-LE string of 36 chars
    try:
        guid = data[4:76].decode("utf-16-le")
    except UnicodeDecodeError:
        return False
    return len(guid.strip("\x00")) == 36 and guid[8] == "-"


def parse_masterkey_file(data: bytes) -> Optional[MasterKeyFile]:
    """Parse the fixed header + the embedded master-key blob of a DPAPI master-key file."""
    if not is_masterkey_file(data):
        return None
    ver, = struct.unpack_from("<L", data, 0)
    guid = data[4:76].decode("utf-16-le").rstrip("\x00")
    # header (documented field order): version(4) guid(72) unk1,unk2,unk3,policy(4x4=16)
    #                                  masterKeyLen,backupKeyLen,credHistLen,domainKeyLen (4x QWORD=32)
    _unk1, _unk2, _unk3, policy = struct.unpack_from("<4L", data, 76)
    mk_len, bk_len, ch_len, dk_len = struct.unpack_from("<4Q", data, 92)
    off = 124
    mk = data[off:off + mk_len]
    if len(mk) < 32:
        return None
    mver, salt, rounds, halg, calg = struct.unpack_from("<L16sLLL", mk, 0)
    return MasterKeyFile(guid=guid, version=ver, salt=salt, rounds=rounds, hash_alg=halg,
                         crypt_alg=calg, data=mk[32:], policy=policy)


# --------------------------------------------------------------------------- key derivation
def derive_prekey_sha1(password: str, sid: str) -> bytes:
    """Local-account user key: SHA1(UTF-16-LE password) keyed into HMAC-SHA1 over the SID (modern path)."""
    pwdhash = hashlib.sha1(password.encode("utf-16-le")).digest()
    return hmac.new(pwdhash, (sid + "\x00").encode("utf-16-le"), hashlib.sha1).digest()


def derive_prekey_ntlm(ntlm_hash: bytes, sid: str) -> bytes:
    """User key from an NTLM (MD4) hash — used when the plaintext password is unknown but the hash is on the
    case list. ``ntlm_hash`` is the 16-byte MD4 of the UTF-16-LE password."""
    return hmac.new(ntlm_hash, (sid + "\x00").encode("utf-16-le"), hashlib.sha1).digest()


def decrypt_masterkey(mkf: MasterKeyFile, prekey: bytes) -> Optional[bytes]:
    """Return the 64-byte master key if ``prekey`` (from derive_prekey_*) is correct, else None."""
    if mkf.hash_alg not in _HASH or mkf.crypt_alg not in _CIPHER_KEYLEN:
        return None
    keylen = _CIPHER_KEYLEN[mkf.crypt_alg]
    ivlen = _CIPHER_IVLEN[mkf.crypt_alg]
    derived = _pbkdf2(mkf.hash_alg, prekey, mkf.salt, mkf.rounds, keylen + ivlen)
    key, iv = derived[:keylen], derived[keylen:keylen + ivlen]
    try:
        cleartext = _cipher_decrypt(mkf.crypt_alg, key, iv, mkf.data)
    except Exception:  # noqa: BLE001 - wrong key length / libssl refusal
        return None
    digest = _HASH[mkf.hash_alg]
    dlen = digest().digest_size
    masterkey = cleartext[-64:]
    hmac_salt = cleartext[:16]
    expected = cleartext[16:16 + dlen]
    h1 = hmac.new(prekey, hmac_salt, digest).digest()
    h2 = hmac.new(h1, masterkey, digest).digest()
    return masterkey if hmac.compare_digest(h2, expected) else None


# --------------------------------------------------------------------------- blob
@dataclass
class DPAPIBlob:
    version: int
    mk_guid: str
    description: str
    crypt_alg: int
    hash_alg: int
    salt: bytes
    data: bytes
    sign: bytes
    raw: bytes

    @property
    def crypt_name(self) -> str:
        return ALGO_NAMES.get(self.crypt_alg, hex(self.crypt_alg))


def _guid_le(b: bytes) -> str:
    d1, d2, d3 = struct.unpack_from("<LHH", b, 0)
    d4 = b[8:10]
    d5 = b[10:16]
    return f"{d1:08x}-{d2:04x}-{d3:04x}-{d4.hex()}-{d5.hex()}"


def is_blob(data: bytes) -> bool:
    if len(data) < 24:
        return False
    ver, = struct.unpack_from("<L", data, 0)
    # provider GUID for DPAPI is df9d8cd0-1501-11d1-8c7a-00c04fc297eb
    return ver in (1,) and data[4:20] == bytes.fromhex("d08c9ddf0115d111" "8c7a00c04fc297eb")


def parse_blob(data: bytes) -> Optional[DPAPIBlob]:
    if not is_blob(data):
        return None
    try:
        off = 0
        version, = struct.unpack_from("<L", data, off); off += 4
        off += 16                                       # provider GUID
        off += 4                                        # master-key version
        mk_guid = _guid_le(data[off:off + 16]); off += 16
        off += 4                                        # flags
        dlen, = struct.unpack_from("<L", data, off); off += 4
        desc = data[off:off + dlen]; off += dlen
        crypt_alg, = struct.unpack_from("<L", data, off); off += 4
        off += 4                                        # crypt alg length (bits)
        salt_len, = struct.unpack_from("<L", data, off); off += 4
        salt = data[off:off + salt_len]; off += salt_len
        hmac_key_len, = struct.unpack_from("<L", data, off); off += 4
        off += hmac_key_len
        hash_alg, = struct.unpack_from("<L", data, off); off += 4
        off += 4                                        # hash alg length (bits)
        hmac2_len, = struct.unpack_from("<L", data, off); off += 4
        off += hmac2_len
        data_len, = struct.unpack_from("<L", data, off); off += 4
        enc = data[off:off + data_len]; off += data_len
        sign_len, = struct.unpack_from("<L", data, off); off += 4
        sign = data[off:off + sign_len]
    except struct.error:
        return None
    return DPAPIBlob(version=version, mk_guid=mk_guid,
                     description=desc.decode("utf-16-le", "replace").rstrip("\x00"),
                     crypt_alg=crypt_alg, hash_alg=hash_alg, salt=salt, data=enc, sign=sign, raw=data)


def _unpad(data: bytes) -> bytes:
    if not data:
        return data
    n = data[-1]
    if 1 <= n <= 16 and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return data


def decrypt_blob(blob: DPAPIBlob, masterkey: bytes, entropy: Optional[bytes] = None) -> Optional[bytes]:
    """Decrypt a DPAPI blob with the 64-byte master key. ``entropy`` is the optional application salt
    (e.g. Credential Manager uses none; some apps add their own)."""
    if blob.hash_alg not in _HASH or blob.crypt_alg not in _CIPHER_KEYLEN:
        return None
    digest = _HASH[blob.hash_alg]
    msg = blob.salt + entropy if entropy else blob.salt
    session_key = hmac.new(masterkey, msg, digest).digest()
    keylen = _CIPHER_KEYLEN[blob.crypt_alg]
    ivlen = _CIPHER_IVLEN[blob.crypt_alg]
    material = _derive_session_key(session_key, blob.hash_alg, keylen + ivlen)
    key, iv = material[:keylen], material[keylen:keylen + ivlen]
    try:
        cleartext = _cipher_decrypt(blob.crypt_alg, key, iv, blob.data)
    except Exception:  # noqa: BLE001
        return None
    return _unpad(cleartext)


__all__ = ["MasterKeyFile", "DPAPIBlob", "is_masterkey_file", "parse_masterkey_file", "derive_prekey_sha1",
           "derive_prekey_ntlm", "decrypt_masterkey", "is_blob", "parse_blob", "decrypt_blob", "ALGO_NAMES",
           "CALG_SHA1", "CALG_SHA512", "CALG_AES256", "CALG_3DES"]
