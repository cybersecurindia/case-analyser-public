"""Self-contained offline HTML pages of the data export: chat view (bubbles) and record tables, split into pages of
``page_size`` rows with first / previous / next / last navigation. No scripts, no remote resources: inline CSS
only; attachments are linked by relative path (``attachments/<file>``) next to the page."""
from __future__ import annotations

import os
from urllib.parse import quote

from .common import esc


def href(rel: str) -> str:
    """Relative link to a file next to the page (percent-encoded: names may hold spaces, #, %, Indic text)."""
    return esc(quote(rel.replace(os.sep, "/"), safe="/"))

PAGE_SIZE = 5000

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1b2430;--muted:#5b6675;--line:#d9dee5;--in:#ffffff;--out:#dcf3e3;
--sys:#eef1f5;--acc:#1b3a5c;--del:#b3261e;--delbg:#fdecea;--star:#b7791f;--tag:#e8eef7}
@media (prefers-color-scheme:dark){:root{--bg:#11151a;--card:#1a2027;--ink:#e6e9ee;--muted:#9aa4b1;
--line:#2c343e;--in:#1f262e;--out:#1d3a2a;--sys:#232a33;--acc:#9cc2ff;--del:#ff8a80;--delbg:#3a1f1f;
--star:#f2c14e;--tag:#25303d}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 "Segoe UI","Nirmala UI","Noto Sans",
"Noto Sans Devanagari","Mangal",Arial,sans-serif}
header{background:var(--card);border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:18px;margin:0 0 6px}
.meta{color:var(--muted);font-size:12.5px;display:grid;grid-template-columns:max-content 1fr;gap:2px 12px}
.meta b{font-weight:600;color:var(--ink)}
.mono{font-family:Consolas,"Cascadia Mono",Menlo,monospace;font-size:12px;word-break:break-all}
nav.pages{display:flex;gap:8px;align-items:center;padding:8px 20px;font-size:13px;color:var(--muted);
border-bottom:1px solid var(--line);background:var(--card)}
nav.pages a{color:var(--acc)}
nav.pages span.off{opacity:.45}
main{padding:16px 20px;max-width:1100px;margin:0 auto}
main.wide{max-width:none;overflow-x:auto}
a{color:var(--acc)}
.msg{display:flex;margin:6px 0}
.msg.out{justify-content:flex-end}.msg.system{justify-content:center}
.b{max-width:72%;background:var(--in);border:1px solid var(--line);border-radius:10px;padding:7px 10px}
.out .b{background:var(--out)}
.system .b{background:var(--sys);font-size:12.5px;color:var(--muted);max-width:85%}
.b.deleted{border:1.5px dashed var(--del)}
.who{font-weight:600;font-size:12.5px;color:var(--acc)}
.to{font-weight:400;color:var(--muted)}
.txt{white-space:pre-wrap;word-wrap:break-word;margin:2px 0}
.foot{font-size:11.5px;color:var(--muted);margin-top:3px;display:flex;flex-wrap:wrap;gap:4px 10px}
.badge{display:inline-block;border-radius:4px;padding:0 5px;font-size:11px;font-weight:600}
.badge.del{background:var(--delbg);color:var(--del)}
.badge.ke{color:var(--star)}
.badge.tag{background:var(--tag);color:var(--ink);font-weight:500}
.att{margin:4px 0;font-size:12.5px}
.att img{display:block;max-width:260px;max-height:260px;border-radius:6px;border:1px solid var(--line)}
.att .miss{color:var(--muted);font-style:italic}
table{border-collapse:collapse;width:100%;background:var(--card);font-size:12.5px}
th,td{border:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top}
th{background:var(--sys);position:sticky;top:0}
td{white-space:pre-wrap;word-wrap:break-word;max-width:420px}
tr.deleted td{background:var(--delbg)}
.note{font-size:12px;color:var(--muted);margin:10px 0}
ul.toc li{margin:3px 0}
@media print{nav.pages{display:none}th{position:static}.b{break-inside:avoid}}
"""

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}


def page_file(stem: str, n: int) -> str:
    return f"{stem}.html" if n == 1 else f"{stem}_page{n:04d}.html"


def page_count(total: int, page_size: int) -> int:
    return max(1, -(-total // page_size))


def _nav(stem: str, n: int, pages: int, first_row: int, last_row: int, total: int) -> str:
    def link(k, label):
        if k < 1 or k > pages or k == n:
            return f'<span class="off">{label}</span>'
        return f'<a href="{href(page_file(stem, k))}">{label}</a>'
    return (f'<nav class="pages">{link(1, "&laquo; First")} {link(n - 1, "&lsaquo; Previous")} '
            f'<span>Page {n} of {pages} &middot; rows {first_row:,}&ndash;{last_row:,} of {total:,}</span> '
            f'{link(n + 1, "Next &rsaquo;")} {link(pages, "Last &raquo;")}</nav>')


def head(title: str, meta_rows: list[tuple[str, str, bool]], lang: str = "en") -> str:
    rows = "".join(f'<span>{esc(k)}</span><span class="{"mono" if mono else ""}">{esc(v)}</span>'
                   for k, v, mono in meta_rows if v not in (None, ""))
    return (f'<!DOCTYPE html>\n<html lang="{lang}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{esc(title)}</title><style>{CSS}</style></head>'
            f'<body><header><h1 dir="auto">{esc(title)}</h1><div class="meta">{rows}</div></header>')


class Pager:
    """Writes rows (pre-rendered HTML fragments) into page files of ``page_size`` rows. ``total`` must be known up
    front (page n of N in every page). Returns the written file paths."""

    def __init__(self, folder: str, stem: str, title: str, meta_rows, total: int, page_size: int = PAGE_SIZE,
                 wide: bool = False, table_head: str | None = None, note: str | None = None):
        self.folder, self.stem, self.title, self.meta = folder, stem, title, meta_rows
        self.total, self.page_size = total, max(1, int(page_size))
        self.pages = page_count(total, self.page_size)
        self.wide, self.table_head, self.note = wide, table_head, note
        self.n = 0
        self.in_page = 0
        self.f = None
        self.files: list[str] = []
        self.written = 0

    def _open(self):
        self.n += 1
        self.in_page = 0
        path = os.path.join(self.folder, page_file(self.stem, self.n))
        self.files.append(path)
        self.f = open(path, "w", encoding="utf-8", newline="\n")
        first = self.written + 1
        last = min(self.total, self.written + self.page_size)
        nav = _nav(self.stem, self.n, self.pages, first if self.total else 0, last, self.total)
        self.f.write(head(self.title, self.meta) + nav)
        self.f.write(f'<main class="{"wide" if self.wide else ""}">')
        if self.note:
            self.f.write(f'<p class="note">{esc(self.note)}</p>')
        if self.table_head is not None:
            self.f.write(f"<table><thead>{self.table_head}</thead><tbody>")
        self._nav = nav

    def _close_page(self):
        if self.f is None:
            return
        if self.table_head is not None:
            self.f.write("</tbody></table>")
        self.f.write("</main>" + self._nav + "</body></html>\n")
        self.f.close()
        self.f = None

    def add(self, fragment: str):
        if self.f is None or self.in_page >= self.page_size:
            self._close_page()
            self._open()
        self.f.write(fragment)
        self.f.write("\n")
        self.in_page += 1
        self.written += 1

    def close(self) -> list[str]:
        if self.f is None and not self.files:
            self._open()
            if self.table_head is None:
                self.f.write('<p class="note">No records.</p>')
        self._close_page()
        return self.files


# ----------------------------------------------------------------------------- fragments
def bubble(m: dict) -> str:
    """m: {seq, direction, sender, recipients, text, local, utc, status, tags, ke_rank, aid, attachments: [{name,
    rel, status}]}"""
    cls = m["direction"] if m["direction"] in ("in", "out", "system") else "in"
    bcls = "b deleted" if m.get("status") else "b"
    who = ""
    if cls != "system":
        to = f' <span class="to">&rarr; {esc(m["recipients"])}</span>' if m.get("recipients") else ""
        who = f'<div class="who" dir="auto">{esc(m.get("sender") or "(unknown)")}{to}</div>'
    atts = []
    for a in m.get("attachments") or []:
        nm = esc(a.get("name") or "attachment")
        if a.get("rel"):
            h = href(a["rel"])
            ext = (a["rel"].rsplit(".", 1)[-1] if "." in a["rel"] else "").lower()
            if ext in IMAGE_EXT:
                atts.append(f'<div class="att"><a href="{h}"><img loading="lazy" src="{h}" alt="{nm}"></a>'
                            f'<a href="{h}">{nm}</a></div>')
            else:
                atts.append(f'<div class="att">&#128206; <a href="{h}">{nm}</a></div>')
        else:
            atts.append(f'<div class="att">&#128206; {nm} <span class="miss">({esc(a.get("status") or "not exported")})'
                        f'</span></div>')
    badges = []
    if m.get("status"):
        badges.append(f'<span class="badge del">{esc(m["status"])}</span>')
    if m.get("ke_rank"):
        badges.append(f'<span class="badge ke" title="Key evidence">&#9733; Key evidence #{int(m["ke_rank"])}</span>')
    for t in (m.get("tags") or "").split(", "):
        if t:
            badges.append(f'<span class="badge tag">{esc(t)}</span>')
    text = f'<div class="txt" dir="auto">{esc(m.get("text") or "")}</div>' if m.get("text") else ""
    return (f'<div class="msg {cls}" id="m{int(m["aid"])}"><div class="{bcls}">{who}{text}{"".join(atts)}'
            f'<div class="foot"><span title="{esc(m.get("utc"))}">{esc(m.get("local") or "(no time)")}</span>'
            f'<span>#{int(m["seq"])} &middot; record {int(m["aid"])}</span>{"".join(badges)}</div></div></div>')


def table_head(labels: list[str]) -> str:
    return "<tr>" + "".join(f"<th>{esc(x)}</th>" for x in labels) + "</tr>"


def table_row(values: list, deleted: bool = False) -> str:
    return (f'<tr class="{"deleted" if deleted else ""}">' +
            "".join(f'<td dir="auto">{esc(v)}</td>' for v in values) + "</tr>")


def write_index(path: str, title: str, meta_rows, groups: list[tuple[str, list[tuple[str, str, str]]]]):
    """Index page: groups of (heading, [(label, relative href, detail)])."""
    body = []
    for heading, links in groups:
        body.append(f"<h2 style='font-size:15px'>{esc(heading)}</h2><ul class='toc'>")
        for label, link, detail in links:
            body.append(f'<li><a href="{href(link)}" dir="auto">{esc(label)}</a> '
                        f'<span class="note">{esc(detail)}</span></li>')
        body.append("</ul>")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(head(title, meta_rows) + "<main>" + "".join(body) + "</main></body></html>\n")
