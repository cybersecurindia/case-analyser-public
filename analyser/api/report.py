"""Self-contained printable HTML report (case summary, evidence, totals, tagged items with hashes)."""
from __future__ import annotations

import html
import time

from analyser.core.case import TOOL_NAME, TOOL_VERSION
from analyser.core.categories import GROUP_OF

from .util import human_size, iso, qmarks

MAX_ROWS = 5000

CSS = """
body{font:13px/1.45 -apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111;margin:32px;max-width:1200px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px;border-bottom:2px solid #1f3a5f;padding-bottom:3px;color:#1f3a5f}
.meta{color:#555;margin-bottom:16px}table{border-collapse:collapse;width:100%;margin:6px 0 12px}
th,td{border:1px solid #ccc;padding:4px 6px;text-align:left;vertical-align:top}th{background:#eef2f7}
td.num{text-align:right;white-space:nowrap}.mono{font-family:Consolas,Menlo,monospace;font-size:11px;word-break:break-all}
.kpis{display:flex;flex-wrap:wrap;gap:10px}.kpi{border:1px solid #ccc;border-radius:6px;padding:8px 12px;min-width:110px}
.kpi b{display:block;font-size:18px}.tag{display:inline-block;border-radius:3px;padding:0 5px;margin:1px;background:#e5e7eb;font-size:11px}
footer{margin-top:30px;color:#777;font-size:11px}@media print{body{margin:10mm}h2{page-break-after:avoid}tr{page-break-inside:avoid}}
"""


def e(x) -> str:
    return html.escape("" if x is None else str(x))


def build_report(con, title: str | None = None, tag_id: int | None = None, item_ids: list[int] | None = None,
                 actor: str | None = None) -> str:
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    case_name = info.get("name", "Case")
    title = title or f"Examination report — {case_name}"
    tot = con.execute(
        "SELECT SUM(is_dir=0), SUM(is_dir=0 AND is_container=0), SUM(is_container=1 AND is_dir=0), SUM(is_dir=1), "
        "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth=0 THEN size END),0), SUM(is_duplicate=1) FROM items"
    ).fetchone()
    n_email = con.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
    n_art = con.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    n_ent = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    n_tagged = con.execute("SELECT COUNT(DISTINCT item_id) FROM item_tags").fetchone()[0]
    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{e(title)}</title><style>{CSS}</style></head><body>",
           f"<h1>{e(title)}</h1>",
           f"<div class='meta'>Case: <b>{e(case_name)}</b> · Examiner: {e(info.get('examiner') or actor or '—')} · "
           f"Generated: {e(iso(time.time()))} · {e(TOOL_NAME)} {e(TOOL_VERSION)}</div>"]
    if info.get("description"):
        out.append(f"<p>{e(info['description'])}</p>")
    kp = [("Items", tot[0]), ("Files", tot[1]), ("Containers", tot[2]), ("Folders", tot[3]),
          ("Evidence size", human_size(tot[4])), ("Emails", n_email), ("Artifacts", n_art), ("Entities", n_ent),
          ("Duplicates", tot[5]), ("Tagged", n_tagged)]
    out.append("<h2>Summary</h2><div class='kpis'>" + "".join(
        f"<div class='kpi'><b>{e(v if v is not None else 0)}</b>{e(k)}</div>" for k, v in kp) + "</div>")

    out.append("<h2>Evidence</h2><table><tr><th>#</th><th>Label</th><th>Source path</th><th>Custodian</th>"
               "<th>Added</th><th>Status</th><th>Items</th><th>Size</th><th>Manifest SHA-256</th></tr>")
    for r in con.execute("SELECT ev.*, c.name AS cust FROM evidence ev LEFT JOIN custodians c ON c.id=ev.custodian_id "
                         "ORDER BY ev.id"):
        out.append(f"<tr><td>{r['id']}</td><td>{e(r['label'])}</td><td class='mono'>{e(r['source_root'])}</td>"
                   f"<td>{e(r['cust'])}</td><td>{e(iso(r['added_at']))}</td><td>{e(r['status'])}</td>"
                   f"<td class='num'>{e(r['item_count'])}</td><td class='num'>{e(human_size(r['total_bytes']))}</td>"
                   f"<td class='mono'>{e(r['manifest_sha256'])}</td></tr>")
    out.append("</table>")

    out.append("<h2>Categories</h2><table><tr><th>Group</th><th>Category</th><th>Items</th><th>Size</th></tr>")
    for cat, n, b in con.execute("SELECT category, COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0 "
                                 "GROUP BY category ORDER BY 2 DESC"):
        out.append(f"<tr><td>{e(GROUP_OF.get(cat, 'Other'))}</td><td>{e(cat)}</td><td class='num'>{n}</td>"
                   f"<td class='num'>{e(human_size(b))}</td></tr>")
    out.append("</table>")

    # items section
    if item_ids is not None:
        heading = f"Exported items ({len(item_ids)})"
        ids = item_ids[:MAX_ROWS]
    else:
        if tag_id is not None:
            t = con.execute("SELECT name FROM tags WHERE id=?", (tag_id,)).fetchone()
            heading = f"Items tagged “{t[0] if t else tag_id}”"
            ids = [r[0] for r in con.execute(
                "SELECT DISTINCT item_id FROM item_tags WHERE tag_id=? ORDER BY item_id LIMIT ?", (tag_id, MAX_ROWS))]
        else:
            heading = "Tagged items"
            ids = [r[0] for r in con.execute(
                "SELECT DISTINCT item_id FROM item_tags ORDER BY item_id LIMIT ?", (MAX_ROWS,))]
        heading += f" ({len(ids)})"
    out.append(f"<h2>{e(heading)}</h2>")
    if not ids:
        out.append("<p><i>No items.</i></p>")
    else:
        out.append("<table><tr><th>ID</th><th>Name / path</th><th>Category</th><th>Size</th><th>Date</th>"
                   "<th>Custodian</th><th>Hashes</th><th>Tags / notes</th></tr>")
        tags: dict[int, list] = {}
        rows: dict[int, object] = {}
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            for r in con.execute(
                    f"SELECT it.item_id, t.name, it.note FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                    f"WHERE it.item_id IN ({qmarks(len(part))})", part):
                tags.setdefault(r[0], []).append((r[1], r[2]))
            for r in con.execute(
                    f"SELECT i.*, c.name AS cust FROM items i LEFT JOIN custodians c ON c.id=i.custodian_id "
                    f"WHERE i.id IN ({qmarks(len(part))})", part):
                rows[r["id"]] = r
        for iid in ids:
            r = rows.get(iid)
            if r is None:
                continue
            tg = "".join(f"<span class='tag'>{e(n)}</span>" + (f" {e(note)}" if note else "")
                         for n, note in tags.get(iid, []))
            date = iso(r["doc_time"] or r["mtime"])
            out.append(
                f"<tr><td>{iid}</td><td><b>{e(r['name'])}</b><div class='mono'>{e(r['vpath'])}</div></td>"
                f"<td>{e(r['category'])}</td><td class='num'>{e(human_size(r['size']))}</td><td>{e(date)}</td>"
                f"<td>{e(r['cust'])}</td><td class='mono'>MD5 {e(r['md5'] or '—')}<br>SHA-256 {e(r['sha256'] or '—')}"
                f"</td><td>{tg}</td></tr>")
        out.append("</table>")
    out.append(f"<footer>Generated by {e(TOOL_NAME)} {e(TOOL_VERSION)}. Hash values are computed at ingest from the "
               f"original logical files; natives are preserved in the case store and can be re-verified.</footer>")
    out.append("</body></html>")
    return "".join(out)
