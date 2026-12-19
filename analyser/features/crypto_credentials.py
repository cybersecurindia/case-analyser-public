"""Encryption & Credentials (docs/validation/crypto-credentials.md) — Magnet AXIOM "Encryption & Credentials" parity.

Read side (GET, works on read-only / portable cases):
  GET /api/cases/{c}/crypto/summary          counts per crypto artifact family + the anti-forensics card
  GET /api/cases/{c}/crypto/encrypted-files  unified "Encrypted files" list (reason + how it could be opened)
  GET /api/cases/{c}/crypto/recovery-keys    BitLocker recovery / .BEK keys found IN the evidence (masked)
  GET /api/cases/{c}/crypto/credentials      Credential Manager / Vault / keychain / Wi-Fi / browser logins
  GET /api/cases/{c}/crypto/tools            encryption & anti-forensics tools correlated from existing artifacts

Examiner actions:
  POST /api/cases/{c}/crypto/recovery-keys/{artifact_id}/use   add a found key to the case BitLocker unlock-key
                                                               store (audited; NEVER automatic). Blocked on
                                                               read-only cases.
  POST /api/cases/{c}/crypto/decrypt        decrypt one credential / Wi-Fi key / saved login with a password the
                                            examiner supplies in the request (from the lawfully obtained case
                                            password list). The password is NEVER stored; every decryption is
                                            audited; the plaintext obeys the include_secrets option.

Legal / ethical note: secrets are masked by default (SHA-256 + length). A value is only ever revealed when the
examiner enabled ``include_secrets`` at processing, or supplies a password for the decrypt action — i.e. with a
password the investigation lawfully holds. Nothing here brute-forces; a password is tried only if the examiner
provides it. The anti-forensics correlation is an INVESTIGATIVE AID: presence of a tool is not proof of its use.

Finalise: anti-forensics tool correlation (crypto.tool artifacts) from the artifacts the engine already parsed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from importlib import resources

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of

router = APIRouter()

# crypto artifact families
FAMILIES = ("crypto.recovery_key", "crypto.credential", "crypto.dpapi_masterkey", "crypto.wifi",
            "crypto.browser_login", "crypto.tool")
# artifacts that evidence program presence / execution, scanned for anti-forensics correlation
PRESENCE_TYPES = ("win.program.installed", "win.prefetch", "win.amcache", "win.shimcache", "win.bam",
                  "win.userassist", "win.autorun", "win.lnk", "win.jumplist", "win.srum.app", "program.install",
                  "phone.app")
PRESENCE_EVIDENCE = {"win.program.installed": "installed", "win.autorun": "autostart", "win.prefetch": "executed",
                     "win.amcache": "present/executed", "win.shimcache": "present", "win.bam": "executed",
                     "win.userassist": "executed", "win.lnk": "shortcut", "win.jumplist": "recent use",
                     "win.srum.app": "resource use", "program.install": "installed", "phone.app": "installed"}
MAX_SCAN = 500_000


# ============================================================================ catalogue
_CATALOGUE = None


def catalogue() -> dict:
    global _CATALOGUE
    if _CATALOGUE is None:
        with resources.files("analyser.data").joinpath("antiforensics_tools.json").open("r", encoding="utf-8") as f:
            _CATALOGUE = json.load(f)
    return _CATALOGUE


def _tool_matchers(cat: dict) -> list[tuple[dict, re.Pattern]]:
    out = []
    for t in cat.get("tools", []):
        toks = [re.escape(x.lower()) for x in (t.get("names", []) + t.get("exes", []) + t.get("packages", [])) if x]
        if not toks:
            continue
        out.append((t, re.compile("|".join(toks))))
    return out


# ============================================================================ helpers
def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _ev_clause(evidence_id, alias="i") -> tuple[str, list]:
    return (f" AND {alias}.evidence_id = ?", [evidence_id]) if evidence_id else ("", [])


def _flatten(data: dict) -> str:
    from analyser.ingest.job import flatten
    return flatten(data)


# ============================================================================ anti-forensics correlation (finalise)
def correlate_tools(case, actor=None) -> dict:
    """Scan already-parsed presence/execution artifacts for known encryption / anti-forensics tools and (re)write
    ``crypto.tool`` artifacts. Idempotent: removes the previous run's crypto.tool artifacts first."""
    db = case.db
    matchers = _tool_matchers(catalogue())
    # clear previous correlation output
    old = [r[0] for r in db.execute("SELECT id FROM artifacts WHERE type='crypto.tool' AND locator LIKE 'tool:corr:%'")]
    for i in range(0, len(old), 500):
        part = old[i:i + 500]
        q = ",".join("?" * len(part))
        db.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({q})", part)
        db.execute(f"DELETE FROM artifacts WHERE id IN ({q})", part)
    # found[(evidence_id, tool)] = {category, evidence:set, ts:[], items:set, examples:[]}
    found: dict = {}
    types_q = ",".join("?" * len(PRESENCE_TYPES))
    rows = db.execute(
        f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, i.evidence_id FROM artifacts a "
        f"JOIN items i ON i.id = a.item_id WHERE a.type IN ({types_q}) LIMIT ?",
        [*PRESENCE_TYPES, MAX_SCAN])
    for aid, item_id, typ, ts, title, data, ev in rows:
        hay = ((title or "") + " " + (data or "")).lower()
        for tool, rx in matchers:
            if not rx.search(hay):
                continue
            key = (ev, tool["tool"])
            rec = found.setdefault(key, {"category": tool["category"], "evidence": set(), "ts": [],
                                         "items": set(), "examples": [], "note": tool.get("note")})
            rec["evidence"].add(PRESENCE_EVIDENCE.get(typ, typ))
            if ts:
                rec["ts"].append(ts)
            rec["items"].add(item_id)
            if len(rec["examples"]) < 8:
                rec["examples"].append({"type": typ, "title": (title or "")[:160], "ts": ts})
    cat_labels = catalogue().get("categories", {})
    n = 0
    for (ev, tool), rec in sorted(found.items(), key=lambda kv: kv[0][1]):
        item_id = sorted(rec["items"])[0]
        tslist = sorted(t for t in rec["ts"] if t)
        d = {"tool": tool, "category": rec["category"], "category_label": cat_labels.get(rec["category"], rec["category"]),
             "evidence_of": sorted(rec["evidence"]), "first_seen": tslist[0] if tslist else None,
             "last_seen": tslist[-1] if tslist else None, "artifact_count": len(rec["examples"]),
             "examples": rec["examples"], "evidence_id": ev,
             "disclaimer": "Investigative aid: presence of this tool is not proof it was used to destroy or hide "
                           "evidence. Many of these tools have legitimate uses."}
        if rec["note"]:
            d["note"] = rec["note"]
        title = f"{tool} ({d['category_label']}): {', '.join(d['evidence_of'])}"
        body = _flatten(d)
        aid = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (item_id, "crypto.tool", "Executable", d["last_seen"], title[:300],
                          json.dumps(d, ensure_ascii=False), f"tool:corr:{ev}:{tool}")).lastrowid
        db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, title[:300], body))
        n += 1
    if n:
        case.audit("crypto.tools_correlated", actor, None, {"tools": n})
    return {"tools": n}


