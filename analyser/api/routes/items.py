"""Item detail, children, native content (Range), text, hex, thumbnail."""
from __future__ import annotations

import base64
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from .. import content as cm
from ..items import summarise_rows, summaries_where
from ..search import highlight_offsets
from ..state import actor_of, state_of
from ..util import iso, jloads

router = APIRouter()
TEXT_CAP = 2 * 1024 * 1024
RISKY_MIME = ("text/html", "application/xhtml", "image/svg", "text/xml", "application/xml", "text/javascript",
              "application/javascript", "application/x-javascript")


def _item(con, iid: int):
    r = con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Item not found: {iid}")
    return r


@router.get("/cases/{c}/items/{iid}")
def item_detail(c: str, iid: int, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        r = _item(con, iid)
        d = summarise_rows(con, [r])[0]
        d.update({"md5": r["md5"], "sha1": r["sha1"], "sha256": r["sha256"], "atime": iso(r["atime"]),
                  "stored": bool(r["stored"]), "status_detail": r["status_detail"], "meta": jloads(r["meta"], {}) or {},
                  "lang": r["lang"], "text_len": r["text_len"] or 0})
        d["ancestors"] = [{"id": a[0], "name": a[1], "is_container": bool(a[2])} for a in con.execute(
            "WITH RECURSIVE anc(id, parent_id, name, is_container, lvl) AS ("
            " SELECT id, parent_id, name, is_container, 0 FROM items WHERE id = ?"
            " UNION ALL SELECT i.id, i.parent_id, i.name, i.is_container, anc.lvl + 1 FROM items i"
            " JOIN anc ON i.id = anc.parent_id WHERE anc.lvl < 500)"
            " SELECT id, name, is_container FROM anc ORDER BY lvl DESC", (r["parent_id"],))] \
            if r["parent_id"] is not None else []
        em = con.execute("SELECT * FROM emails WHERE item_id=?", (iid,)).fetchone()
        if em is not None:
            e = dict(d["email"] or {})
            e.update({"cc": jloads(em["cc_addrs"], []) or [], "bcc": jloads(em["bcc_addrs"], []) or [],
                      "message_id": em["message_id"], "in_reply_to": em["in_reply_to"], "thread_id": em["thread_id"],
                      "thread_count": con.execute("SELECT COUNT(*) FROM emails WHERE thread_id=?",
                                                  (em["thread_id"],)).fetchone()[0] if em["thread_id"] is not None
                      else 1})
            d["email"] = e
        d["family"] = summaries_where(con, "i.family_id = ? AND i.id <> ?", (r["family_id"], iid), limit=200) \
            if r["family_id"] is not None else []
        d["duplicates"] = summaries_where(con, "i.sha256 = ? AND i.id <> ? AND i.is_dir = 0", (r["sha256"], iid),
                                          limit=200) if r["sha256"] and not r["is_dir"] else []
        d["near_duplicates"] = summaries_where(con, "i.near_dup_group = ? AND i.id <> ?",
                                               (r["near_dup_group"], iid), limit=50) \
            if r["near_dup_group"] is not None else []
        d["entities"] = [{"id": x[0], "type": x[1], "value": x[2], "display": x[3] or x[2], "count": x[4]}
                         for x in con.execute(
            "SELECT e.id, e.type, e.value, e.display, h.count FROM entity_hits h JOIN entities e ON e.id=h.entity_id "
            "WHERE h.item_id=? ORDER BY e.type, h.count DESC", (iid,))]
        d["keyword_hits"] = [{"keyword_id": x[0], "term": x[1], "list_id": x[2], "list_name": x[3], "count": x[4],
                              "snippet": x[5]} for x in con.execute(
            "SELECT kh.keyword_id, k.term, k.list_id, kl.name, kh.count, kh.snippet FROM keyword_hits kh "
            "JOIN keywords k ON k.id=kh.keyword_id JOIN keyword_lists kl ON kl.id=k.list_id "
            "WHERE kh.item_id=? ORDER BY kl.name, kh.count DESC", (iid,))]
        d["artifact_count"] = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=?", (iid,)).fetchone()[0]
        st.audit(case.path, "item.view", actor_of(request), iid)
        return d


@router.get("/cases/{c}/items/{iid}/children")
def item_children(c: str, iid: int, request: Request, page: int = 1, page_size: int = 100):
    page, page_size = max(1, page), min(1000, max(1, page_size))
    with state_of(request).ro(c) as case:
        _item(case.db, iid)
        total = case.db.execute("SELECT COUNT(*) FROM items WHERE parent_id=?", (iid,)).fetchone()[0]
        items = summaries_where(case.db, "i.parent_id = ?", (iid,),
                                order="(i.is_dir=1 OR i.is_container=1) DESC, i.name COLLATE NOCASE",
                                limit=page_size, offset=(page - 1) * page_size)
        return {"total": total, "items": items}


def _disposition(kind: str, name: str) -> str:
    ascii_name = cm.safe_filename(name).encode("ascii", "replace").decode().replace("?", "_")
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name or 'file', safe='')}"


