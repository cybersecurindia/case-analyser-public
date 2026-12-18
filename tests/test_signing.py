"""Digital signatures (analyser/features/signing.py, signing_core.py): PAdES PDF signing, detached CMS signatures of
export files and the case hash manifest, verification against imported trust anchors, tamper detection, PKCS#11
token signing via SoftHSM (skipped when SoftHSM is not installed), PFX fallback. Synthetic test CA only."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("pyhanko")

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import pkcs12  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from analyser.api.app import create_app  # noqa: E402
from analyser.core import audit_chain as AC  # noqa: E402
from analyser.core.case import Case  # noqa: E402
from analyser.features import signing_core as SC  # noqa: E402
from analyser.ingest import add_evidence, run_job  # noqa: E402

H = {"X-Examiner": "SI Test Examiner"}
PIN = "123456"
SOFTHSM_PATHS = ["/usr/lib/softhsm/libsofthsm2.so", "/usr/lib/x86_64-linux-gnu/softhsm/libsofthsm2.so",
                 "/usr/local/lib/softhsm/libsofthsm2.so"]


# ------------------------------------------------------------------------------------------------ test PKI
def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"), x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_pki(days=30):
    """Synthetic root CA -> intermediate CA -> examiner signing certificate (nonRepudiation + digitalSignature)."""
    now = dt.datetime.now(dt.timezone.utc)

    def cert(subject, issuer, pub, key, ca, serial, ku):
        b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub).serial_number(serial)
             .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True).add_extension(ku, True))
        return b.sign(key, hashes.SHA256())
    ca_ku = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
    ee_ku = x509.KeyUsage(True, True, False, False, False, False, False, False, False)
    rk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    root = cert(_name("Synthetic Test Root CA"), _name("Synthetic Test Root CA"), rk.public_key(), rk, True, 1, ca_ku)
    ik = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    inter = cert(_name("Synthetic Test Sub CA"), root.subject, ik.public_key(), rk, True, 2, ca_ku)
    ek = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ee = cert(_name("SI Test Examiner"), inter.subject, ek.public_key(), ik, False, 3, ee_ku)
    return {"root": root, "inter": inter, "ee": ee, "ee_key": ek}


def pem(c) -> bytes:
    return c.public_bytes(serialization.Encoding.PEM)


def write_pfx(pki, path, password=PIN):
    data = pkcs12.serialize_key_and_certificates(b"examiner", pki["ee_key"], pki["ee"], [pki["inter"]],
                                                 serialization.BestAvailableEncryption(password.encode()))
    with open(path, "wb") as f:
        f.write(data)
    return path


def softhsm_module():
    for p in SOFTHSM_PATHS:
        if os.path.isfile(p) and shutil.which("softhsm2-util"):
            return p
    return None


def setup_softhsm(pki, base, label="TESTDSC"):
    """A SoftHSM token holding the examiner key + certificate (like a DSC token). Returns the module path."""
    mod = softhsm_module()
    if not mod:
        pytest.skip("SoftHSM 2 not installed")
    pytest.importorskip("pkcs11")
    import pkcs11
    from pkcs11 import Attribute, KeyType, ObjectClass
    from pkcs11.util.x509 import decode_x509_certificate
    conf = os.environ.get("SOFTHSM2_CONF")
    if not conf or not os.path.isfile(conf):
        tok = os.path.join(base, "tokens")
        os.makedirs(tok, exist_ok=True)
        conf = os.path.join(base, "softhsm2.conf")
        with open(conf, "w") as f:
            f.write(f"directories.tokendir = {tok}\nobjectstore.backend = file\nlog.level = ERROR\n")
        os.environ["SOFTHSM2_CONF"] = conf
    subprocess.run(["softhsm2-util", "--init-token", "--free", "--label", label, "--pin", PIN, "--so-pin", "87654321"],
                   check=True, capture_output=True)
    lib = pkcs11.lib(mod)
    try:
        lib.reinitialize()
    except Exception:  # noqa: BLE001
        pass
    token = lib.get_token(token_label=label)
    pn = pki["ee_key"].private_numbers()

    def b(n, size):
        return n.to_bytes(size, "big")
    with token.open(rw=True, user_pin=PIN) as s:
        s.create_object({Attribute.CLASS: ObjectClass.PRIVATE_KEY, Attribute.KEY_TYPE: KeyType.RSA, Attribute.ID: b"\x01",
                         Attribute.LABEL: "sign", Attribute.TOKEN: True, Attribute.PRIVATE: True, Attribute.SIGN: True,
                         Attribute.SENSITIVE: True, Attribute.MODULUS: b(pn.public_numbers.n, 256),
                         Attribute.PUBLIC_EXPONENT: b(pn.public_numbers.e, 3), Attribute.PRIVATE_EXPONENT: b(pn.d, 256),
                         Attribute.PRIME_1: b(pn.p, 128), Attribute.PRIME_2: b(pn.q, 128),
                         Attribute.EXPONENT_1: b(pn.dmp1, 128), Attribute.EXPONENT_2: b(pn.dmq1, 128),
                         Attribute.COEFFICIENT: b(pn.iqmp, 128)})
        for cid, c in ((b"\x01", pki["ee"]), (b"\x02", pki["inter"])):
            t = decode_x509_certificate(c.public_bytes(serialization.Encoding.DER))
            t.update({Attribute.ID: cid, Attribute.LABEL: "sign" if cid == b"\x01" else "ca", Attribute.TOKEN: True})
            s.create_object(t)
    return mod


# ------------------------------------------------------------------------------------------------ fixtures
def small_case(tmp_path, name="Signing Case"):
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "ledger.txt").write_text("Payment to account 1234 approved on 12 March", encoding="utf-8")
    (ev / "note.txt").write_text("Meeting at the warehouse", encoding="utf-8")
    c = Case.create(str(tmp_path / "ws"), name, examiner="SI Test Examiner")
    c.set_info("case_number", "FIR 1/2026")
    c.db.commit()
    _ev, job = add_evidence(c, str(ev), "Synthetic laptop", "Accused 1", {"workers": 0, "ocr": False}, "SI Test")
    path, cid = c.path, c.id
    c.close()
    run_job(path, job)
    return path, cid


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    path, cid = small_case(tmp_path)
    pki = make_pki()
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        yield cl, cid, path, pki, tmp_path


def _pdf(path, text="Synthetic report"):
    from reportlab.pdfgen import canvas
    os.makedirs(os.path.join(path, "exports"), exist_ok=True)
    b = io.BytesIO()
    c = canvas.Canvas(b, invariant=1)
    c.drawString(100, 700, text)
    c.save()
    with open(os.path.join(path, "exports", "report-1-synthetic.pdf"), "wb") as f:
        f.write(b.getvalue())
    return "report-1-synthetic.pdf"


def _import_root(cl, pki):
    r = cl.post("/api/signing/trust", files={"file": ("root.cer", pem(pki["root"]))}, data={"kind": "anchors"})
    assert r.status_code == 200, r.text
    r = cl.post("/api/signing/trust", files={"file": ("sub.cer", pem(pki["inter"]))}, data={"kind": "intermediates"})
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------------------------------------ tests
def test_status_and_config(env):
    cl, *_ = env
    st = cl.get("/api/signing/status").json()
    assert st["libraries"]["can_sign"] and st["config"]["tsa_enabled"] is False
    vendors = [m["vendor"] for m in st["known_modules"]]
    assert any("ePass2003" in v for v in vendors) and any("PROXKey" in v for v in vendors) \
        and any("mToken" in v for v in vendors)
    cfg = cl.put("/api/signing/config", json={"tsa_url": "ftp://x"})
    assert cfg.status_code == 400
    cfg = cl.put("/api/signing/config", json={"reason": "Court submission", "location": "Cyber Lab"}).json()
    assert cfg["reason"] == "Court submission"
    # time stamp requested while TSA is off -> refused (offline by default)
    r = cl.post("/api/cases/x/signing/sign", json={"file": "a.pdf", "timestamp": True, "signer": {"kind": "pfx"}})
    assert r.status_code in (400, 404)


def test_pfx_pades_sign_verify_and_tamper(env):
    cl, cid, path, pki, tmp = env
    pfx = write_pfx(pki, str(tmp / "examiner.pfx"))
    name = _pdf(path)
    orig = open(os.path.join(path, "exports", name), "rb").read()
    bad = cl.post(f"/api/cases/{cid}/signing/sign", json={"file": name, "mode": "pades", "pin": "wrong",
                                                          "signer": {"kind": "pfx", "path": pfx}}, headers=H)
    assert bad.status_code == 422
    r = cl.post(f"/api/cases/{cid}/signing/sign", json={"file": name, "mode": "pades", "pin": PIN, "reason": "Test",
                                                        "signer": {"kind": "pfx", "path": pfx}}, headers=H)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["level"] == "PAdES-B-B" and res["output_file"] == "report-1-synthetic.signed.pdf"
    assert res["signer"]["subject_cn"] == "SI Test Examiner"
    signed = open(os.path.join(path, "exports", res["output_file"]), "rb").read()
    assert signed.startswith(orig), "incremental update keeps the original bytes"
    assert open(os.path.join(path, "exports", name), "rb").read() == orig, "source never modified"
    # no trust anchor yet -> valid but untrusted
    v = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": res["output_file"]}).json()
    assert v["overall"] == "valid_untrusted" and v["signatures"][0]["intact"]
    assert any("trust anchor" in n for n in v["signatures"][0]["notes"])
    _import_root(cl, pki)
    assert len(cl.get("/api/signing/trust").json()["items"]) == 2
    v = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": res["output_file"]}).json()
    assert v["overall"] == "valid", v
    sig = v["signatures"][0]
    assert sig["covers_whole_file"] and sig["signer"]["subject_cn"] == "SI Test Examiner"
    assert [c["subject_cn"] for c in sig["chain"]][:1] == ["Synthetic Test Root CA"] or len(sig["chain"]) >= 2
    assert any("Revocation" in n for n in sig["notes"])
    # tamper: flip a byte inside the signed range -> invalid
    b = bytearray(signed)
    i = b.find(b"Synthetic report")
    b[i] ^= 0x01
    v = cl.post("/api/signing/verify", files={"file": ("x.pdf", bytes(b))}).json()
    assert v["overall"] == "invalid" and v["signatures"][0]["verdict"] == "invalid", v
    # unsigned PDF
    v = cl.post("/api/signing/verify", files={"file": ("x.pdf", orig)}).json()
    assert v["overall"] == "unsigned"
    con = sqlite3.connect(os.path.join(path, "case.db"))
    rec = con.execute("SELECT kind, level, source_sha256, output_sha256, cert_sha256 FROM sign_records").fetchall()
    assert rec[0][0] == "pades" and rec[0][2] == hashlib.sha256(orig).hexdigest()
    det = json.loads(con.execute("SELECT detail FROM audit WHERE action='signing.sign'").fetchone()[0])
    assert det["output_sha256"] == hashlib.sha256(signed).hexdigest() and PIN not in json.dumps(det)
    assert AC.verify(con)["status"] == "ok"
    con.close()


def test_detached_and_case_manifest(env):
    cl, cid, path, pki, tmp = env
    pfx = write_pfx(pki, str(tmp / "examiner.pfx"))
    _pdf(path)
    with open(os.path.join(path, "exports", "hashes.csv"), "wb") as f:
        f.write(b"vpath,sha256\nledger.txt,abc\n")
    r = cl.post(f"/api/cases/{cid}/signing/sign", json={"file": "hashes.csv", "mode": "cms", "pin": PIN,
                                                        "signer": {"kind": "pfx", "path": pfx}}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["output_file"] == "hashes.csv.p7s" and r.json()["level"] == "CAdES-B-B"
    assert cl.post(f"/api/cases/{cid}/signing/sign", json={"file": "hashes.csv", "mode": "pades", "pin": PIN,
                                                           "signer": {"kind": "pfx", "path": pfx}}).status_code == 400
    assert cl.post(f"/api/cases/{cid}/signing/sign", json={"file": "../case.db", "mode": "cms", "pin": PIN,
                                                           "signer": {"kind": "pfx", "path": pfx}}).status_code == 400
    _import_root(cl, pki)
    v = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": "hashes.csv"}).json()
    assert v["overall"] == "valid" and v["signature_file"] == "hashes.csv.p7s"
    # tampered data
    with open(os.path.join(path, "exports", "hashes.csv"), "ab") as f:
        f.write(b"x")
    v = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": "hashes.csv"}).json()
    assert v["overall"] == "invalid" and not v["signatures"][0]["intact"]
    # case hash manifest
    m = cl.post(f"/api/cases/{cid}/signing/manifest", json={"pin": PIN, "signer": {"kind": "pfx", "path": pfx}},
                headers=H)
    assert m.status_code == 200, m.text
    m = m.json()
    data = open(os.path.join(path, "exports", m["manifest_file"]), "rb").read()
    man = json.loads(data)
    assert man["manifest"] == "case-analyser/case-hash-manifest/v1" and man["evidence"][0]["manifest_sha256"]
    assert any(e["file"] == "report-1-synthetic.pdf" for e in man["exports"]) and man["audit_chain"]["head_hash"]
    v = cl.post("/api/signing/verify", files={"file": ("m.json", data),
                                              "signature": ("m.p7s", open(os.path.join(path, "exports",
                                                                                       m["signature_file"]), "rb").read())}
                ).json()
    assert v["overall"] == "valid"
    files = cl.get(f"/api/cases/{cid}/signing/files").json()
    assert {r["purpose"] for r in files["records"]} == {"file", "case_manifest"}


def test_trust_store_formats(tmp_path):
    pki = make_pki()
    st = SC.TrustStore(str(tmp_path / "t"))
    from cryptography.hazmat.primitives.serialization import pkcs7
    p7b = pkcs7.serialize_certificates([pki["root"], pki["inter"]], serialization.Encoding.DER)
    added = st.add(p7b, "anchors")
    assert len(added) == 2
    st.add(pki["root"].public_bytes(serialization.Encoding.DER), "anchors")      # DER, duplicate -> no new file
    assert len(st.list()) == 2
    assert st.remove(added[0]["sha256"]) and len(st.list()) == 1
    with pytest.raises(SC.SigningError):
        st.add(b"not a certificate", "anchors")


def test_pkcs11_token_softhsm(env):
    cl, cid, path, pki, tmp = env
    mod = setup_softhsm(pki, str(tmp / "hsm"))
    cl.put("/api/signing/config", json={"pkcs11_module": mod})
    toks = cl.post("/api/signing/tokens", json={}).json()["tokens"]
    tok = next(t for t in toks if t["label"] == "TESTDSC")
    assert tok["certificates"] and tok["certificates"][0]["subject_cn"] == "SI Test Examiner"
    assert all(not c["is_ca"] for c in tok["certificates"])
    name = _pdf(path)
    bad = cl.post(f"/api/cases/{cid}/signing/sign", json={"file": name, "mode": "pades", "pin": "000000",
                                                          "signer": {"kind": "pkcs11", "token_label": "TESTDSC"}})
    assert bad.status_code == 422 and "PIN" in bad.json()["detail"]
    r = cl.post(f"/api/cases/{cid}/signing/sign", json={"file": name, "mode": "pades", "pin": PIN,
                                                        "signer": {"kind": "pkcs11", "token_label": "TESTDSC",
                                                                   "cert_id": tok["certificates"][0]["cert_id"]}},
                headers=H)
    assert r.status_code == 200, r.text
    _import_root(cl, pki)
    v = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": r.json()["output_file"]}).json()
    assert v["overall"] == "valid"
    con = sqlite3.connect(os.path.join(path, "case.db"))
    assert con.execute("SELECT source_kind, token FROM sign_records").fetchone() == ("pkcs11", "TESTDSC / "
                                                                                  + os.path.basename(mod))
    con.close()


def test_read_only_case_can_verify(env):
    from analyser import edition
    assert edition.refusal("POST", "/api/cases/abc/signing/verify", lambda c: True) is None
    assert edition.refusal("POST", "/api/cases/abc/signing/sign", lambda c: True) == edition.READ_ONLY_MESSAGE
