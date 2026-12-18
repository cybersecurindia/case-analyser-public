"""E-mail export of selected / tagged / searched e-mails as MBOX + EML (the module name reflects the request for
"PST export"; no PST file is written - see below).

  POST /api/cases/{c}/mail-export   {item_ids? | tag_id? | search?: SearchRequest, include_family?: false,
                                      name?: str} -> {job_id}
  The finished ZIP is `<case>/exports/mail-<stamp>-<job>.zip` (GET /api/cases/{c}/exports/{name}); its SHA-256 is
  in the job result and in the audit log (``export.mail``).

Why not PST: there is no permissively licensed library that *writes* Outlook PST files in Python (libpff /
pypff - used by this tool for reading - is read-only; libpst/readpst only read; Aspose.Email writes PST but is a
commercial closed-source product; writing the undocumented-in-practice NDB/LTP/messaging layers ourselves for court
use without validation against Outlook is not responsible). So the export produces the two open formats that
Outlook and Thunderbird import without conversion tools:

  EML/<custodian>/<NNNNN> <subject>.eml   one RFC 5322 message per e-mail. Drag & drop into an Outlook folder
                                          (or open in Outlook / Windows Mail); from there File > Open & Export >
                                          Import/Export > "Export to a file" creates a PST if one is required.
  MBOX/<custodian>.mbox                   mboxrd mailbox per custodian - Thunderbird (ImportExportTools NG),
                                          Apple Mail, mutt and most review platforms import it.
  manifest.csv                            item ID, virtual path, original SHA-256 / MD5, how the message was
                                          produced, EML file + SHA-256, MBOX file + byte offset.
  README.txt                              the above, the PST limitation and the selection used.

Fidelity: when the stored native of an e-mail is already an RFC 5322 message (.eml, mbox member, PST message as
synthesised at ingest) it is written byte-for-byte, so the EML SHA-256 equals the item's SHA-256 (mode
``native``). Outlook .msg items are rebuilt as RFC 5322 from the indexed headers, body text and the stored
attachment natives (mode ``reconstructed``, header ``X-Case-Analyser-Reconstructed``) - their hash cannot match
the original. Items whose native is not available are listed in the manifest with mode ``unavailable``.
In the MBOX, lines starting with "From " (after any '>') are quoted with one more '>' (mboxrd) and line endings are
LF; the EML files keep the original bytes.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, formataddr

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

router = APIRouter()
MAX_MESSAGES = 200_000
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_FROM_LINE = re.compile(rb"^(>*From )", re.M)
RFC822_MIMES = ("message/rfc822",)


def _safe(name: str, limit: int = 80) -> str:
    s = _UNSAFE.sub("_", name or "").strip(" .") or "untitled"
    return s[:limit].rstrip(" .") or "untitled"


def select_ids(con, body: dict) -> tuple[list[int], dict]:
    from analyser.api.search import QueryError, matching_ids
    ids: list[int] = []
    sel: dict = {}
    if body.get("item_ids") is not None:
        ids += int_list(body.get("item_ids"))
        sel["item_ids"] = len(int_list(body.get("item_ids")))
    if body.get("tag_id") is not None:
        tid = int(body["tag_id"])
        r = con.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Tag not found: {tid}")
        ids += [x[0] for x in con.execute("SELECT item_id FROM item_tags WHERE tag_id=?", (tid,))]
        sel["tag"] = r[0]
    if isinstance(body.get("search"), dict):
        try:
            ids += matching_ids(con, body["search"])
        except QueryError as e:
            raise HTTPException(400, str(e))
        sel["search"] = {k: body["search"].get(k) for k in ("q", "filters") if body["search"].get(k)}
    if not sel:
        raise HTTPException(400, "Provide item_ids, tag_id or search")
    ids = sorted(set(ids))
    if body.get("include_family"):
        fams = set()
        for part in chunks(ids):
            fams |= {r[0] for r in con.execute(f"SELECT family_id FROM items WHERE id IN ({qmarks(len(part))}) "
                                               f"AND family_id IS NOT NULL", part)}
        for part in chunks(sorted(fams)):
            ids += [r[0] for r in con.execute(f"SELECT id FROM items WHERE family_id IN ({qmarks(len(part))})", part)]
        ids = sorted(set(ids))
    emails: list[int] = []
    for part in chunks(ids):
        emails += [r[0] for r in con.execute(f"SELECT item_id FROM emails WHERE item_id IN ({qmarks(len(part))})",
                                             part)]
    sel["selected_items"] = len(ids)
    sel["emails"] = len(emails)
    return sorted(emails)[:MAX_MESSAGES], sel


def _read_native(case: Case, row) -> bytes | None:
    from analyser.api.content import locate, read_range
    try:
        src = locate(case, row)
        if src is None:
            return None
        return read_range(case, src, 0, src[2])
    except Exception:  # noqa: BLE001
        return None


def _looks_rfc822(data: bytes) -> bool:
    head = data[:4096].lstrip()
    return bool(re.match(rb"^[A-Za-z0-9-]{1,76}:", head)) and (b"\n\n" in data or b"\r\n\r\n" in data)


def reconstruct(case: Case, row, em) -> bytes:
    """RFC 5322 message rebuilt from the indexed e-mail fields, text and stored attachment natives."""
    con = case.db
    msg = EmailMessage(policy=policy.SMTP)
    msg["X-Case-Analyser-Reconstructed"] = (f"from item {row['id']} ({row['name']}); original SHA-256 "
                                            f"{row['sha256']}; {TOOL_NAME} {TOOL_VERSION}")
    if em["from_addr"] or em["from_name"]:
        msg["From"] = formataddr((em["from_name"] or "", em["from_addr"] or ""))
    for hdr, key in (("To", "to_addrs"), ("Cc", "cc_addrs"), ("Bcc", "bcc_addrs")):
        v = jloads(em[key], []) or []
        if v:
            msg[hdr] = ", ".join(v)
    if em["subject"]:
        msg["Subject"] = em["subject"]
    if em["sent_at"]:
        msg["Date"] = format_datetime(datetime.fromtimestamp(em["sent_at"], timezone.utc))
    if em["message_id"]:
        msg["Message-ID"] = em["message_id"] if em["message_id"].startswith("<") else f"<{em['message_id']}>"
    if em["in_reply_to"]:
        msg["In-Reply-To"] = em["in_reply_to"]
    r = con.execute("SELECT content FROM fts_items WHERE rowid=?", (row["id"],)).fetchone()
    msg.set_content(r[0] if r and r[0] else "")
    for a in con.execute("SELECT * FROM items WHERE parent_id=? AND is_dir=0 ORDER BY id", (row["id"],)):
        data = _read_native(case, a)
        if data is None:
            continue
        mt = (a["mime"] or "application/octet-stream").split("/", 1)
        if len(mt) != 2:
            mt = ["application", "octet-stream"]
        msg.add_attachment(data, maintype=mt[0], subtype=mt[1], filename=a["name"])
    return msg.as_bytes()


def mbox_entry(data: bytes, sender: str | None, sent_at: float | None) -> bytes:
    """One mboxrd entry: 'From ' separator line, LF line endings, From-quoting, trailing blank line."""
    body = data.replace(b"\r\n", b"\n")
    body = _FROM_LINE.sub(rb">\1", body)
    if not body.endswith(b"\n"):
        body += b"\n"
    when = datetime.fromtimestamp(sent_at or 0, timezone.utc).strftime("%a %b %d %H:%M:%S %Y")
    addr = re.sub(r"\s+", "", sender or "") or "MAILER-DAEMON"
    return f"From {addr} {when}\n".encode("ascii", "replace") + body + b"\n"


README = """E-MAIL EXPORT - {case}
Generated {gen} by {tool}. Messages: {n} ({native} byte-for-byte native, {recon} reconstructed, {unavail} unavailable).
Selection: {sel}