def scan_recovery_keys(case, actor=None) -> dict:
    """Find BitLocker recovery keys written to text we already extracted — saved *.TXT key files, keys printed to
    PDF, pasted into a document or an email. (The .BEK binary startup keys are caught by the parser at ingest.)
    Idempotent: removes the previous text-scan recovery keys first."""
    from analyser.extract.parsers.windows import recovery_keys as RK
    db = case.db
    old = [r[0] for r in db.execute("SELECT id FROM artifacts WHERE type='crypto.recovery_key' AND "
                                    "locator LIKE 'win:recovery_key:text:%'")]
    for i in range(0, len(old), 500):
        part = old[i:i + 500]
        qm = ",".join("?" * len(part))
        db.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({qm})", part)
        db.execute(f"DELETE FROM artifacts WHERE id IN ({qm})", part)
    inc_cache: dict = {}
    n = 0
    try:
        rows = db.execute("SELECT i.id, i.name, i.evidence_id, f.content FROM fts_items f JOIN items i ON "
                          "i.id = f.rowid WHERE fts_items MATCH 'bitlocker recovery' LIMIT 5000").fetchall()
    except Exception:  # noqa: BLE001 - FTS query form not available
        return {"recovery_keys_in_text": 0}
    for item_id, name, ev, content in rows:
        if not content:
            continue
        inc = inc_cache.get(ev)
        if inc is None:
            inc = inc_cache[ev] = _include_secrets(case, ev)
        for idx, a in enumerate(RK.scan_text(content, name or "", include_secrets=inc)):
            body = _flatten(a["data"])
            aid = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                             "VALUES (?,?,?,?,?,?,?)",
                             (item_id, a["type"], a["category"], a["ts"], a["title"],
                              json.dumps(a["data"], ensure_ascii=False),
                              f"win:recovery_key:text:{item_id}:{idx}")).lastrowid
            db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, a["title"] or "", body))
            n += 1
    if n:
        case.audit("crypto.recovery_keys_scanned", actor, None, {"keys": n})
    return {"recovery_keys_in_text": n}


