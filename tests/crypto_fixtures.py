"""Synthetic builders for the crypto-credentials tests — an INDEPENDENT encryption side.

Nothing here is production code: it exists only so the decryption in analyser.extract.parsers.windows.dpapi (and
the feature decrypt action) is exercised against DPAPI master-key files / blobs, Credential Manager files, Chromium
Login Data + Local State and macOS keychain files that the parsers did not themselves create. All values are
fictional. No real passwords or personal data.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import uuid

from cryptography.hazmat.primitives.ciphers import Cipher, modes, algorithms

from analyser.extract.parsers.windows import dpapi as D

DPAPI_PROVIDER = bytes.fromhex("d08c9ddf0115d111" "8c7a00c04fc297eb")


def _enc_cbc(alg, key, iv, data):
    if alg == D.CALG_3DES:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        a = TripleDES(key)
    else:
        a = algorithms.AES(key)
    e = Cipher(a, modes.CBC(iv)).encryptor()
    return e.update(data) + e.finalize()


def make_masterkey_file(password: str, sid: str, masterkey: bytes, hash_alg=D.CALG_SHA512,
                        crypt_alg=D.CALG_AES256, rounds=4000, guid: str | None = None) -> tuple[bytes, str]:
    guid = guid or "01234567-89ab-cdef-0123-456789abcdef"
    prekey = D.derive_prekey_sha1(password, sid)
    salt = os.urandom(16)
    keylen = D._CIPHER_KEYLEN[crypt_alg]
    ivlen = D._CIPHER_IVLEN[crypt_alg]
    derived = hashlib.pbkdf2_hmac(D._HASH[hash_alg]().name, prekey, salt, rounds, keylen + ivlen)
    key, iv = derived[:keylen], derived[keylen:keylen + ivlen]
    digest = D._HASH[hash_alg]
    hmac_salt = os.urandom(16)
    h1 = hmac.new(prekey, hmac_salt, digest).digest()
    h2 = hmac.new(h1, masterkey, digest).digest()
    cleartext = hmac_salt + h2 + masterkey          # block-aligned for SHA512 + AES/3DES
    enc = _enc_cbc(crypt_alg, key, iv, cleartext)
    mk = struct.pack("<L16sLLL", 2, salt, rounds, hash_alg, crypt_alg) + enc
    header = struct.pack("<L", 2) + guid.encode("utf-16-le").ljust(72, b"\0")
    header += struct.pack("<4L", 0, 0, 0, 0)
    header += struct.pack("<4Q", len(mk), 0, 0, 0)
    return header + mk, guid


def make_blob(masterkey: bytes, plaintext: bytes, mk_guid: str, crypt_alg=D.CALG_AES256,
              hash_alg=D.CALG_SHA512, entropy: bytes | None = None, desc: str = "test") -> bytes:
    salt = os.urandom(16)
    digest = D._HASH[hash_alg]
    msg = salt + entropy if entropy else salt
    sk = hmac.new(masterkey, msg, digest).digest()
    keylen = D._CIPHER_KEYLEN[crypt_alg]
    ivlen = D._CIPHER_IVLEN[crypt_alg]
    material = D._derive_session_key(sk, hash_alg, keylen + ivlen)
    key, iv = material[:keylen], material[keylen:keylen + ivlen]
    bs = ivlen if crypt_alg != D.CALG_3DES else 8
    pad = bs - (len(plaintext) % bs)
    pt = plaintext + bytes([pad]) * pad
    enc = _enc_cbc(crypt_alg, key, iv, pt)
    descb = desc.encode("utf-16-le") + b"\0\0"
    blob = struct.pack("<L", 1) + DPAPI_PROVIDER + struct.pack("<L", 2) + uuid.UUID(mk_guid).bytes_le
    blob += struct.pack("<L", 0)
    blob += struct.pack("<L", len(descb)) + descb
    blob += struct.pack("<L", crypt_alg) + struct.pack("<L", keylen * 8)
    blob += struct.pack("<L", len(salt)) + salt
    blob += struct.pack("<L", 0)
    blob += struct.pack("<L", hash_alg) + struct.pack("<L", digest().digest_size * 8)
    blob += struct.pack("<L", 0)
    blob += struct.pack("<L", len(enc)) + enc
    blob += struct.pack("<L", 0)
    return blob


def make_credential_struct(target: str, username: str, secret: str, cred_type: int = 1,
                           last_written_ft: int = 133000000000000000) -> bytes:
    """A minimal serialized CREDENTIAL the parser's decrypt_credential_struct can read."""
    out = struct.pack("<LL", 0, cred_type) + struct.pack("<Q", last_written_ft)
    out += struct.pack("<L", 0)        # filler -> persist begins at offset 0x14
    out += struct.pack("<LL", 1, 0)    # persist, attr_count
    out += b"\x00" * 8                  # reserved area (parser skips 8 bytes before the counted strings)
    for s in (target, "", "", username, secret):
        b = (s + "\x00").encode("utf-16-le") if s else b""
        out += struct.pack("<L", len(b)) + b
    return out