IMPORTANT - FORMAT: this export is NOT an Outlook PST file. No permissively licensed software library can write PST
files reliably, so {tool} does not produce PST. The messages are provided in the open formats every mail client
imports:

  EML/<custodian>/*.eml   One RFC 5322 message per file.
                          Outlook: drag the .eml files onto a folder in the Outlook folder pane (or open them).
                          If a PST is required, create it from Outlook afterwards:
                          File > Open & Export > Import/Export > Export to a file > Outlook Data File (.pst).
  MBOX/<custodian>.mbox   mboxrd mailbox. Thunderbird: ImportExportTools NG > Import mbox file. Apple Mail:
                          File > Import Mailboxes > Files in mbox format.
  manifest.csv            Per message: item ID, virtual path in the case, original SHA-256 / MD5, mode, EML file
                          and its SHA-256, MBOX file and byte offset of the message's "From " line.

Modes: native        = the stored original message bytes, unchanged (EML SHA-256 = original SHA-256).
       reconstructed = Outlook .msg item rebuilt as RFC 5322 from the indexed headers, text and attachments; it is
                       derived data and is marked with the header X-Case-Analyser-Reconstructed.
       unavailable   = the native was not stored in the case and the source was not reachable; listed only.
In the MBOX files line endings are LF and body lines beginning with "From " are quoted with ">" (mboxrd), so MBOX
bytes differ from the EML bytes by design; the EML files are the reference copies.
The SHA-256 of this ZIP is recorded in the case audit log (action export.mail).
"""


def build_export(case: Case, ids: list[int], sel: dict, path: str, actor: str | None = None, progress=None) -> dict:
    con = case.db
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    rows_out = []
    counts = {"native": 0, "reconstructed": 0, "unavailable": 0}
    mboxes: dict[str, int] = {}
    used: set = set()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        mbox_handles: dict[str, object] = {}
        tmpdir = tempfile.mkdtemp(prefix="mbox-", dir=os.path.dirname(path))
        try:
            for n, part in enumerate(chunks(ids, 200)):
                items = {r["id"]: r for r in con.execute(f"SELECT * FROM items WHERE id IN ({qmarks(len(part))})", part)}
                ems = {r["item_id"]: r for r in con.execute(
                    f"SELECT * FROM emails WHERE item_id IN ({qmarks(len(part))})", part)}
                for iid in part:
                    row, em = items[iid], ems[iid]
                    cname = _safe(cust.get(row["custodian_id"]) or "No custodian", 60)
                    data = _read_native(case, row)
                    mode = "native"
                    if data is None:
                        mode = "unavailable"
                    elif not (row["mime"] in RFC822_MIMES or _looks_rfc822(data)):
                        data = reconstruct(case, row, em)
                        mode = "reconstructed"
                    counts[mode] += 1
                    rec = {"item_id": iid, "vpath": row["vpath"], "subject": em["subject"] or "",
                           "from": em["from_addr"] or "", "sent_at_utc": datetime.fromtimestamp(
                               em["sent_at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if em["sent_at"] else "",
                           "custodian": cust.get(row["custodian_id"]) or "", "original_sha256": row["sha256"] or "",
                           "original_md5": row["md5"] or "", "mode": mode, "eml_file": "", "eml_sha256": "",
                           "mbox_file": "", "mbox_offset": ""}
                    if data is not None:
                        base = f"EML/{cname}/{iid:06d} {_safe(em['subject'] or row['name'], 70)}.eml"
                        k = 2
                        while base.lower() in used:
                            base = f"EML/{cname}/{iid:06d}-{k}.eml"
                            k += 1
                        used.add(base.lower())
                        zi = zipfile.ZipInfo(base, date_time=_zip_time(em["sent_at"] or row["mtime"]))
                        zi.compress_type = zipfile.ZIP_DEFLATED
                        z.writestr(zi, data)
                        rec.update(eml_file=base, eml_sha256=hashlib.sha256(data).hexdigest())
                        mname = f"MBOX/{cname}.mbox"
                        if mname not in mbox_handles:
                            mbox_handles[mname] = open(os.path.join(tmpdir, f"{len(mbox_handles)}.mbox"), "w+b")
                            mboxes[mname] = 0
                        entry = mbox_entry(data, em["from_addr"], em["sent_at"])
                        rec.update(mbox_file=mname, mbox_offset=str(mboxes[mname]))
                        mbox_handles[mname].write(entry)
                        mboxes[mname] += len(entry)
                    rows_out.append(rec)
                if progress:
                    progress(len(rows_out))
            mbox_sha = {}
            for mname, fh in mbox_handles.items():
                fh.flush()
                fh.seek(0)
                h = hashlib.sha256()
                for b in iter(lambda: fh.read(1 << 20), b""):
                    h.update(b)
                mbox_sha[mname] = h.hexdigest()
                z.write(fh.name, mname)
        finally:
            for fh in mbox_handles.values():
                fh.close()
            shutil.rmtree(tmpdir, ignore_errors=True)
        out = io.StringIO()
        fields = list(rows_out[0].keys()) if rows_out else ["item_id"]
        wr = csv.DictWriter(out, fieldnames=fields, lineterminator="\r\n")
        wr.writeheader()
        wr.writerows(rows_out)
        z.writestr("manifest.csv", "\ufeff" + out.getvalue())
        ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
        mlines = "\n".join(f"  {k}  SHA-256 {v}" for k, v in sorted(mbox_sha.items()))
        z.writestr("README.txt", README.format(
            case=ci.get("name") or "", gen=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            tool=f"{TOOL_NAME} {TOOL_VERSION}", n=len(rows_out), native=counts["native"],
            recon=counts["reconstructed"], unavail=counts["unavailable"], sel=_sel_text(sel))
            + ("\nMBOX files:\n" + mlines + "\n" if mlines else ""))
    return {"messages": len(rows_out), "counts": counts, "mboxes": [{"file": k, "bytes": mboxes[k],
                                                                      "sha256": mbox_sha[k]} for k in sorted(mboxes)]}


def _sel_text(sel: dict) -> str:
    parts = []
    if sel.get("tag"):
        parts.append(f"tag '{sel['tag']}'")
    if sel.get("item_ids"):
        parts.append(f"{sel['item_ids']} selected item(s)")
    if sel.get("search"):
        parts.append(f"search {sel['search']}")
    parts.append(f"{sel.get('emails', 0)} e-mail(s) among {sel.get('selected_items', 0)} selected item(s)")
    return "; ".join(parts)


def _zip_time(t) -> tuple:
    try:
        d = datetime.fromtimestamp(float(t), timezone.utc) if t else datetime(1980, 1, 1, tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        d = datetime(1980, 1, 1, tzinfo=timezone.utc)
    if d.year < 1980:
        d = datetime(1980, 1, 1, tzinfo=timezone.utc)
    return (d.year, d.month, d.day, d.hour, d.minute, d.second)


def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def export_file(case: Case, ids: list[int], sel: dict, actor: str | None = None, job_id: int | None = None,
                progress=None) -> dict:
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    name = f"mail-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}{f'-{job_id}' if job_id else ''}.zip"
    path = os.path.join(out_dir, name)
    tmp = path + ".tmp"
    try:
        res = build_export(case, ids, sel, tmp, actor, progress)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    sha, size = _sha_file(path), os.path.getsize(path)
    res.update(file=name, sha256=sha, bytes=size, format="mbox+eml")
    case.audit("export.mail", actor=actor, target=name, detail={
        "file": name, "sha256": sha, "bytes": size, "format": "mbox+eml", "messages": res["messages"],
        "counts": res["counts"], "selection": sel, "mboxes": res["mboxes"], "tool_version": TOOL_VERSION})
    case.db.commit()
    return res


def run_job(case_path: str, job_id: int, ids: list[int], sel: dict, actor: str | None):
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="write", started_at=time.time(), pid=os.getpid(),
                        total=len(ids), done=0, message=f"Exporting {len(ids):,} e-mails (MBOX + EML)")

        def progress(n):
            case.job_update(job_id, done=n, message=f"{n:,} / {len(ids):,} e-mails")
        res = export_file(case, ids, sel, actor, job_id, progress)
        case.job_update(job_id, status="done", phase="done", done=len(ids), result=res, finished_at=time.time(),
                        message=f"{res['file']} · {res['messages']:,} e-mails")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                            finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()


@router.post("/cases/{c}/mail-export")
def start(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    body = body or {}
    fmt = str(body.get("format") or "mbox_eml").lower()
    if fmt == "pst":
        raise HTTPException(400, "PST cannot be written: no permissively licensed PST writer exists. Export as "
                                 "MBOX + EML (format 'mbox_eml') and import the EML files into Outlook.")
    if fmt != "mbox_eml":
        raise HTTPException(400, f"Unsupported format: {fmt}")
    with st.ro(c) as case:
        ids, sel = select_ids(case.db, body)
        path = case.path
    if not ids:
        raise HTTPException(400, "No e-mails in the selection")
    with st.rw(path=path) as case:
        job_id = case.job_create("mail_export", {"messages": len(ids), "selection": sel, "format": "mbox+eml"})
    st.start_job_thread(path, job_id, run_job, path, job_id, ids, sel, actor_of(request))
    return {"job_id": job_id, "messages": len(ids)}