def on_ingest_finalise(case, actor):
    out = {}
    try:
        out.update(correlate_tools(case, actor))
    except Exception:  # noqa: BLE001 - finalise must never fail the ingest
        pass
    try:
        out.update(scan_recovery_keys(case, actor))
    except Exception:  # noqa: BLE001
        pass
    return out if (out.get("tools") or out.get("recovery_keys_in_text")) else None


# ============================================================================ read endpoints
@router.get("/cases/{c}/crypto/summary")
def summary(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        ec, ep = _ev_clause(evidence_id)
        counts = {}
        for r in case.db.execute(
                f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id=a.item_id "
                f"WHERE a.type IN ({','.join('?'*len(FAMILIES))}){ec} GROUP BY a.type",
                [*FAMILIES, *ep]):
            counts[r[0]] = r[1]
        tools = [_d(r[0]) for r in case.db.execute(
            f"SELECT data FROM artifacts a JOIN items i ON i.id=a.item_id WHERE a.type='crypto.tool'{ec} "
            f"ORDER BY a.ts DESC NULLS LAST", ep)]
        by_cat: dict = {}
        for t in tools:
            by_cat.setdefault(t.get("category_label") or t.get("category") or "other", []).append(t.get("tool"))
        enc = _encrypted_count(case, evidence_id)
        return {"counts": counts, "encrypted_files": enc, "anti_forensics": {"total": len(tools), "by_category": by_cat},
                "note": "Secrets are masked by default (include_secrets stores values). Tool presence is an "
                        "investigative aid, not proof of use."}


@router.get("/cases/{c}/crypto/tools")
def tools(c: str, request: Request, evidence_id: int | None = None, category: str | None = None):
    with state_of(request).ro(c) as case:
        ec, ep = _ev_clause(evidence_id)
        out = []
        for r in case.db.execute(
                f"SELECT a.id, a.data FROM artifacts a JOIN items i ON i.id=a.item_id "
                f"WHERE a.type='crypto.tool'{ec} ORDER BY a.title", ep):
            d = _d(r[1])
            if category and d.get("category") != category:
                continue
            d["artifact_id"] = r[0]
            out.append(d)
        return {"tools": out, "catalogue_version": catalogue().get("catalogue_version"),
                "categories": catalogue().get("categories", {})}


@router.get("/cases/{c}/crypto/recovery-keys")
def recovery_keys(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        ec, ep = _ev_clause(evidence_id)
        out = []
        for r in case.db.execute(
                f"SELECT a.id, a.title, a.data, i.name, i.id FROM artifacts a JOIN items i ON i.id=a.item_id "
                f"WHERE a.type='crypto.recovery_key'{ec} ORDER BY a.id", ep):
            d = _d(r[2])
            out.append({"artifact_id": r[0], "title": r[1], "key_id": d.get("key_id"),
                        "protector": d.get("protector"), "source_kind": d.get("source_kind"),
                        "recovery_key": d.get("recovery_key"), "key_sha256": d.get("key_sha256"),
                        "file": r[3], "item_id": r[4]})
        used = {r[0] for r in case.db.execute("SELECT key_sha256 FROM crypto_unlock_keys")} \
            if _has_table(case, "crypto_unlock_keys") else set()
        for o in out:
            o["in_unlock_store"] = o["key_sha256"] in used
        return {"recovery_keys": out,
                "note": "Keys found inside the evidence. Use one to unlock other BitLocker volumes only by the "
                        "explicit 'use' action (audited); it is never applied automatically."}


@router.get("/cases/{c}/crypto/credentials")
def credentials(c: str, request: Request, evidence_id: int | None = None, kind: str | None = None,
                q: str | None = None, page: int = 1, page_size: int = 200):
    with state_of(request).ro(c) as case:
        ec, ep = _ev_clause(evidence_id)
        types = ("crypto.credential", "crypto.wifi", "crypto.browser_login", "crypto.dpapi_masterkey")
        where = f"a.type IN ({','.join('?'*len(types))}){ec}"
        params = [*types, *ep]
        if q:
            where += " AND (a.title LIKE ? OR a.data LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        page = max(1, page); page_size = max(1, min(1000, page_size))
        total = case.db.execute(f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id=a.item_id WHERE {where}",
                                params).fetchone()[0]
        out = []
        for r in case.db.execute(
                f"SELECT a.id, a.type, a.ts, a.title, a.data, i.name, i.id FROM artifacts a "
                f"JOIN items i ON i.id=a.item_id WHERE {where} ORDER BY a.id LIMIT ? OFFSET ?",
                [*params, page_size, (page - 1) * page_size]):
            d = _d(r[4])
            if kind and d.get("kind") != kind:
                continue
            out.append({"artifact_id": r[0], "type": r[1], "ts": r[2], "title": r[3], "data": d,
                        "file": r[5], "item_id": r[6]})
        return {"credentials": out, "total": total, "page": page, "page_size": page_size}


# ============================================================================ encrypted files (unified list)
_ENC_HINTS = {
    "pdf": "PDF password (try the case password list, or the user's known passwords).",
    "ooxml-enc": "Office password (case password list).",
    "zip": "Archive password (case password list); AES or ZipCrypto.",
    "7z": "7-Zip password (case password list).",
    "rar": "RAR password (case password list).",
}


def _encrypted_count(case, evidence_id) -> dict:
    ec, ep = _ev_clause(evidence_id)
    row = case.db.execute(f"SELECT COUNT(*) FROM items i WHERE i.status='encrypted'{ec}", ep).fetchone()
    return {"items": row[0] if row else 0}


@router.get("/cases/{c}/crypto/encrypted-files")
def encrypted_files(c: str, request: Request, evidence_id: int | None = None, q: str | None = None,
                    page: int = 1, page_size: int = 200):
    """Every item the engine marked encrypted, unified with a reason and how it could be opened."""
    with state_of(request).ro(c) as case:
        ec, ep = _ev_clause(evidence_id)
        where = "i.status='encrypted'" + ec
        params = list(ep)
        if q:
            where += " AND (i.name LIKE ? OR i.vpath LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        page = max(1, page); page_size = max(1, min(1000, page_size))
        total = case.db.execute(f"SELECT COUNT(*) FROM items i WHERE {where}", params).fetchone()[0]
        # facet by detected type
        facets: dict = {}
        for r in case.db.execute(f"SELECT COALESCE(i.ext,'?'), COUNT(*) FROM items i WHERE {where} GROUP BY i.ext",
                                 params):
            facets[r[0] or "?"] = r[1]
        out = []
        for r in case.db.execute(
                f"SELECT i.id, i.name, i.vpath, i.ext, i.mime, i.status_detail, i.size FROM items i "
                f"WHERE {where} ORDER BY i.id LIMIT ? OFFSET ?", [*params, page_size, (page - 1) * page_size]):
            ext = (r[3] or "").lower()
            out.append({"item_id": r[0], "name": r[1], "vpath": r[2], "ext": ext, "mime": r[4], "size": r[6],
                        "reason": r[5] or "encrypted content",
                        "how_to_open": _ENC_HINTS.get(ext, "Supply the password / key at processing (case password "
                                                           "list); for containers, mount with the recovery key.")})
        return {"files": out, "total": total, "page": page, "page_size": page_size, "facets": facets,
                "note": "Reasons are from the extraction engine (password-protected documents / archives, EFS, "
                        "BitLocker To Go, high-entropy containers). Opening needs a lawfully obtained password/key."}


# ============================================================================ examiner actions
def _has_table(case, name: str) -> bool:
    try:
        case.db.execute(f"SELECT 1 FROM {name} LIMIT 1")
        return True
    except Exception:  # noqa: BLE001
        return False


@router.post("/cases/{c}/crypto/recovery-keys/{artifact_id}/use")
def use_recovery_key(c: str, artifact_id: int, request: Request, body: dict = Body(default={})):
    """Record the examiner's decision to use a recovery/startup key found in the evidence as a case BitLocker
    unlock key. Audited; never automatic. (To actually unlock volumes, re-process the image with this key in the
    BitLocker keys list; this store makes the decision explicit and reproducible.)"""
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id=a.item_id "
                            "WHERE a.id=? AND a.type='crypto.recovery_key'", (artifact_id,)).fetchone()
        if not r:
            raise HTTPException(404, "recovery key artifact not found")
        d = _d(r[0])
        sha = d.get("key_sha256")
        if not sha:
            raise HTTPException(422, "artifact has no key hash")
        value = d.get("recovery_key")
        stored_value = value if value and not str(value).startswith(("[secret", "[masked", "[binary")) else None
        kind = "bek" if d.get("source_kind") == "bek_file" else "recovery_password"
        try:
            case.db.execute(
                "INSERT OR IGNORE INTO crypto_unlock_keys(evidence_id, artifact_id, key_id, kind, key_sha256, "
                "key_value, added_by, added_at, note) VALUES (?,?,?,?,?,?,?,?,?)",
                (r[1], artifact_id, d.get("key_id"), kind, sha, stored_value, actor, time.time(),
                 (body or {}).get("note")))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"could not store key: {type(e).__name__}")
        case.audit("crypto.recovery_key_added_to_unlock_store", actor, artifact_id,
                   {"key_id": d.get("key_id"), "kind": kind, "key_sha256": sha, "value_stored": bool(stored_value)})
        return {"ok": True, "key_sha256": sha, "value_stored": bool(stored_value),
                "note": "Added to the case BitLocker unlock-key store (audited). Re-process the relevant image with "
                        "this key in the BitLocker keys list to unlock other volumes; it is never applied "
                        "automatically."}