def make_credential_file(masterkey: bytes, mk_guid: str, target: str, username: str, secret: str) -> bytes:
    cleartext = make_credential_struct(target, username, secret)
    blob = make_blob(masterkey, cleartext, mk_guid, desc="Local Credential Data")
    return struct.pack("<LL", 0, len(blob)) + blob


def make_wifi_profile(ssid: str, auth: str = "WPA2PSK", protected: bool = True, key_hex: str = "0100ABCDEF") -> bytes:
    return (f'<?xml version="1.0"?>\n<WLANProfile xmlns="http://x">\n<name>{ssid}</name>\n'
            f'<SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>\n<MSM><security>'
            f'<authEncryption><authentication>{auth}</authentication><encryption>AES</encryption></authEncryption>'
            f'<sharedKey><keyType>passPhrase</keyType><protected>{"true" if protected else "false"}</protected>'
            f'<keyMaterial>{key_hex}</keyMaterial></sharedKey></security></MSM></WLANProfile>').encode()


def make_local_state(masterkey_blob: bytes) -> bytes:
    return json.dumps({"os_crypt": {"encrypted_key": base64.b64encode(b"DPAPI" + masterkey_blob).decode()}}).encode()


def make_local_state_v20() -> bytes:
    return json.dumps({"os_crypt": {"encrypted_key": base64.b64encode(b"APPB" + os.urandom(40)).decode(),
                                    "app_bound_encrypted_key": "x"}}).encode()


def make_keychain(records: list[dict]) -> bytes:
    """Build a minimal 'kych' file with one generic-password table; each record carries its strings + a date."""
    def be(n):
        return struct.pack(">I", n)
    recs = []
    for r in records:
        parts = [r.get("service", ""), r.get("account", ""), r.get("label", ""), r.get("date", "20230101000000Z")]
        body = b"".join((p + "\x00").encode("ascii", "replace") for p in parts if p is not None)
        recs.append(be(4 + len(body)) + body)
    ptr_base = 0x1C
    ptr_array = b""
    rec_blob = b""
    off = ptr_base + 4 * len(recs)
    for rr in recs:
        ptr_array += be(off)
        rec_blob += rr
        off += len(rr)
    table_body = (be(0x80000000) + be(len(recs)) + be(len(recs)) + be(0) + be(0) + be(len(recs))
                  + ptr_array + rec_blob)
    table = be(4 + len(table_body)) + table_body
    schema = be(0) + be(1) + be(12)
    header = b"kych" + be(0x10000) + be(0x14) + be(0x14) + be(0)
    return header + schema + table


def make_recovery_key_txt(key_id: str, key: str) -> bytes:
    return (f"BitLocker Drive Encryption recovery key\n\n"
            f"Identifier: {{{key_id}}}\n\nRecovery Key:\n\n{key}\n").encode()