@router.get("/cases/{c}/items/{iid}/content")
def item_content(c: str, iid: int, request: Request, download: int = 0):
    st = state_of(request)
    with st.ro(c) as case:
        r = _item(case.db, iid)
        src = cm.require(case, r)
        case_path = case.path
        name, mime, sha = r["name"], r["mime"], r["sha256"]
    size = src[2]
    rng = cm.parse_range(request.headers.get("range"), size)
    start, end = rng if rng else (0, size)
    media = mime or "application/octet-stream"
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start), "X-Content-Type-Options": "nosniff",
               "Content-Encoding": "identity",
               "Cache-Control": "private, max-age=3600"}
    if sha:
        headers["ETag"] = f'"{sha}"'
    if download:
        headers["Content-Disposition"] = _disposition("attachment", name)
        st.audit(case_path, "item.export", actor_of(request), iid, {"name": name, "sha256": sha, "bytes": size})
    else:
        headers["Content-Disposition"] = _disposition("inline", name)
        if media.lower().startswith(RISKY_MIME):
            headers["Content-Security-Policy"] = ("sandbox; default-src 'none'; img-src data:; "
                                                  "style-src 'unsafe-inline'")
    status = 200
    if rng:
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=media)
    return StreamingResponse(cm.iter_range(case_path, src, start, end), status_code=status, headers=headers,
                             media_type=media)


@router.get("/cases/{c}/items/{iid}/text")
def item_text(c: str, iid: int, request: Request, q: str | None = None):
    with state_of(request).ro(c) as case:
        _item(case.db, iid)
        r = case.db.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    text = (r[0] if r else None) or ""
    length = len(text)
    truncated = length > TEXT_CAP
    if truncated:
        text = text[:TEXT_CAP]
    return {"text": text, "length": length, "truncated": truncated,
            "highlights": highlight_offsets(text, q) if q else []}


@router.get("/cases/{c}/items/{iid}/hex")
def item_hex(c: str, iid: int, request: Request, offset: int = 0, length: int = 4096):
    offset = max(0, offset)
    length = min(65536, max(1, length))
    with state_of(request).ro(c) as case:
        r = _item(case.db, iid)
        src = cm.require(case, r)
        total = src[2]
        data = cm.read_range(case, src, offset, min(total, offset + length)) if offset < total else b""
    return {"offset": offset, "length": len(data), "total": total, "data_b64": base64.b64encode(data).decode()}


@router.get("/cases/{c}/items/{iid}/thumb")
def item_thumb(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT thumb_sha256 FROM items WHERE id=?", (iid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Item not found: {iid}")
        if not r[0] or not case.cas.has(r[0]):
            raise HTTPException(404, "No thumbnail")
        data = case.cas.read(r[0])
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