@router.post("/cases/{c}/crypto/decrypt")
def decrypt(c: str, request: Request, body: dict = Body(...)):
    """Decrypt ONE credential / Wi-Fi key / saved login using a password the examiner supplies from the case
    password list. The password is never stored; the decryption is audited; the plaintext obeys include_secrets."""
    from analyser.extract.parsers.windows import credentials as C, dpapi as D
    actor = actor_of(request)
    artifact_id = body.get("artifact_id")
    password = body.get("password")
    reveal = bool(body.get("reveal"))
    if not artifact_id or not isinstance(password, str) or not password:
        raise HTTPException(422, "artifact_id and password are required")
    st = state_of(request)
    with st.ro(c) as case:
        cpath = case.path
        row = case.db.execute("SELECT a.type, a.data, i.evidence_id, i.id, i.sha256 FROM artifacts a "
                              "JOIN items i ON i.id=a.item_id WHERE a.id=?", (artifact_id,)).fetchone()
        if not row:
            raise HTTPException(404, "artifact not found")
        atype, data, ev, item_id, sha256 = row
        d = _d(data)
        inc = reveal and _include_secrets(case, ev)
        try:
            out = _do_decrypt(case, atype, d, item_id, sha256, ev, password, inc, C, D)
        except _Unsupported as e:
            st.audit(cpath, "crypto.decrypt_unsupported", actor, artifact_id, {"reason": str(e)})
            return {"ok": False, "unsupported": True, "reason": str(e)}
        if out is None:
            st.audit(cpath, "crypto.decrypt_failed", actor, artifact_id, {"type": atype})
            return {"ok": False, "reason": "password did not decrypt this item (wrong password or missing master key)"}
        st.audit(cpath, "crypto.decrypt", actor, artifact_id,
                 {"type": atype, "revealed": inc, "fields": sorted(out.keys())})
        return {"ok": True, "revealed": inc, "result": out,
                "note": "Decrypted with an examiner-supplied password (not stored). "
                        + ("Values shown (include_secrets)." if inc else "Values masked; set reveal with "
                           "include_secrets enabled to show them.")}


