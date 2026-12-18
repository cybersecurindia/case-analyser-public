"""Digital signatures with Indian DSC (Class 3 USB tokens via PKCS#11) - court workflow.

  GET    /api/signing/status                      libraries available, settings, known token modules
  PUT    /api/signing/config                      {pkcs11_module?, tsa_url?, tsa_enabled?, reason?, location?}
  POST   /api/signing/tokens                      {module?} -> tokens present and their certificates (no PIN needed)
  GET    /api/signing/trust                       imported trust anchors / intermediate CA certificates
  POST   /api/signing/trust                       multipart file (+ kind=anchors|intermediates) -> added certificates
  DELETE /api/signing/trust/{sha256}
  POST   /api/signing/verify                      multipart file (+ signature .p7s) -> verification (nothing stored)
  GET    /api/cases/{c}/signing/files             files under exports/ that can be signed + signatures made
  POST   /api/cases/{c}/signing/sign              {file, mode: pades|cms, signer, pin, reason?, location?, timestamp?}
  POST   /api/cases/{c}/signing/manifest          {signer, pin, timestamp?} -> case hash manifest (JSON) + .p7s
  POST   /api/cases/{c}/signing/verify            {file, signature?} -> verification of a file under exports/

Signer: {"kind": "pkcs11", "module"?, "token_label"?, "slot"?, "cert_id"?} or {"kind": "pfx", "path"} (testing).
The PIN is used for the one operation and is never stored, logged or audited.

Forensic rules: the source file is never changed (a PAdES signature is written to a new file
``<name>.signed.pdf`` as an incremental update of the original bytes; a detached signature is ``<name>.p7s``);
both hashes, the signer certificate and the level are recorded in ``sign_records`` and audited (``signing.sign``,
hash-chained). Verification runs offline against trust anchors the user imported; revocation is not checked and
the result says so. Settings and the trust store are per computer: <data dir>/signing/.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile

from analyser.api.state import actor_of, state_of
from analyser.core.case import TOOL_NAME, TOOL_VERSION

from . import signing_core as SC

router = APIRouter()

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
MAX_SIGN_BYTES = 512 * 1024 * 1024
MAX_UPLOAD = 256 * 1024 * 1024
CONFIG_KEYS = {"pkcs11_module": str, "tsa_url": str, "tsa_enabled": bool, "reason": str, "location": str,
               "pfx_path": str}
DEFAULT_CONFIG = {"pkcs11_module": "", "tsa_url": "", "tsa_enabled": False, "reason": "", "location": "",
                  "pfx_path": ""}


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ============================================================================ settings (per computer)
def signing_dir() -> str:
    from analyser.runtime import data_dir
    d = os.path.join(data_dir(), "signing")
    os.makedirs(d, exist_ok=True)
    return d


def trust_store() -> SC.TrustStore:
    return SC.TrustStore(os.path.join(signing_dir(), "trust"))


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(os.path.join(signing_dir(), "config.json"), encoding="utf-8") as f:
            raw = json.load(f)
        for k, t in CONFIG_KEYS.items():
            if isinstance(raw.get(k), t):
                cfg[k] = raw[k]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(patch: dict) -> dict:
    cfg = load_config()
    for k, v in (patch or {}).items():
        if k not in CONFIG_KEYS:
            continue
        t = CONFIG_KEYS[k]
        if t is bool:
            cfg[k] = bool(v)
        else:
            cfg[k] = " ".join(str(v or "").split())[:400] if k not in ("pkcs11_module", "pfx_path") \
                else str(v or "").strip()[:1000]
    if cfg["tsa_url"] and not re.match(r"^https?://", cfg["tsa_url"]):
        _bad("Time-stamp server URL must start with http:// or https://")
    p = os.path.join(signing_dir(), "config.json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(p + ".tmp", p)
    return cfg


def resolve_spec(signer: dict | None) -> dict:
    """Fill the signer spec from the saved settings (module path) and validate it."""
    s = dict(signer or {})
    kind = s.get("kind") or "pkcs11"
    cfg = load_config()
    if kind == "pkcs11":
        s["module"] = str(s.get("module") or cfg["pkcs11_module"] or "")
        out = {"kind": "pkcs11", "module": s["module"]}
        for k in ("token_label", "cert_id", "cert_label"):
            if s.get(k):
                out[k] = str(s[k])[:200]
        if s.get("slot") not in (None, ""):
            try:
                out["slot"] = int(s["slot"])
            except (TypeError, ValueError):
                _bad("signer.slot must be an integer")
        if s.get("protected_auth"):
            out["protected_auth"] = True
        return out
    if kind == "pfx":
        return {"kind": "pfx", "path": str(s.get("path") or cfg["pfx_path"] or "")}
    _bad("signer.kind must be pkcs11 or pfx")


def tsa_for(body: dict) -> str | None:
    """TSA URL only when the user asked for a time stamp in this request AND time stamping is enabled."""
    if not body.get("timestamp"):
        return None
    cfg = load_config()
    if not cfg["tsa_enabled"] or not cfg["tsa_url"]:
        _bad("Time stamping is off. Enable it and enter a time-stamp server under Signing \u203a Settings.")
    return cfg["tsa_url"]


def _sc_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except SC.SigningError as e:
        _bad(str(e), 422)


def _audit_signer(spec: dict) -> dict:
    """What the audit may record about the signer source (never the PIN)."""
    if spec["kind"] == "pfx":
        return {"source_kind": "pfx", "token": os.path.basename(spec.get("path") or "")}
    return {"source_kind": "pkcs11", "token": " / ".join(x for x in (spec.get("token_label"),
                                                                    os.path.basename(spec.get("module") or "")) if x)}


# ============================================================================ global endpoints
@router.get("/signing/status")
def status():
    av = SC.available()
    cfg = load_config()
    return {"libraries": av, "config": cfg, "known_modules": SC.known_modules(),
            "module_exists": bool(cfg["pkcs11_module"]) and os.path.isfile(cfg["pkcs11_module"]),
            "anchors": sum(1 for c in trust_store().list() if c["kind"] == "anchors"),
            "notes": {"revocation": SC.REVOCATION_NOTE,
                      "pfx": "Software certificates (.pfx/.p12) are for testing and training only; court signatures "
                             "should use the examiner's Class 3 DSC token."}}


@router.put("/signing/config")
def put_config(body: dict = Body(default={})):
    return save_config(body or {})


@router.post("/signing/tokens")
def tokens(body: dict = Body(default={})):
    module = str((body or {}).get("module") or load_config()["pkcs11_module"] or "")
    return {"module": module, "tokens": _sc_call(SC.list_tokens, module)}


@router.get("/signing/trust")
def trust_list():
    return {"items": trust_store().list()}


@router.post("/signing/trust")
async def trust_add(request: Request, file: UploadFile = File(...), kind: str = Form("anchors")):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > 5 * 1024 * 1024:
        _bad("Certificate file too large")
    from starlette.concurrency import run_in_threadpool
    added = await run_in_threadpool(_sc_call, trust_store().add, data, kind)
    return {"added": added}


@router.delete("/signing/trust/{sha}")
def trust_remove(sha: str):
    if not trust_store().remove(sha.lower()):
        _bad("Certificate not found", 404)
    return {"removed": sha.lower()}


@router.post("/signing/verify")
async def verify_upload(request: Request, file: UploadFile = File(...), signature: UploadFile | None = File(None)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        _bad("File too large to verify here (max 256 MB)")
    sig = await signature.read(10 * 1024 * 1024) if signature is not None else None
    from starlette.concurrency import run_in_threadpool
    res = await run_in_threadpool(_verify_bytes, file.filename or "file", data, sig)
    res["file"] = file.filename
    return res


def _verify_bytes(name: str, data: bytes, sig: bytes | None) -> dict:
    store = trust_store()
    if sig:
        return _sc_call(SC.verify_detached, data, sig, store)
    if data[:5] == b"%PDF-" or name.lower().endswith(".pdf"):
        return _sc_call(SC.verify_pdf, data, store)
    _bad("Not a PDF: provide the detached signature (.p7s) as well")


# ============================================================================ case files
def _exports(case) -> str:
    d = os.path.join(case.path, "exports")
    os.makedirs(d, exist_ok=True)
    return d


def _file_path(case, name: str) -> str:
    if not name or not _NAME_RE.match(name) or ".." in name:
        _bad("Invalid file name")
    p = os.path.join(_exports(case), name)
    if not os.path.isfile(p):
        _bad(f"File not found in exports: {name}", 404)
    return p


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _free_name(d: str, name: str) -> str:
    if not os.path.exists(os.path.join(d, name)):
        return name
    stem, dot, ext = name.partition(".")
    i = 2
    while os.path.exists(os.path.join(d, f"{stem}-{i}{dot}{ext}")):
        i += 1
    return f"{stem}-{i}{dot}{ext}"


def _write(path: str, data: bytes):
    with open(path + ".tmp", "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


def record(case, *, kind, level, purpose, source_file, source_sha256, output_file, output_sha256, cert: dict,
           spec: dict, tsa_url, reason, location, actor) -> int:
    src = _audit_signer(spec)
    now = time.time()
    cur = case.db.execute(
        "INSERT INTO sign_records(kind, level, purpose, source_file, source_sha256, output_file, output_sha256, "
        "signer_subject, signer_issuer, signer_serial, cert_sha256, cert_not_after, source_kind, token, tsa_url, "
        "reason, location, signed_at, signed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (kind, level, purpose, source_file, source_sha256, output_file, output_sha256, cert.get("subject"),
         cert.get("issuer"), cert.get("serial"), cert.get("sha256"), cert.get("not_after"), src["source_kind"],
         src["token"], tsa_url, reason, location, now, actor))
    rid = cur.lastrowid
    case.audit("signing.sign", actor=actor, target=output_file, detail={
        "sign_record": rid, "kind": kind, "level": level, "purpose": purpose, "source_file": source_file,
        "source_sha256": source_sha256, "output_file": output_file, "output_sha256": output_sha256,
        "signer_subject": cert.get("subject"), "signer_serial": cert.get("serial"), "issuer": cert.get("issuer"),
        "cert_sha256": cert.get("sha256"), **src, "tsa": bool(tsa_url), "tool_version": TOOL_VERSION})
    return rid


def sign_case_file(case, name: str, mode: str, spec: dict, pin: str | None, *, reason=None, location=None,
                   tsa_url=None, actor=None, purpose="file") -> dict:
    p = _file_path(case, name)
    if os.path.getsize(p) > MAX_SIGN_BYTES:
        _bad("File too large to sign (max 512 MB)")
    with open(p, "rb") as f:
        data = f.read()
    d = _exports(case)
    if mode == "pades":
        if not name.lower().endswith(".pdf") or data[:5] != b"%PDF-":
            _bad("PAdES signing needs a PDF; use a detached (.p7s) signature for other files")
        with _signer(spec, pin) as s:
            cert = SC.signer_cert_info(s)
            out = _sc_call(SC.sign_pdf, data, s, reason=reason, location=location, name=cert.get("subject_cn"),
                           tsa_url=tsa_url)
        out_name = _free_name(d, name[:-4] + ".signed.pdf")
        level = "PAdES-B-T" if tsa_url else "PAdES-B-B"
        kind = "pades"
    elif mode == "cms":
        with _signer(spec, pin) as s:
            cert = SC.signer_cert_info(s)
            out = _sc_call(SC.sign_detached, data, s, tsa_url=tsa_url)
        out_name = _free_name(d, name + ".p7s")
        level = "CAdES-B-T" if tsa_url else "CAdES-B-B"
        kind = "cms"
    else:
        _bad("mode must be pades or cms")
    _write(os.path.join(d, out_name), out)
    src_sha, out_sha = _sha(data), _sha(out)
    rid = record(case, kind=kind, level=level, purpose=purpose, source_file=name, source_sha256=src_sha,
                 output_file=out_name, output_sha256=out_sha, cert=cert, spec=spec, tsa_url=tsa_url, reason=reason,
                 location=location, actor=actor)
    return {"id": rid, "kind": kind, "level": level, "source_file": name, "source_sha256": src_sha,
            "output_file": out_name, "output_sha256": out_sha, "bytes": len(out), "signer": cert}


class _signer:
    """open_signer with SigningError -> HTTP 422."""

    def __init__(self, spec, pin):
        self.cm = SC.open_signer(spec, pin)

    def __enter__(self):
        try:
            return self.cm.__enter__()
        except SC.SigningError as e:
            _bad(str(e), 422)

    def __exit__(self, *exc):
        return self.cm.__exit__(*exc)


def build_case_manifest(case, generated_at: float) -> dict:
    """Case hash manifest: evidence manifest hashes, audit-chain anchor, case store manifest and every file in
    exports/ with its SHA-256. Deterministic for the same case state and time."""
    from analyser.core import audit_chain
    con = case.db
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info WHERE key IN ('name','case_id',"
                                            "'case_number','examiner','timezone')")}
    ev = [{"id": r[0], "label": r[1], "status": r[2], "manifest_sha256": r[3]}
          for r in con.execute("SELECT id, label, status, manifest_sha256 FROM evidence ORDER BY id")]
    exports = []
    d = _exports(case)
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if not os.path.isfile(p) or n.endswith(".tmp") or n.startswith("case-manifest-"):
            continue
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        exports.append({"file": n, "bytes": os.path.getsize(p), "sha256": h.hexdigest()})
    mpath = os.path.join(case.path, "manifest.json")
    store_manifest = None
    if os.path.isfile(mpath):
        with open(mpath, "rb") as f:
            store_manifest = {"file": "manifest.json", "sha256": _sha(f.read())}
    return {"manifest": "case-analyser/case-hash-manifest/v1", "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(generated_at)),
            "case": {"name": info.get("name"), "id": case.id if hasattr(case, "id") else None,
                     "case_number": info.get("case_number"), "examiner": info.get("examiner")},
            "audit_chain": audit_chain.anchor(con), "evidence": ev, "store_manifest": store_manifest,
            "exports": exports}


# ============================================================================ case endpoints
def _records(con) -> list[dict]:
    cols = ["id", "kind", "level", "purpose", "source_file", "source_sha256", "output_file", "output_sha256",
            "signer_subject", "signer_issuer", "signer_serial", "cert_sha256", "cert_not_after", "source_kind", "token",
            "tsa_url", "reason", "location", "signed_at", "signed_by"]
    return [dict(zip(cols, r)) for r in con.execute(f"SELECT {', '.join(cols)} FROM sign_records ORDER BY id DESC")]


@router.get("/cases/{c}/signing/files")
def case_files(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        d = os.path.join(case.path, "exports")
        recs = _records(case.db)
        files = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if not os.path.isfile(p) or n.endswith(".tmp") or not _NAME_RE.match(n):
                    continue
                files.append({"file": n, "bytes": os.path.getsize(p), "modified": os.path.getmtime(p),
                              "pdf": n.lower().endswith(".pdf"), "signature": n.lower().endswith(".p7s"),
                              "signed_output": any(r["output_file"] == n for r in recs),
                              "signatures": [r["id"] for r in recs if r["source_file"] == n]})
        files.sort(key=lambda x: -x["modified"])
        return {"files": files, "records": recs}


@router.post("/cases/{c}/signing/sign")
def sign(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    spec = resolve_spec(body.get("signer"))
    tsa = tsa_for(body)
    cfg = load_config()
    st = state_of(request)
    with st.rw(c) as case:
        res = sign_case_file(case, str(body.get("file") or ""), str(body.get("mode") or "pades"), spec,
                             body.get("pin"), reason=(body.get("reason") or cfg["reason"] or None),
                             location=(body.get("location") or cfg["location"] or None), tsa_url=tsa,
                             actor=actor_of(request))
        case.db.commit()
    return res


@router.post("/cases/{c}/signing/manifest")
def sign_manifest(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    spec = resolve_spec(body.get("signer"))
    tsa = tsa_for(body)
    st = state_of(request)
    st.audit_flush(5)
    gen = time.time()
    with st.rw(c) as case:
        m = build_case_manifest(case, gen)
        data = json.dumps(m, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
        name = _free_name(_exports(case), f"case-manifest-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(gen))}.json")
        # sign before writing so a wrong PIN leaves nothing behind
        with _signer(spec, body.get("pin")) as s:
            cert = SC.signer_cert_info(s)
            sig = _sc_call(SC.sign_detached, data, s, tsa_url=tsa)
        d = _exports(case)
        _write(os.path.join(d, name), data)
        _write(os.path.join(d, name + ".p7s"), sig)
        rid = record(case, kind="cms", level="CAdES-B-T" if tsa else "CAdES-B-B", purpose="case_manifest",
                     source_file=name, source_sha256=_sha(data), output_file=name + ".p7s", output_sha256=_sha(sig),
                     cert=cert, spec=spec, tsa_url=tsa, reason="Case hash manifest", location=None,
                     actor=actor_of(request))
        case.db.commit()
    return {"id": rid, "manifest_file": name, "manifest_sha256": _sha(data), "signature_file": name + ".p7s",
            "signature_sha256": _sha(sig), "signer": cert, "exports_listed": len(m["exports"]),
            "audit_chain": m["audit_chain"]}


@router.post("/cases/{c}/signing/verify")
def verify_case_file(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    st = state_of(request)
    with st.ro(c) as case:
        p = _file_path(case, str(body.get("file") or ""))
        sig_name = body.get("signature")
        if sig_name is None and not p.lower().endswith(".pdf") and os.path.isfile(p + ".p7s"):
            sig_name = os.path.basename(p) + ".p7s"
        sp = _file_path(case, str(sig_name)) if sig_name else None
        path = case.path
    with open(p, "rb") as f:
        data = f.read()
    sig = None
    if sp:
        with open(sp, "rb") as f:
            sig = f.read()
    res = _verify_bytes(os.path.basename(p), data, sig)
    res["file"] = os.path.basename(p)
    res["signature_file"] = sig_name
    st.audit(path, "signing.verify", actor_of(request), res["file"], {
        "sha256": res["sha256"], "overall": res["overall"], "signature_file": sig_name,
        "signers": [(s.get("signer") or {}).get("subject") for s in res["signatures"]]})
    return res
