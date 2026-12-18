"""Strict allowlist HTML sanitiser (stdlib html.parser only) for the item viewer.

The rendered view is a DERIVED reading aid; this module guarantees that nothing in it is active or reaches the
network:
  * only allowlisted elements survive; script/style-less active content (script, iframe, object, embed, form,
    input, button, link, meta, base, svg, math, template, ...) is dropped together with its content;
  * only allowlisted attributes survive; every ``on*`` handler, ``srcset``, ``formaction`` ... is dropped;
  * URLs: ``href`` keeps http(s)/mailto targets as inert text (rendered as a non-navigating link with the target
    in its title); ``src`` keeps ``data:image/*`` (raster only) and ``cid:`` references resolved by the caller;
    every remote image is replaced by a visible placeholder "remote image blocked" + its URL;
  * inline ``style`` and ``<style>`` blocks are kept for fidelity but any ``url(...)``, ``@import``,
    ``expression(``, ``behavior`` and ``-moz-binding`` is removed.
The output is additionally rendered by the UI in an iframe with ``sandbox`` (no scripts) and a CSP that blocks
every network load (defence in depth).
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Callable

ALLOWED_TAGS = {
    "a", "abbr", "address", "article", "aside", "b", "bdi", "bdo", "big", "blockquote", "br", "caption", "center",
    "cite", "code", "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure",
    "font", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "main",
    "mark", "nav", "ol", "p", "pre", "q", "s", "samp", "section", "small", "span", "strike", "strong", "sub",
    "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time", "tr", "tt", "u", "ul", "var", "wbr",
    "html", "head", "body", "title", "style", "label", "legend", "fieldset", "o:p",
}
# Elements removed together with everything inside them.
DROP_WITH_CONTENT = {
    "script", "noscript", "iframe", "frame", "frameset", "object", "embed", "applet", "template", "svg", "math",
    "audio", "video", "canvas", "xml", "noembed", "noframes", "portal", "dialog",
}
VOID = {"br", "hr", "img", "col", "wbr", "area", "input", "meta", "link", "base", "source", "track", "param"}
GLOBAL_ATTRS = {"class", "style", "title", "dir", "lang", "align", "valign", "width", "height", "bgcolor", "color",
                "border", "cellpadding", "cellspacing", "colspan", "rowspan", "span", "face", "size", "start",
                "type", "reversed", "scope", "headers", "abbr", "nowrap", "datetime", "cite", "open", "id"}
TAG_ATTRS = {"a": {"href", "name"}, "img": {"src", "alt"}}

_CONTROLS = {"input", "button", "select", "textarea", "option"}
_CSS_BAD = re.compile(r"(?is)(url\s*\([^)]*\)|@import[^;]*;?|expression\s*\(|behaviou?r\s*:|-moz-binding|"
                      r"javascript\s*:|vbscript\s*:|image-set\s*\([^)]*\))")
_DATA_IMG = re.compile(r"(?i)^data:image/(png|jpe?g|gif|webp|bmp|x-icon|vnd\.microsoft\.icon)(;[^,]*)?,")
_CTRL = re.compile(r"[\x00-\x20\x7f]+")
_REMOTE = re.compile(r"(?i)^(https?:|//|ftp:)")


_CSS_ESC = re.compile(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?(\*/|$)", re.S)


def _css_unescape(css: str) -> str:
    def rep(m):
        if m.group(1):
            try:
                return chr(int(m.group(1), 16))
            except (ValueError, OverflowError):
                return ""
        return m.group(2)
    return _CSS_ESC.sub(rep, css)


def clean_css(css: str) -> str:
    """Remove every construct that can load a resource. CSS escapes and comments are resolved first so that
    ``u\\72l(`` or ``ur/**/l(`` cannot smuggle a URL past the filter."""
    css = _CSS_COMMENT.sub("", css or "")
    css = _css_unescape(css).replace("\\", "")
    return _CSS_BAD.sub("/*blocked*/", css)


def _scheme(url: str) -> str:
    u = _CTRL.sub("", html.unescape(url or "")).lower()
    return u.split(":", 1)[0] if ":" in u[:16] else ""


class _Sanitiser(HTMLParser):
    def __init__(self, resolve_cid: Callable[[str], str | None] | None, keep_document: bool):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.drop_depth = 0
        self.drop_tag: str | None = None
        self.in_style = False
        self.style_buf: list[str] = []
        self.resolve_cid = resolve_cid
        self.keep_document = keep_document
        self.blocked: list[str] = []      # remote resources that were blocked
        self.removed: set[str] = set()    # active elements removed
        self.links: int = 0
        self.stack: list[str] = []
        self._ctl_open: list[str] = []

    # ------------------------------------------------------------------ tags
    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, True)

    def _start(self, tag: str, attrs, selfclosing: bool):
        tag = tag.lower()
        if not self.drop_depth and tag in _CONTROLS:
            self._control(tag, dict((k.lower(), v or "") for k, v in attrs if k))
            return
        if self.drop_depth:
            if tag == self.drop_tag and not selfclosing and tag not in VOID:
                self.drop_depth += 1
            return
        if tag in DROP_WITH_CONTENT:
            self.removed.add(tag)
            if not selfclosing and tag not in VOID:
                self.drop_depth, self.drop_tag = 1, tag
            return
        if tag not in ALLOWED_TAGS:
            if tag in ("form", "link", "base", "area", "map", "source", "picture", "track", "param"):
                self.removed.add(tag)
            # unknown/disallowed: drop the tag itself, keep its text content
            if tag == "link":
                for k, v in attrs:
                    if k.lower() == "href" and v:
                        self.blocked.append(v)
            return
        if tag in ("html", "head", "body", "title") and not self.keep_document:
            if tag == "title":
                self.drop_depth, self.drop_tag = 1, "title"
            return
        if tag == "style":
            self.in_style = True
            self.style_buf = []
            return
        allowed = GLOBAL_ATTRS | TAG_ATTRS.get(tag, set())
        out_attrs: list[tuple[str, str]] = []
        img_src = None
        href = None
        for k, v in attrs:
            k = (k or "").lower()
            v = "" if v is None else v
            if k.startswith("on") or k not in allowed:
                continue
            if k == "style":
                v = clean_css(v)
            elif k == "src":
                img_src = v
                continue
            elif k == "href":
                href = v
                continue
            elif k in ("cite",):
                continue
            out_attrs.append((k, v))
        if tag == "img":
            src = (img_src or "").strip()
            resolved = None
            if src.lower().startswith("cid:") and self.resolve_cid:
                resolved = self.resolve_cid(src[4:].strip("<> "))
            elif _DATA_IMG.match(_CTRL.sub("", src)):
                resolved = _CTRL.sub("", src)
            if resolved:
                out_attrs.append(("src", resolved))
            elif src.startswith("ca-unsupported:"):
                self.out.append(f'<span class="ca-blocked">[embedded picture ({html.escape(src[15:])}) not '
                                f'displayable in the viewer]</span>')
                return
            else:
                label = "remote image blocked" if _REMOTE.match(src) else (
                    "inline image not found" if src.lower().startswith("cid:") else "image blocked")
                if src:
                    self.blocked.append(src)
                alt = dict(attrs).get("alt") or ""
                self.out.append(
                    f'<span class="ca-blocked" title="{html.escape(src, quote=True)}">[{label}'
                    f'{": " + html.escape(alt) if alt else ""}] <code>{html.escape(src[:160])}</code></span>')
                return
        if tag == "a" and href is not None:
            sch = _scheme(href)
            if sch in ("http", "https", "mailto", "ftp", "tel") or href.startswith("#"):
                self.links += 1
                out_attrs.append(("data-href", href))
                # keep the target visible on hover; the anchor itself is inert (no href)
                if not any(k == "title" for k, _ in out_attrs):
                    out_attrs.append(("title", href))
        attr_s = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in out_attrs)
        if tag in VOID or selfclosing:
            self.out.append(f"<{tag}{attr_s}>")
        else:
            self.out.append(f"<{tag}{attr_s}>")
            self.stack.append(tag)

    def _control(self, tag: str, a: dict):
        """Form controls are shown as inert look-alike boxes (never interactive, never submitted)."""
        self.removed.add("form controls")
        if tag == "input":
            t = a.get("type", "text").lower()
            if t == "hidden":
                return
            if t in ("checkbox", "radio"):
                self.out.append(f'<span class="ca-ctl ca-ctl--check">{"&#x2611;" if "checked" in a else "&#x2610;"}</span>')
                return
            label = a.get("value") or a.get("placeholder") or ""
            if t == "password" and a.get("value"):
                label = "\u2022" * min(12, len(a["value"]))
            self.out.append(f'<span class="ca-ctl" title="{html.escape(t, quote=True)} field">'
                            f'{html.escape(label) or "&nbsp;"}</span>')
            return
        self.out.append(f'<span class="ca-ctl ca-ctl--{tag}">')
        self.stack.append("span")
        self._ctl_open.append(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if not self.drop_depth and tag in _CONTROLS and tag != "input":
            if self._ctl_open and self._ctl_open[-1] == tag:
                self._ctl_open.pop()
                if "span" in self.stack:
                    while self.stack:
                        t = self.stack.pop()
                        self.out.append(f"</{t}>")
                        if t == "span":
                            break
            return
        if self.drop_depth:
            if tag == self.drop_tag:
                self.drop_depth -= 1
                if not self.drop_depth:
                    self.drop_tag = None
            return
        if tag == "style" and self.in_style:
            self.in_style = False
            css = clean_css("".join(self.style_buf)).replace("</", "<\\/")
            self.out.append(f"<style>{css}</style>")
            return
        if tag not in ALLOWED_TAGS or tag in VOID:
            return
        if tag in ("html", "head", "body", "title") and not self.keep_document:
            return
        if tag in self.stack:
            while self.stack:
                t = self.stack.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    # ------------------------------------------------------------------ data
    def handle_data(self, data):
        if self.drop_depth:
            return
        if self.in_style:
            self.style_buf.append(data)
            return
        self.out.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        if self.drop_depth:
            return
        if self.in_style:
            self.style_buf.append(f"&{name};")
            return
        self.out.append(f"&{name};" if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,31}", name) else "")

    def handle_charref(self, name):
        if self.drop_depth:
            return
        if re.fullmatch(r"(x[0-9A-Fa-f]{1,6}|[0-9]{1,7})", name):
            (self.style_buf if self.in_style else self.out).append(f"&#{name};")

    def handle_comment(self, data):
        pass  # comments dropped (conditional comments can carry markup)

    def handle_decl(self, decl):
        pass

    def handle_pi(self, data):
        pass

    def unknown_decl(self, data):
        pass

    def result(self) -> str:
        if self.in_style:
            self.out.append(f"<style>{clean_css(''.join(self.style_buf))}</style>")
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def sanitise_html(src: str, resolve_cid: Callable[[str], str | None] | None = None) -> dict:
    """-> {html, blocked: [remote urls], removed: [element names], links: int}"""
    p = _Sanitiser(resolve_cid, keep_document=False)
    try:
        p.feed(src or "")
        p.close()
    except Exception:  # noqa: BLE001 — html.parser is lenient; never let a hostile page break the viewer
        pass
    out = p.result()
    seen, blocked = set(), []
    for u in p.blocked:
        if u not in seen:
            seen.add(u)
            blocked.append(u)
    return {"html": out, "blocked": blocked[:200], "blocked_count": len(blocked), "removed": sorted(p.removed),
            "links": p.links}