class _Unsupported(Exception):
    pass


def _include_secrets(case, evidence_id) -> bool:
    try:
        r = case.db.execute("SELECT options FROM evidence WHERE id=?", (evidence_id,)).fetchone()
        o = json.loads(r[0] or "{}") if r else {}
        return bool(o.get("include_secrets"))
    except Exception:  # noqa: BLE001
        return False


def _mask_out(value: bytes, inc: bool) -> dict:
    out = {"sha256": hashlib.sha256(value).hexdigest(), "length": len(value)}
    if inc:
        try:
            out["value"] = value.decode("utf-16-le").rstrip("\x00") if b"\x00" in value[:2] else value.decode("utf-8")
        except UnicodeDecodeError:
            out["value"] = base64.b64encode(value).decode()
    else:
        out["value"] = C_SECRET_MASK
    return out


C_SECRET_MASK = "[masked: enable include_secrets and pass reveal=true]"


def _masterkeys_for(case, evidence_id: int) -> dict:
    """{guid: (item_id, sha256, data_dict)} for every DPAPI master key in the evidence."""
    out = {}
    ec, ep = _ev_clause(evidence_id)
    for r in case.db.execute(
            f"SELECT a.data, i.id, i.sha256 FROM artifacts a JOIN items i ON i.id=a.item_id "
            f"WHERE a.type='crypto.dpapi_masterkey'{ec}", ep):
        d = _d(r[0])
        if d.get("guid"):
            out[d["guid"].lower()] = (r[1], r[2], d)
    return out


