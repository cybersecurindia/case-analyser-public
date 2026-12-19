"""DPAPI master-key / blob decryption (analyser/extract/parsers/windows/dpapi.py).

The encryption side lives in tests/crypto_fixtures.py (independent of the parser), so the decryption here runs
against material it did not create. Synthetic / fictional values only.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_fixtures as F  # noqa: E402

from analyser.extract.parsers.windows import dpapi as D  # noqa: E402

SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
PW = "C0rrectH0rse!"


@pytest.mark.parametrize("hash_alg,crypt_alg", [(D.CALG_SHA512, D.CALG_AES256), (D.CALG_SHA512, D.CALG_3DES)])
def test_masterkey_roundtrip(hash_alg, crypt_alg):
    mkey = os.urandom(64)
    data, guid = F.make_masterkey_file(PW, SID, mkey, hash_alg, crypt_alg)
    assert D.is_masterkey_file(data)
    mkf = D.parse_masterkey_file(data)
    assert mkf.guid == guid
    assert mkf.hash_alg == hash_alg and mkf.crypt_alg == crypt_alg
    prekey = D.derive_prekey_sha1(PW, SID)
    assert D.decrypt_masterkey(mkf, prekey) == mkey


def test_wrong_password_returns_none():
    mkey = os.urandom(64)
    data, _ = F.make_masterkey_file(PW, SID, mkey)
    mkf = D.parse_masterkey_file(data)
    assert D.decrypt_masterkey(mkf, D.derive_prekey_sha1("wrong-password", SID)) is None
    assert D.decrypt_masterkey(mkf, D.derive_prekey_sha1(PW, "S-1-5-21-9-9-9-9")) is None


@pytest.mark.parametrize("hash_alg,crypt_alg", [(D.CALG_SHA512, D.CALG_AES256), (D.CALG_SHA512, D.CALG_3DES)])
def test_blob_roundtrip(hash_alg, crypt_alg):
    mkey = os.urandom(64)
    _, guid = F.make_masterkey_file(PW, SID, mkey, hash_alg, crypt_alg)
    blob_bytes = F.make_blob(mkey, b"the-secret-value", guid, crypt_alg, hash_alg)
    assert D.is_blob(blob_bytes)
    blob = D.parse_blob(blob_bytes)
    assert blob.mk_guid == guid
    assert D.decrypt_blob(blob, mkey) == b"the-secret-value"


def test_blob_with_entropy():
    mkey = os.urandom(64)
    _, guid = F.make_masterkey_file(PW, SID, mkey)
    b = F.make_blob(mkey, b"entropy-bound", guid, entropy=b"app-salt")
    blob = D.parse_blob(b)
    assert D.decrypt_blob(blob, mkey, entropy=b"app-salt") == b"entropy-bound"
    assert D.decrypt_blob(blob, mkey) != b"entropy-bound"       # wrong/absent entropy does not yield the plaintext


def test_blob_wrong_masterkey():
    _, guid = F.make_masterkey_file(PW, SID, os.urandom(64))
    b = F.make_blob(os.urandom(64), b"x", guid)
    blob = D.parse_blob(b)
    out = D.decrypt_blob(blob, os.urandom(64))
    assert out != b"x"
