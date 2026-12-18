"""Light-weight markup: Markdown, AsciiDoc, reStructuredText, LaTeX/BibTeX -> searchable text + simple HTML.
Own minimal converters (no remote resources, output passes through the viewer sanitiser)."""
from __future__ import annotations

import html as H
import re

from .common import result

_INLINE = [
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
    (re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__"), lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>"),
    (re.compile(r"(?<![*\w])\*([^*\n]+)\*(?!\w)|(?<![_\w])_([^_\n]+)_(?!\w)"),
     lambda m: f"<em>{m.group(1) or m.group(2)}</em>"),
    (re.compile(r"!\[([^\]]*)\]\(([^)]+)\)"), r"[image: \1]"),
    (re.compile(r"\[([^\]]+)\]\(([^)\s]+)[^)]*\)"), r'<a href="\2">\1</a>'),
]


def _inline(s: str) -> str:
    s = H.escape(s, quote=False)
    for rx, rep in _INLINE:
        s = rx.sub(rep, s)
    return s


def md_to_html(text: str) -> str:
    out: list[str] = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    para: list[str] = []
    lst: list[str] = []
    ltype = None

    def flush():
        nonlocal para, lst, ltype
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para = []
        if lst:
            out.append(f"<{ltype}>" + "".join(f"<li>{_inline(x)}</li>" for x in lst) + f"</{ltype}>")
            lst, ltype = [], None

    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("```") or ln.strip().startswith("~~~"):
            flush()
            fence = ln.strip()[:3]
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i])
                i += 1
            out.append("<pre><code>" + H.escape("\n".join(code)) + "</code></pre>")
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln)
        if m:
            flush()
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline(m.group(2))}</h{n}>")
            i += 1
            continue
        if i + 1 < len(lines) and ln.strip() and re.fullmatch(r"=+|-+", lines[i + 1].strip() or "x") and not lst:
            flush()
            n = 1 if lines[i + 1].strip()[0] == "=" else 2
            out.append(f"<h{n}>{_inline(ln.strip())}</h{n}>")
            i += 2
            continue
        if re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", ln):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if "|" in ln and i + 1 < len(lines) and re.fullmatch(r"\s*\|?\s*:?-{2,}.*", lines[i + 1]):
            flush()
            rows = []
            hdr = [c.strip() for c in ln.strip().strip("|").split("|")]
            i += 2
            while i < len(lines) and "|" in lines[i]:
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in hdr) + "</tr>" +
                       "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in rows) +
                       "</table>")
            continue
        m = re.match(r"^\s*([-*+]|\d+[.)])\s+(.*)$", ln)
        if m:
            t = "ol" if m.group(1)[0].isdigit() else "ul"
            if para:
                flush()
            if ltype and ltype != t:
                flush()
            ltype = t
            lst.append(m.group(2))
            i += 1
            continue
        if ln.startswith(">"):
            flush()
            q = []
            while i < len(lines) and lines[i].startswith(">"):
                q.append(lines[i].lstrip("> "))
                i += 1
            out.append("<blockquote>" + _inline(" ".join(q)) + "</blockquote>")
            continue
        if not ln.strip():
            flush()
        else:
            if lst:
                flush()
            para.append(ln.strip())
        i += 1
    flush()
    return "".join(out)


def adoc_to_html(text: str) -> str:
    t = re.sub(r"^(=+)\s+(.*)$", lambda m: "#" * min(6, len(m.group(1))) + " " + m.group(2), text, flags=re.M)
    t = re.sub(r"^\.([A-Za-z].*)$", r"**\1**", t, flags=re.M)              # block titles
    t = re.sub(r"^----+\s*$", "```", t, flags=re.M)                        # listing blocks
    t = re.sub(r"^\*{1,5}\s", "- ", t, flags=re.M)                          # bullets
    t = re.sub(r"^\.{1,5}\s", "1. ", t, flags=re.M)
    t = re.sub(r"(https?://\S+)\[([^\]]*)\]", r"[\2](\1)", t)
    t = re.sub(r"^:([\w-]+):\s*(.*)$", r"*\1*: \2", t, flags=re.M)        # attributes
    return md_to_html(t)


