"""CMS / PKCS#7 (S/MIME) parsing and signature verification.

Own BER/DER reader (handles indefinite lengths and constructed OCTET STRINGs as produced by Outlook)
plus ``cryptography`` (Apache-2.0/BSD) for certificates and signature checks.

* ``parse_cms(der, detached=None)`` -> dict: type ('signed' | 'encrypted' | 'compressed' | 'data' | other),
  content (bytes of the encapsulated content, signed-data only), signers (subject, issuer, serial,
  validity, e-mail, digest algorithm, signing time, signature_valid True/False/None + reason),
  recipients (enveloped-data: issuer/serial or subject key id, key encryption algorithm),
  content_encryption (algorithm name).
* ``looks_like_cms(data)``: quick check for a DER/BER ContentInfo (or base64 of one).
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import re

OID_DATA = "1.2.840.113549.1.7.1"
OID_SIGNED = "1.2.840.113549.1.7.2"
OID_ENVELOPED = "1.2.840.113549.1.7.3"
OID_AUTH_ENVELOPED = "1.2.840.113549.1.9.16.1.23"
OID_COMPRESSED = "1.2.840.113549.1.9.16.1.9"
OID_MSG_DIGEST = "1.2.840.113549.1.9.4"
OID_SIGNING_TIME = "1.2.840.113549.1.9.5"
OID_CONTENT_TYPE = "1.2.840.113549.1.9.3"
DIGESTS = {"1.3.14.3.2.26": "sha1", "2.16.840.1.101.3.4.2.1": "sha256", "2.16.840.1.101.3.4.2.2": "sha384",
           "2.16.840.1.101.3.4.2.3": "sha512", "2.16.840.1.101.3.4.2.4": "sha224", "1.2.840.113549.2.5": "md5"}
SIG_ALGS = {"1.2.840.113549.1.1.1": ("rsa", None), "1.2.840.113549.1.1.5": ("rsa", "sha1"),
            "1.2.840.113549.1.1.11": ("rsa", "sha256"), "1.2.840.113549.1.1.12": ("rsa", "sha384"),
            "1.2.840.113549.1.1.13": ("rsa", "sha512"), "1.2.840.113549.1.1.14": ("rsa", "sha224"),
            "1.2.840.113549.1.1.4": ("rsa", "md5"), "1.2.840.113549.1.1.10": ("rsa-pss", None),
            "1.2.840.10045.2.1": ("ecdsa", None), "1.2.840.10045.4.1": ("ecdsa", "sha1"),
            "1.2.840.10045.4.3.2": ("ecdsa", "sha256"), "1.2.840.10045.4.3.3": ("ecdsa", "sha384"),
            "1.2.840.10045.4.3.4": ("ecdsa", "sha512"), "1.3.101.112": ("ed25519", None),
            "1.2.840.10040.4.1": ("dsa", None), "2.16.840.1.101.3.4.3.2": ("dsa", "sha256")}
CIPHERS = {"1.2.840.113549.3.7": "3DES-CBC", "1.2.840.113549.3.2": "RC2-CBC", "1.3.14.3.2.7": "DES-CBC",
           "2.16.840.1.101.3.4.1.2": "AES-128-CBC", "2.16.840.1.101.3.4.1.22": "AES-192-CBC",
           "2.16.840.1.101.3.4.1.42": "AES-256-CBC", "2.16.840.1.101.3.4.1.6": "AES-128-GCM",
           "2.16.840.1.101.3.4.1.46": "AES-256-GCM"}
KEY_ENC = {"1.2.840.113549.1.1.1": "RSA (PKCS#1 v1.5)", "1.2.840.113549.1.1.7": "RSA-OAEP",
           "1.3.132.1.11.1": "ECDH (SHA-256 KDF)", "1.3.132.1.11.2": "ECDH (SHA-384 KDF)"}


class BerError(ValueError):
    pass


class Node:
    __slots__ = ("tag", "cls", "cons", "num", "start", "hdr_end", "end", "data", "children", "indef")

    def __init__(self):
        self.children: list = []

    @property
    def raw(self) -> bytes:
        return self.data[self.start:self.end]

    @property
    def value(self) -> bytes:
        if self.cons:
            # constructed string types: concatenation of primitive pieces
            return b"".join(c.value for c in self.children)
        return self.data[self.hdr_end:self.end]

    def child(self, i: int) -> "Node":
        return self.children[i]


def parse_ber(data: bytes, pos: int = 0, depth: int = 0) -> Node:
    if depth > 64:
        raise BerError("nesting too deep")
    if pos + 2 > len(data):
        raise BerError("truncated")
    n = Node()
    n.data, n.start = data, pos
    t = data[pos]
    n.tag, n.cls, n.cons = t, t >> 6, bool(t & 0x20)
    num = t & 0x1F
    pos += 1
    if num == 0x1F:
        num = 0
        while True:
            b = data[pos]
            pos += 1
            num = (num << 7) | (b & 0x7F)
            if not b & 0x80:
                break
    n.num = num
    ln = data[pos]
    pos += 1
    n.indef = False
    if ln == 0x80:
        n.indef = True
        n.hdr_end = pos
        if not n.cons:
            raise BerError("indefinite primitive")
        while True:
            if data[pos:pos + 2] == b"\x00\x00":
                n.end = pos + 2
                break
            c = parse_ber(data, pos, depth + 1)
            n.children.append(c)
            pos = c.end
        return n
    if ln & 0x80:
        k = ln & 0x7F
        if k > 6 or pos + k > len(data):
            raise BerError("bad length")
        ln = int.from_bytes(data[pos:pos + k], "big")
        pos += k
    n.hdr_end = pos
    n.end = pos + ln
    if n.end > len(data):
        raise BerError("length beyond data")
    if n.cons:
        p = pos
        while p < n.end:
            c = parse_ber(data, p, depth + 1)
            n.children.append(c)
            p = c.end
    return n


def _content_end(n: Node) -> int:
    return n.end - 2 if n.indef else n.end


def oid(n: Node) -> str:
    b = n.value
    if not b:
        return ""
    parts = [b[0] // 40, b[0] % 40]
    v = 0
    for x in b[1:]:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            parts.append(v)
            v = 0
    if parts[0] > 2:
        parts = [2, b[0] - 80] + parts[2:]
    return ".".join(str(p) for p in parts)


def looks_like_cms(data: bytes) -> bool:
    d = data[:64]
    if d[:1] != b"\x30":
        s = d.strip()
        if s[:3] in (b"MII", b"MIA", b"MIM", b"MIG") or s.startswith(b"-----BEGIN PKCS7"):
            return True
        return False
    return b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07" in d or b"\x06\x0b\x2a\x86\x48\x86\xf7\x0d\x01\x09\x10" in d


def _to_der(data: bytes) -> bytes:
    if data[:1] == b"\x30":
        return data
    s = data.strip()
    if s.startswith(b"-----BEGIN"):
        s = b"".join(ln for ln in s.splitlines() if not ln.startswith(b"-----"))
    return base64.b64decode(re.sub(rb"[^A-Za-z0-9+/=]", b"", s) + b"===")


def _name(cert_name) -> str:
    try:
        from cryptography.x509.oid import NameOID
        return cert_name.rfc4514_string({NameOID.EMAIL_ADDRESS: "emailAddress"})
    except Exception:
        return str(cert_name)


def _cert_info(cert) -> dict:
    from cryptography import x509
    d = {"subject": _name(cert.subject), "issuer": _name(cert.issuer), "serial": format(cert.serial_number, "x")}
    try:
        d["not_before"] = cert.not_valid_before_utc.isoformat()
        d["not_after"] = cert.not_valid_after_utc.isoformat()
    except AttributeError:
        d["not_before"] = cert.not_valid_before.isoformat()
        d["not_after"] = cert.not_valid_after.isoformat()
    emails = []
    try:
        for a in cert.subject.get_attributes_for_oid(x509.NameOID.EMAIL_ADDRESS):
            emails.append(a.value)
    except Exception:
        pass
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        emails += san.get_values_for_type(x509.RFC822Name)
    except Exception:
        pass
    if emails:
        d["email"] = sorted(set(e.lower() for e in emails))
    try:
        from cryptography.hazmat.primitives import hashes
        d["sha1_fingerprint"] = cert.fingerprint(hashes.SHA1()).hex()
    except Exception:
        pass
    return d


def _hash(name: str):
    from cryptography.hazmat.primitives import hashes
    return {"sha1": hashes.SHA1(), "sha256": hashes.SHA256(), "sha384": hashes.SHA384(), "sha512": hashes.SHA512(),
            "sha224": hashes.SHA224(), "md5": hashes.MD5()}[name]


def _verify(cert, sig_alg: str, digest: str, signature: bytes, data: bytes) -> tuple[bool, str]:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric import ec, padding
    kind, dg = SIG_ALGS.get(sig_alg, (None, None))
    dg = dg or digest
    pub = cert.public_key()
    try:
        if kind == "rsa":
            pub.verify(signature, data, padding.PKCS1v15(), _hash(dg))
        elif kind == "rsa-pss":
            pub.verify(signature, data, padding.PSS(mgf=padding.MGF1(_hash(dg)), salt_length=padding.PSS.AUTO),
                       _hash(dg))
        elif kind == "ecdsa":
            pub.verify(signature, data, ec.ECDSA(_hash(dg)))
        elif kind == "ed25519":
            pub.verify(signature, data)
        elif kind == "dsa":
            pub.verify(signature, data, _hash(dg))
        else:
            return False, f"unsupported signature algorithm {sig_alg}"
        return True, "signature valid"
    except InvalidSignature:
        return False, "signature does not match (content altered or wrong certificate)"
    except Exception as e:  # noqa: BLE001
        return False, f"verification error: {type(e).__name__}: {str(e)[:120]}"


def _issuer_serial(n: Node) -> tuple[bytes, int] | None:
    try:
        if n.tag == 0x30 and len(n.children) == 2:
            return n.child(0).raw, int.from_bytes(n.child(1).value, "big", signed=True)
    except Exception:
        return None
    return None


def parse_cms(data: bytes, detached: bytes | None = None) -> dict:
    der = _to_der(data)
    root = parse_ber(der)
    ctype = oid(root.child(0))
    res: dict = {"content_type_oid": ctype}
    if len(root.children) < 2:
        res["type"] = "data" if ctype == OID_DATA else ctype
        return res
    body = root.child(1).child(0)
    if ctype == OID_SIGNED:
        res["type"] = "signed"
        _signed(body, detached, res)
    elif ctype in (OID_ENVELOPED, OID_AUTH_ENVELOPED):
        res["type"] = "encrypted"
        _enveloped(body, res)
    elif ctype == OID_COMPRESSED:
        res["type"] = "compressed"
        try:
            import zlib
            eci = body.child(2)
            res["content"] = zlib.decompress(eci.child(1).child(0).value)
        except Exception as e:  # noqa: BLE001
            res["error"] = f"compressed-data not decoded: {type(e).__name__}"
    elif ctype == OID_DATA:
        res["type"] = "data"
        res["content"] = root.child(1).child(0).value
    else:
        res["type"] = ctype
    return res


def _signed(sd: Node, detached: bytes | None, res: dict) -> None:
    from cryptography import x509
    kids = sd.children
    eci = kids[2]
    res["encapsulated_type_oid"] = oid(eci.child(0))
    content = None
    if len(eci.children) > 1:
        content = eci.child(1).child(0).value
    res["detached"] = content is None
    if content is None:
        content = detached
    if content is not None:
        res["content"] = content
    certs = []
    signer_infos = None
    for k in kids[3:]:
        if k.tag == 0xA0:
            for c in k.children:
                if c.tag == 0x30:
                    try:
                        certs.append(x509.load_der_x509_certificate(c.raw))
                    except Exception:
                        pass
        elif k.tag == 0x31:
            signer_infos = k
    res["certificates"] = [_cert_info(c) for c in certs][:20]
    signers = []
    for si in (signer_infos.children if signer_infos is not None else []):
        s: dict = {}
        try:
            sid = si.child(1)
            dig_oid = oid(si.child(2).child(0))
            digest = DIGESTS.get(dig_oid, dig_oid)
            s["digest_algorithm"] = digest
            idx = 3
            signed_attrs = None
            if si.child(idx).tag == 0xA0:
                signed_attrs = si.child(idx)
                idx += 1
            sig_alg = oid(si.child(idx).child(0))
            signature = si.child(idx + 1).value
            s["signature_algorithm"] = SIG_ALGS.get(sig_alg, (sig_alg,))[0]
            cert = None
            isn = _issuer_serial(sid)
            for c in certs:
                if isn and c.serial_number == isn[1]:
                    cert = c
                    break
                if sid.tag == 0x80:
                    try:
                        ski = c.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
                        if ski == sid.value:
                            cert = c
                            break
                    except Exception:
                        pass
            if cert is not None:
                s.update(_cert_info(cert))
            elif isn:
                s["serial"] = format(isn[1], "x")
            md = None
            if signed_attrs is not None:
                for attr in signed_attrs.children:
                    a_oid = oid(attr.child(0))
                    vals = attr.child(1).children
                    if a_oid == OID_MSG_DIGEST and vals:
                        md = vals[0].value
                    elif a_oid == OID_SIGNING_TIME and vals:
                        s["signing_time"] = _asn1_time(vals[0])
            if content is None:
                s["signature_valid"] = None
                s["verification"] = "detached content not available"
            elif cert is None:
                s["signature_valid"] = None
                s["verification"] = "signer certificate not included"
            elif digest not in ("sha1", "sha256", "sha384", "sha512", "sha224", "md5"):
                s["signature_valid"] = None
                s["verification"] = f"unsupported digest {digest}"
            else:
                if signed_attrs is not None:
                    actual = hashlib.new(digest, content).digest()
                    if md is not None and md != actual:
                        s["signature_valid"] = False
                        s["verification"] = "message digest mismatch: content was altered after signing"
                    else:
                        tbs = b"\x31" + signed_attrs.raw[1:]
                        ok, why = _verify(cert, sig_alg, digest, signature, tbs)
                        s["signature_valid"], s["verification"] = ok, why
                else:
                    ok, why = _verify(cert, sig_alg, digest, signature, content)
                    s["signature_valid"], s["verification"] = ok, why
                now = _dt.datetime.now(_dt.timezone.utc)
                try:
                    nb, na = cert.not_valid_before_utc, cert.not_valid_after_utc
                    st = s.get("signing_time")
                    when = _dt.datetime.fromisoformat(st) if st else now
                    s["certificate_valid_at_signing"] = nb <= when <= na
                except Exception:
                    pass
        except Exception as e:  # noqa: BLE001
            s["signature_valid"] = None
            s["verification"] = f"signer info unreadable: {type(e).__name__}: {str(e)[:100]}"
        signers.append(s)
    res["signers"] = signers
    if signers:
        vals = [s.get("signature_valid") for s in signers]
        res["signature_valid"] = (False if False in vals else (True if all(v is True for v in vals) else None))


def _asn1_time(n: Node) -> str | None:
    try:
        s = n.value.decode("ascii")
        if n.tag == 0x17:  # UTCTime
            d = _dt.datetime.strptime(s.rstrip("Z"), "%y%m%d%H%M%S")
        else:
            d = _dt.datetime.strptime(s.rstrip("Z")[:14], "%Y%m%d%H%M%S")
        return d.replace(tzinfo=_dt.timezone.utc).isoformat()
    except Exception:
        return None


def _enveloped(ed: Node, res: dict) -> None:
    kids = ed.children
    i = 1
    if kids[i].tag == 0xA0:
        i += 1
    recips = []
    for ri in kids[i].children:
        r: dict = {}
        try:
            if ri.tag == 0x30:  # KeyTransRecipientInfo
                rid = ri.child(1)
                isn = _issuer_serial(rid)
                if isn:
                    try:
                        r["issuer"] = _x509_name(isn[0])
                    except Exception:
                        pass
                    r["serial"] = format(isn[1], "x")
                elif rid.tag == 0x80:
                    r["subject_key_id"] = rid.value.hex()
                alg = oid(ri.child(2).child(0))
                r["key_encryption"] = KEY_ENC.get(alg, alg)
                r["kind"] = "key transport"
            elif ri.tag == 0xA1:
                r["kind"] = "key agreement"
            elif ri.tag == 0xA2:
                r["kind"] = "key encryption key"
            elif ri.tag == 0xA3:
                r["kind"] = "password"
            else:
                r["kind"] = f"other ({ri.tag:#x})"
        except Exception as e:  # noqa: BLE001
            r["error"] = f"{type(e).__name__}"
        recips.append(r)
    res["recipients"] = recips
    try:
        eci = kids[i + 1]
        alg = oid(eci.child(1).child(0))
        res["content_encryption"] = CIPHERS.get(alg, alg)
        if len(eci.children) > 2:
            res["encrypted_size"] = len(eci.child(2).value)
    except Exception:
        pass


def _x509_name(der: bytes) -> str:
    """RFC 4514 string of a DER Name (via a throw-away parse of the RDN sequence)."""
    n = parse_ber(der)
    parts = []
    short = {"2.5.4.3": "CN", "2.5.4.6": "C", "2.5.4.7": "L", "2.5.4.8": "ST", "2.5.4.10": "O", "2.5.4.11": "OU",
             "1.2.840.113549.1.9.1": "emailAddress", "0.9.2342.19200300.100.1.25": "DC"}
    for rdn in n.children:
        for atv in rdn.children:
            k = oid(atv.child(0))
            v = atv.child(1).value
            try:
                sv = v.decode("utf-16-be") if atv.child(1).tag == 0x1E else v.decode("utf-8")
            except UnicodeDecodeError:
                sv = v.decode("latin-1")
            parts.append(f"{short.get(k, k)}={sv}")
    return ",".join(reversed(parts))


def summary(res: dict) -> dict:
    """JSON-able security metadata (no content bytes)."""
    out = {k: v for k, v in res.items() if k not in ("content",)}
    out["scheme"] = "S/MIME"
    return out
