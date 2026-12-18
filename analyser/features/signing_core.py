"""Digital-signature engine for the court workflow (analyser/features/signing.py, qa_review.py).

Everything cryptographic is delegated to permissively licensed libraries:

* pyHanko (MIT) + pyhanko-certvalidator (MIT) + asn1crypto (MIT): PAdES PDF signatures, detached CMS/CAdES
  signatures, RFC 3161 time stamps, signature and chain validation;
* python-pkcs11 (MIT): the PKCS#11 bridge to USB crypto tokens (Indian Class 3 DSC tokens: ePass2003, PROXKey,
  mToken and others). PyKCS11 is GPL and must NOT be used;
* cryptography (Apache-2.0/BSD): certificate parsing for the trust store.

Signer sources (``spec``):
  {"kind": "pkcs11", "module": "<path to the vendor PKCS#11 DLL/.so>", "token_label"?: str, "slot"?: int,
   "cert_id"?: "<hex CKA_ID>", "cert_label"?: str}
  {"kind": "pfx", "path": "<path to .pfx/.p12>"}       software key - for testing / training only
The PIN (token user PIN or PFX password) is passed per operation and is never stored, logged or audited.

Levels: PAdES-B-B (no time stamp) or PAdES-B-T (RFC 3161 time stamp from a configured TSA); detached CMS
signatures are CAdES-B-B / B-T (signingCertificateV2 attribute). Time stamping needs network access to the TSA and
is off by default (the tool works offline).

Validation is offline: no OCSP/CRL fetching (revocation 'soft-fail' - revocation status is NOT checked and every
result says so). Trust is decided only against trust anchors the user imported (e.g. the CCA India root
certificates downloaded by the user from the Controller of Certifying Authorities); none are shipped.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as _dt
import hashlib
import io
import json
import os
import re
import threading
import warnings

PIN_MAX = 128
_LOCK = threading.RLock()      # PKCS#11 libraries are process-global; serialise token access

# Common install locations of the vendors' PKCS#11 modules. Paths differ by driver version - the Settings page shows
# which of them exist on this computer, and any other path can be entered. VERIFY on the target PC.
KNOWN_MODULES: list[dict] = [
    {"vendor": "ePass2003 (Feitian)", "paths": [r"C:\Windows\System32\eps2003csp11.dll",
                                                r"C:\Windows\SysWOW64\eps2003csp11.dll",
                                                "/usr/lib/libcastle.so.1.0.0"]},
    {"vendor": "PROXKey (Watchdata)", "paths": [r"C:\Windows\System32\Watchdata\PROXKey CSP India V2.0\wdpkcs.dll",
                                                r"C:\Windows\System32\Watchdata\PROXKey CSP India V3.0\wdpkcs.dll",
                                                r"C:\Windows\System32\wdpkcs.dll",
                                                "/usr/lib/WatchData/ProxKey/lib/libwdpkcs_SignatureP11.so"]},
    {"vendor": "mToken (Longmai CryptoID)", "paths": [r"C:\Windows\System32\CryptoIDA_pkcs11.dll",
                                                      r"C:\Windows\SysWOW64\CryptoIDA_pkcs11.dll",
                                                      "/opt/CryptoIDATools/bin/lib/libcryptoid_pkcs11.so"]},
    {"vendor": "SafeNet / Thales eToken", "paths": [r"C:\Windows\System32\eTPKCS11.dll",
                                                    "/usr/lib/libeTPkcs11.so"]},
    {"vendor": "SoftHSM 2 (testing only)", "paths": [r"C:\SoftHSM2\lib\softhsm2-x64.dll",
                                                     "/usr/lib/softhsm/libsofthsm2.so",
                                                     "/usr/lib/x86_64-linux-gnu/softhsm/libsofthsm2.so",
                                                     "/usr/local/lib/softhsm/libsofthsm2.so"]},
]

REVOCATION_NOTE = ("Revocation status (CRL/OCSP) was not checked: validation runs offline. Check the certificate's "
                   "revocation status with the issuing Certifying Authority if it matters.")
NO_ANCHOR_NOTE = ("No trust anchor is imported, so the certificate chain cannot be checked. Import the root "
                  "certificate(s) of the issuing authority (e.g. the CCA India root) under Signing \u203a Trust anchors.")


class SigningError(Exception):
    """User-facing error (bad PIN, missing token, no pyHanko ...)."""


# ============================================================================ availability
def _quiet():
    warnings.filterwarnings("ignore", message=".*DSA.*", category=Warning)


def available() -> dict:
    out = {"pyhanko": None, "pkcs11": None, "certvalidator": None}
    with warnings.catch_warnings():
        _quiet()
        try:
            import pyhanko
            out["pyhanko"] = getattr(pyhanko, "__version__", "installed")
        except Exception:  # noqa: BLE001
            pass
        try:
            import pyhanko_certvalidator  # noqa: F401
            from importlib.metadata import version
            out["certvalidator"] = version("pyhanko-certvalidator")
        except Exception:  # noqa: BLE001
            pass
        try:
            import pkcs11  # noqa: F401
            from importlib.metadata import version
            out["pkcs11"] = version("python-pkcs11")
        except Exception:  # noqa: BLE001
            pass
    out["can_sign"] = bool(out["pyhanko"])
    out["can_use_tokens"] = bool(out["pyhanko"] and out["pkcs11"])
    return out


def _need_pyhanko():
    if not available()["pyhanko"]:
        raise SigningError("Digital signing needs the pyHanko library (MIT licence), which is not installed.")


def known_modules() -> list[dict]:
    out = []
    for m in KNOWN_MODULES:
        out.append({"vendor": m["vendor"], "paths": [{"path": p, "exists": os.path.isfile(p)} for p in m["paths"]]})
    return out


# ============================================================================ certificates
def _cert_from_der(der: bytes):
    from cryptography import x509
    return x509.load_der_x509_certificate(der)


def _name(n) -> str:
    try:
        return n.rfc4514_string()
    except Exception:  # noqa: BLE001
        return str(n)


def _cn(n) -> str | None:
    from cryptography.x509.oid import NameOID
    try:
        v = n.get_attributes_for_oid(NameOID.COMMON_NAME)
        return v[0].value if v else None
    except Exception:  # noqa: BLE001
        return None


def cert_info(der: bytes) -> dict:
    """Display facts of an X.509 certificate (DER)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    c = _cert_from_der(der)
    ku, eku, ca = [], [], False
    try:
        k = c.extensions.get_extension_for_class(x509.KeyUsage).value
        for attr in ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                     "key_agreement", "key_cert_sign", "crl_sign"):
            if getattr(k, attr):
                ku.append("non_repudiation" if attr == "content_commitment" else attr)
    except x509.ExtensionNotFound:
        pass
    except Exception:  # noqa: BLE001
        pass
    try:
        eku = [o.dotted_string for o in c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value]
    except Exception:  # noqa: BLE001
        pass
    try:
        ca = bool(c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except Exception:  # noqa: BLE001
        pass
    nb = c.not_valid_before_utc
    na = c.not_valid_after_utc
    return {"subject": _name(c.subject), "subject_cn": _cn(c.subject), "issuer": _name(c.issuer),
            "issuer_cn": _cn(c.issuer), "serial": format(c.serial_number, "X"),
            "not_before": nb.isoformat(), "not_after": na.isoformat(),
            "expired": na < _dt.datetime.now(_dt.timezone.utc),
            "sha256": hashlib.sha256(c.public_bytes(serialization.Encoding.DER)).hexdigest(),
            "key_usage": ku, "extended_key_usage": eku, "is_ca": ca, "self_signed": c.subject == c.issuer,
            "signing_capable": ("non_repudiation" in ku or "digital_signature" in ku) or not ku}


def parse_cert_bundle(data: bytes) -> list[bytes]:
    """DER certificates from PEM (one or many), DER, or PKCS#7 (.p7b/.p7c) bundles."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs7
    out: list[bytes] = []
    if b"-----BEGIN" in data:
        if b"BEGIN PKCS7" in data:
            certs = pkcs7.load_pem_pkcs7_certificates(data)
        else:
            certs = x509.load_pem_x509_certificates(data)
        out = [c.public_bytes(serialization.Encoding.DER) for c in certs]
    else:
        try:
            out = [x509.load_der_x509_certificate(data).public_bytes(serialization.Encoding.DER)]
        except ValueError:
            try:
                out = [c.public_bytes(serialization.Encoding.DER) for c in pkcs7.load_der_pkcs7_certificates(data)]
            except ValueError:
                out = []
    if not out:
        raise SigningError("No X.509 certificate found (accepted: .cer/.crt/.pem/.der/.p7b)")
    return out


# ============================================================================ trust store
class TrustStore:
    """Trust anchors and intermediate CA certificates imported by the user: <dir>/{anchors,intermediates}/<sha>.cer"""

    KINDS = ("anchors", "intermediates")

    def __init__(self, root: str):
        self.root = root

    def _dir(self, kind: str) -> str:
        if kind not in self.KINDS:
            raise SigningError("kind must be 'anchors' or 'intermediates'")
        d = os.path.join(self.root, kind)
        os.makedirs(d, exist_ok=True)
        return d

    def add(self, data: bytes, kind: str = "anchors") -> list[dict]:
        added = []
        d = self._dir(kind)
        for der in parse_cert_bundle(data):
            info = cert_info(der)
            p = os.path.join(d, info["sha256"] + ".cer")
            if not os.path.exists(p):
                with open(p + ".tmp", "wb") as f:
                    f.write(der)
                os.replace(p + ".tmp", p)
            added.append({**info, "kind": kind})
        return added

    def list(self) -> list[dict]:
        out = []
        for kind in self.KINDS:
            d = os.path.join(self.root, kind)
            if not os.path.isdir(d):
                continue
            for n in sorted(os.listdir(d)):
                if not n.endswith(".cer"):
                    continue
                try:
                    with open(os.path.join(d, n), "rb") as f:
                        out.append({**cert_info(f.read()), "kind": kind})
                except Exception:  # noqa: BLE001
                    continue
        out.sort(key=lambda x: (x["kind"], (x["subject_cn"] or x["subject"]).lower()))
        return out

    def remove(self, sha256: str) -> bool:
        if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            return False
        gone = False
        for kind in self.KINDS:
            p = os.path.join(self.root, kind, sha256 + ".cer")
            if os.path.isfile(p):
                os.remove(p)
                gone = True
        return gone

    def ders(self, kind: str) -> list[bytes]:
        d = os.path.join(self.root, kind)
        out = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d)):
                if n.endswith(".cer"):
                    with open(os.path.join(d, n), "rb") as f:
                        out.append(f.read())
        return out

    def validation_context(self):
        from asn1crypto import x509 as ax
        from pyhanko_certvalidator import ValidationContext
        roots = [ax.Certificate.load(d) for d in self.ders("anchors")]
        inter = [ax.Certificate.load(d) for d in self.ders("intermediates")]
        return ValidationContext(trust_roots=roots, other_certs=inter, allow_fetching=False,
                                 revocation_mode="soft-fail"), len(roots)


# ============================================================================ tokens
def _pkcs11_lib(module: str):
    if not module:
        raise SigningError("No PKCS#11 module configured. Choose your token's driver under Signing \u203a Settings.")
    if not os.path.isfile(module):
        raise SigningError(f"PKCS#11 module not found: {module}. Install the token driver or correct the path.")
    try:
        import pkcs11
    except ImportError:
        raise SigningError("USB token signing needs the python-pkcs11 library (MIT licence), which is not installed.")
    try:
        return pkcs11.lib(module)
    except Exception as e:  # noqa: BLE001
        raise SigningError(f"Could not load the PKCS#11 module {os.path.basename(module)}: {type(e).__name__}: {e}")


def list_tokens(module: str) -> list[dict]:
    """Tokens present + their certificates (read without login: certificates are public objects)."""
    import pkcs11
    from pkcs11 import Attribute, ObjectClass
    with _LOCK:
        lib = _pkcs11_lib(module)
        out = []
        for slot in lib.get_slots(token_present=True):
            try:
                tok = slot.get_token()
            except Exception:  # noqa: BLE001
                continue
            t = {"slot": slot.slot_id, "label": (tok.label or "").strip(), "manufacturer": (tok.manufacturer_id or "").strip(),
                 "model": (tok.model or "").strip(), "serial": (tok.serial or b"").decode("ascii", "replace").strip()
                 if isinstance(tok.serial, bytes) else str(tok.serial or "").strip(),
                 "protected_auth": bool(tok.flags & pkcs11.TokenFlag.PROTECTED_AUTHENTICATION_PATH), "certificates": []}
            try:
                with tok.open() as s:
                    for obj in s.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
                        try:
                            der = bytes(obj[Attribute.VALUE])
                            cid = bytes(obj[Attribute.ID] or b"").hex()
                            label = obj[Attribute.LABEL]
                        except Exception:  # noqa: BLE001
                            continue
                        try:
                            info = cert_info(der)
                        except Exception:  # noqa: BLE001
                            continue
                        if info["is_ca"]:
                            continue
                        t["certificates"].append({"cert_id": cid, "cert_label": label, **info})
            except Exception as e:  # noqa: BLE001
                t["error"] = f"{type(e).__name__}: {e}"
            t["certificates"].sort(key=lambda c: (not c["signing_capable"], c["expired"], c["subject"]))
            out.append(t)
        return out


def _check_pin(pin):
    if pin is not None and (not isinstance(pin, str) or len(pin) > PIN_MAX):
        raise SigningError("Invalid PIN")


@contextlib.contextmanager
def open_signer(spec: dict, pin: str | None):
    """Yields a pyHanko Signer for the spec. The PIN is used once and dropped."""
    _need_pyhanko()
    _check_pin(pin)
    kind = (spec or {}).get("kind")
    with warnings.catch_warnings():
        _quiet()
        from pyhanko.sign import signers
        if kind == "pfx":
            path = spec.get("path") or ""
            if not os.path.isfile(path):
                raise SigningError(f"Certificate file not found: {path}")
            s = signers.SimpleSigner.load_pkcs12(path, passphrase=(pin or "").encode("utf-8") or None)
            if s is None:
                raise SigningError("Could not open the .pfx/.p12 file (wrong password or unsupported file)")
            yield s
            return
        if kind != "pkcs11":
            raise SigningError("signer.kind must be 'pkcs11' (USB token) or 'pfx' (software certificate, testing)")
        import pkcs11
        from pyhanko.config.pkcs11 import TokenCriteria
        from pyhanko.sign.pkcs11 import PKCS11Signer, open_pkcs11_session
        with _LOCK:
            lib_path = spec.get("module") or ""
            _pkcs11_lib(lib_path)
            crit = TokenCriteria(label=spec["token_label"]) if spec.get("token_label") else None
            slot = spec.get("slot")
            user_pin = pin
            if spec.get("protected_auth") and not pin:
                from pyhanko.sign.pkcs11 import PROTECTED_AUTH
                user_pin = PROTECTED_AUTH
            if user_pin in (None, ""):
                raise SigningError("Enter the token PIN")
            try:
                sess = open_pkcs11_session(lib_path, slot_no=int(slot) if slot is not None and crit is None else None,
                                           token_criteria=crit, user_pin=user_pin)
            except pkcs11.exceptions.PinIncorrect:
                raise SigningError("Incorrect PIN. Tokens lock after a few wrong attempts - check before retrying.")
            except pkcs11.exceptions.PinLocked:
                raise SigningError("The token PIN is locked. Unlock it with the vendor's token manager.")
            except Exception as e:  # noqa: BLE001
                raise SigningError(f"Could not open the token: {type(e).__name__}: {e}")
            try:
                kw = {}
                if spec.get("cert_id"):
                    try:
                        cid = bytes.fromhex(spec["cert_id"])
                    except ValueError:
                        raise SigningError("cert_id must be hex")
                    kw = {"cert_id": cid, "key_id": cid}
                elif spec.get("cert_label"):
                    kw = {"cert_label": spec["cert_label"], "key_label": spec.get("key_label") or spec["cert_label"]}
                else:
                    cid = _first_signing_cert_id(sess)
                    kw = {"cert_id": cid, "key_id": cid}
                try:
                    signer = PKCS11Signer(sess, **kw)
                except Exception as e:  # noqa: BLE001
                    raise SigningError(f"Signing key/certificate not found on the token: {type(e).__name__}: {e}")
                yield signer
            finally:
                try:
                    sess.close()
                except Exception:  # noqa: BLE001
                    pass


def _first_signing_cert_id(sess) -> bytes:
    from pkcs11 import Attribute, ObjectClass
    keys = set()
    for k in sess.get_objects({Attribute.CLASS: ObjectClass.PRIVATE_KEY}):
        try:
            keys.add(bytes(k[Attribute.ID] or b""))
        except Exception:  # noqa: BLE001
            continue
    cands = []
    for obj in sess.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
        try:
            cid = bytes(obj[Attribute.ID] or b"")
            info = cert_info(bytes(obj[Attribute.VALUE]))
        except Exception:  # noqa: BLE001
            continue
        if cid in keys and not info["is_ca"]:
            cands.append((not ("non_repudiation" in info["key_usage"]), info["expired"], cid))
    if not cands:
        raise SigningError("No certificate with a matching private key found on the token")
    return sorted(cands)[0][2]


def signer_cert_info(signer) -> dict:
    return cert_info(signer.signing_cert.dump())


def _timestamper(tsa_url: str | None):
    if not tsa_url:
        return None
    if not re.match(r"^https?://", tsa_url):
        raise SigningError("Time-stamp server URL must start with http:// or https://")
    from pyhanko.sign import timestamps
    return timestamps.HTTPTimeStamper(tsa_url, timeout=15)


def _run(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # called from inside an event loop (should not happen: FastAPI runs sync endpoints in a thread pool)
    box: dict = {}

    def runner():
        box["v"] = asyncio.run(coro)
    t = threading.Thread(target=runner)
    t.start()
    t.join()
    return box["v"]


# ============================================================================ signing
def sign_pdf(data: bytes, signer, *, reason: str | None = None, location: str | None = None,
             name: str | None = None, contact: str | None = None, tsa_url: str | None = None) -> bytes:
    """PAdES signature (invisible) appended as an incremental update: the original bytes stay unchanged at the start
    of the signed file. B-B without a TSA, B-T with one."""
    _need_pyhanko()
    with warnings.catch_warnings():
        _quiet()
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign import fields, signers
        try:
            existing = len(PdfFileReader(io.BytesIO(data), strict=False).embedded_signatures)
            w = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
        except Exception as e:  # noqa: BLE001
            raise SigningError(f"Not a readable PDF: {type(e).__name__}: {e}")
        meta = signers.PdfSignatureMetadata(
            field_name=f"CaseAnalyserSignature{existing + 1}", md_algorithm="sha256",
            subfilter=fields.SigSeedSubFilter.PADES, reason=reason or None, location=location or None,
            name=name or None, contact_info=contact or None)
        try:
            out = signers.sign_pdf(w, meta, signer=signer, timestamper=_timestamper(tsa_url))
        except SigningError:
            raise
        except Exception as e:  # noqa: BLE001
            raise SigningError(f"Signing failed: {type(e).__name__}: {e}")
        return out.getvalue()


def sign_detached(data: bytes, signer, *, tsa_url: str | None = None) -> bytes:
    """Detached CMS (CAdES-B-B / B-T) signature over the bytes, DER encoded (.p7s)."""
    _need_pyhanko()
    with warnings.catch_warnings():
        _quiet()
        try:
            ci = _run(signer.async_sign_general_data(data, "sha256", detached=True, use_cades=True,
                                                     timestamper=_timestamper(tsa_url)))
        except SigningError:
            raise
        except Exception as e:  # noqa: BLE001
            raise SigningError(f"Signing failed: {type(e).__name__}: {e}")
        return ci.dump()


# ============================================================================ verification
def _dt_iso(v) -> str | None:
    if v is None:
        return None
    try:
        return v.astimezone(_dt.timezone.utc).isoformat()
    except Exception:  # noqa: BLE001
        return str(v)


def _chain_of(status) -> list[dict]:
    out = []
    try:
        path = status.validation_path
        if path is not None:
            for c in path:
                try:
                    out.append(cert_info(c.dump()))
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        pass
    return out


def _ts_info(ts) -> dict | None:
    if ts is None:
        return None
    try:
        return {"time": _dt_iso(ts.timestamp), "intact": bool(ts.intact), "valid": bool(ts.valid),
                "trusted": bool(ts.trusted),
                "tsa": cert_info(ts.signing_cert.dump())["subject"] if ts.signing_cert is not None else None}
    except Exception:  # noqa: BLE001
        return {"time": None, "intact": False, "valid": False, "trusted": False, "tsa": None}


def _common(status, anchors: int) -> dict:
    cert = None
    try:
        cert = cert_info(status.signing_cert.dump())
    except Exception:  # noqa: BLE001
        pass
    intact, valid, trusted = bool(status.intact), bool(status.valid), bool(getattr(status, "trusted", False))
    notes = [REVOCATION_NOTE]
    if not anchors:
        notes.insert(0, NO_ANCHOR_NOTE)
    if not intact:
        verdict, text = "invalid", "The signed content was changed after signing (digest mismatch)."
    elif not valid:
        verdict, text = "invalid", "The signature value does not verify with the signer's certificate."
    elif trusted:
        verdict, text = "valid", "Signature intact and valid; the signer's certificate chains to an imported trust anchor."
    else:
        verdict, text = "valid_untrusted", ("Signature intact and mathematically valid, but the signer's certificate "
                                            "could not be chained to an imported trust anchor.")
    return {"verdict": verdict, "summary": text, "intact": intact, "valid": valid, "trusted": trusted,
            "signer": cert, "signing_time": _dt_iso(getattr(status, "signer_reported_dt", None)),
            "timestamp": _ts_info(getattr(status, "timestamp_validity", None)), "chain": _chain_of(status),
            "notes": notes}


def verify_pdf(data: bytes, store: TrustStore) -> dict:
    _need_pyhanko()
    with warnings.catch_warnings():
        _quiet()
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import async_validate_pdf_signature
        try:
            r = PdfFileReader(io.BytesIO(data), strict=False)
            sigs = r.embedded_signatures
        except Exception as e:  # noqa: BLE001
            raise SigningError(f"Not a readable PDF: {type(e).__name__}: {e}")
        vc, anchors = store.validation_context()
        out = []
        for es in sigs:
            item = {"field": es.field_name}
            try:
                st = _run(async_validate_pdf_signature(es, vc))
                item.update(_common(st, anchors))
                cov = getattr(st, "coverage", None)
                mod = getattr(st, "modification_level", None)
                item["coverage"] = getattr(cov, "name", str(cov)) if cov is not None else None
                item["modification_level"] = getattr(mod, "name", str(mod)) if mod is not None else None
                item["covers_whole_file"] = item["coverage"] == "ENTIRE_FILE"
                if item["verdict"] != "invalid" and not item["covers_whole_file"]:
                    item["notes"].insert(0, "The PDF was changed after this signature was applied (later incremental "
                                            f"update; modification level {item['modification_level']}). The signed "
                                            "revision itself is intact.")
                try:
                    item["signed_revision_bytes"] = int(es.signed_data_range[1]) if hasattr(es, "signed_data_range") \
                        else None
                except Exception:  # noqa: BLE001
                    pass
            except Exception as e:  # noqa: BLE001
                item.update({"verdict": "error", "summary": f"Could not validate: {type(e).__name__}: {e}",
                             "intact": False, "valid": False, "trusted": False, "notes": []})
            out.append(item)
        return {"kind": "pdf", "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "signatures": out,
                "anchors": anchors,
                "overall": _overall(out) if out else "unsigned"}


def verify_detached(data: bytes, p7s: bytes, store: TrustStore) -> dict:
    _need_pyhanko()
    with warnings.catch_warnings():
        _quiet()
        from asn1crypto import cms, pem
        from pyhanko.sign.validation import async_validate_detached_cms
        raw = p7s
        if pem.detect(raw):
            raw = pem.unarmor(raw)[2]
        try:
            ci = cms.ContentInfo.load(raw)
            sd = ci["content"]
            if ci["content_type"].native != "signed_data":
                raise ValueError("not SignedData")
        except Exception as e:  # noqa: BLE001
            raise SigningError(f"Not a CMS/PKCS#7 signature file: {type(e).__name__}: {e}")
        vc, anchors = store.validation_context()
        try:
            st = _run(async_validate_detached_cms(data, sd, signer_validation_context=vc))
            item = _common(st, anchors)
        except Exception as e:  # noqa: BLE001
            item = {"verdict": "error", "summary": f"Could not validate: {type(e).__name__}: {e}", "intact": False,
                    "valid": False, "trusted": False, "notes": []}
        return {"kind": "cms", "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                "signature_sha256": hashlib.sha256(p7s).hexdigest(), "signatures": [item], "anchors": anchors,
                "overall": _overall([item])}


def _overall(items: list[dict]) -> str:
    vs = [i.get("verdict") for i in items]
    if any(v in ("invalid", "error") for v in vs):
        return "invalid"
    if all(v == "valid" for v in vs):
        return "valid"
    return "valid_untrusted"


# ============================================================================ helpers for callers
def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_bytes_with(spec: dict, pin: str | None, data: bytes, tsa_url: str | None = None) -> tuple[bytes, dict]:
    """(detached CMS DER, signer certificate info) - used by qa_review for a DSC-signed sign-off."""
    with open_signer(spec, pin) as s:
        info = signer_cert_info(s)
        return sign_detached(data, s, tsa_url=tsa_url), info