def rst_to_html(text: str) -> str:
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        if i + 1 < len(lines) and lines[i].strip() and re.fullmatch(r"([=\-~^\"'`#*+])\1{2,}", lines[i + 1].strip()):
            ch = lines[i + 1].strip()[0]
            out.append(("# " if ch in "=#*" else "## " if ch == "-" else "### ") + lines[i].strip())
            i += 2
            continue
        out.append(lines[i])
        i += 1
    t = "\n".join(out)
    t = re.sub(r"``([^`]+)``", r"`\1`", t)
    t = re.sub(r"`([^`<]+)\s*<([^>]+)>`_", r"[\1](\2)", t)
    t = re.sub(r"^\.\. [\w-]+::.*$", "", t, flags=re.M)
    return md_to_html(t)


_TEX_DROP = re.compile(r"\\(?:documentclass|usepackage|newcommand|renewcommand|label|ref|cite|includegraphics|"
                       r"bibliographystyle|bibliography|input|include|vspace|hspace|setlength|pagestyle|"
                       r"thispagestyle|maketitle|tableofcontents|newpage|clearpage|centering|noindent)\*?"
                       r"(?:\[[^\]]*\])?(?:\{[^{}]*\})*")


def tex_to_text(t: str) -> str:
    t = re.sub(r"(?<!\\)%.*", "", t)
    t = _TEX_DROP.sub("", t)
    t = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?", "\n", t)
    t = re.sub(r"\\(?:part|chapter|section|subsection|subsubsection|paragraph)\*?\{([^{}]*)\}", r"\n\1\n", t)
    t = re.sub(r"\\(?:title|author|date|caption|footnote|emph|textbf|textit|underline|texttt|textsc|url|href\{[^}]*\})"
               r"\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\item(?:\[[^\]]*\])?", "\n• ", t)
    t = t.replace("\\\\", "\n").replace("~", " ").replace("``", "\u201c").replace("''", "\u201d")
    t = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", "", t)
    t = re.sub(r"[{}]", "", t)
    t = t.replace("&", " ")
    return re.sub(r"\n{3,}", "\n\n", t)


def tex_to_html(t: str) -> str:
    t2 = re.sub(r"\\(section|chapter)\*?\{([^{}]*)\}", r"\n\n# \2\n\n", t)
    t2 = re.sub(r"\\(subsection)\*?\{([^{}]*)\}", r"\n\n## \2\n\n", t2)
    t2 = re.sub(r"\\(subsubsection)\*?\{([^{}]*)\}", r"\n\n### \2\n\n", t2)
    t2 = re.sub(r"\\textbf\{([^{}]*)\}", r"**\1**", t2)
    t2 = re.sub(r"\\(?:emph|textit)\{([^{}]*)\}", r"*\1*", t2)
    t2 = re.sub(r"\\item(?:\[[^\]]*\])?", "\n- ", t2)
    return md_to_html(tex_to_text(t2).replace("•", "-"))


def convert(kind: str, text: str) -> tuple[str, str]:
    """-> (plain text, html)"""
    if kind == "tex":
        return tex_to_text(text), tex_to_html(text)
    if kind == "adoc":
        return text, adoc_to_html(text)
    if kind == "rst":
        return text, rst_to_html(text)
    return text, md_to_html(text)


LABEL = {"md": "Markdown", "adoc": "AsciiDoc", "rst": "reStructuredText", "tex": "LaTeX"}


def extract(kind: str, data: bytes, opts) -> dict:
    from ..textutil import decode_bytes
    text, enc = decode_bytes(data)
    plain, _h = convert(kind, text) if kind == "tex" else (text, "")
    meta = {"encoding": enc}
    m = re.search(r"^#\s+(.+)$|^=\s+(.+)$|\\title\{([^}]*)\}", text[:20000], re.M)
    if m:
        meta["title"] = (m.group(1) or m.group(2) or m.group(3)).strip()
    return result(plain, "full", f"{LABEL.get(kind, kind)} source: full text extracted; rendered as formatted HTML.",
                  meta)