def _unlock_masterkey(case, mk_entry, password: str, D):
    item_id, sha256, meta = mk_entry
    if not sha256 or not case.cas.has(sha256):
        return None
    raw = case.cas.read(sha256, 0, None)
    mkf = D.parse_masterkey_file(raw)
    if mkf is None:
        return None
    sid = meta.get("sid")
    if not sid:
        return None
    prekey = D.derive_prekey_sha1(password, sid)
    return D.decrypt_masterkey(mkf, prekey)


def _do_decrypt(case, atype, d, item_id, sha256, ev, password, inc, C, D):
    kind = d.get("kind")
    mks = _masterkeys_for(case, ev)
    if atype == "crypto.credential" and kind == "credential_manager":
        if not case.cas.has(sha256 or ""):
            raise _Unsupported("native bytes not stored for this credential")
        raw = case.cas.read(sha256, 0, None)
        blob = D.parse_blob(raw[8:]) if len(raw) > 8 else None
        if blob is None:
            raise _Unsupported("not a recognisable Credential Manager DPAPI blob")
        mk_entry = mks.get(blob.mk_guid.lower())
        if not mk_entry:
            raise _Unsupported(f"the master key {blob.mk_guid} that protects this credential was not found in the evidence")
        mkey = _unlock_masterkey(case, mk_entry, password, D)
        if mkey is None:
            return None
        pt = D.decrypt_blob(blob, mkey)
        if pt is None:
            return None
        parsed = C.decrypt_credential_struct(pt)
        res = {k: v for k, v in parsed.items() if k not in ("secret",)}
        secret = parsed.get("secret")
        if secret:
            res["secret"] = _mask_out(secret.encode("utf-16-le") if isinstance(secret, str) else secret, inc)
        return res
    if atype == "crypto.wifi":
        raise _Unsupported("Wi-Fi keys are protected by the SYSTEM DPAPI master key and the DPAPI_SYSTEM LSA secret "
                           "(SECURITY hive). Supplying a user password cannot decrypt them; SYSTEM-key decryption "
                           "from the hives is not yet implemented.")
    if atype == "crypto.browser_login":
        scheme = (d.get("password_scheme") or "").lower()
        if "v20" in scheme or "app-bound" in scheme:
            raise _Unsupported("Chromium v20 app-bound encryption is unsupported (the key is bound to the machine "
                               "via a system service).")
        raise _Unsupported("Chromium login decryption needs the Local State os_crypt key unlocked via the user "
                           "DPAPI master key; use the Local State 'crypto.credential' artifact and the same "
                           "password. Direct per-login decryption from this artifact is not yet wired.")
    raise _Unsupported(f"decryption is not supported for {atype} / {kind}")
