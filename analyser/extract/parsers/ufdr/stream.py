"""Streaming reader for Cellebrite UFDR ``report.xml`` (namespace http://pa.cellebrite.com/report/2.0).

report.xml can be several GB: it is read with ``xml.etree.ElementTree.iterparse`` and every processed element is
removed from its parent straight away, so memory stays bounded by the largest single record (one file entry, one
model, one message) rather than by the document. A ``Chat`` model can hold hundreds of thousands of messages: its
messages are emitted one by one while the chat is still open.

Structure (as written by UFED Physical Analyzer / Reader; element names without namespace):

  project[@id @name @reportVersion @NodeCount @ModelCount ...]
    sourceExtractions/extractionInfo[@id @name @type @deviceName @fullName @index]
    caseInformation/field[@name] text
    metadata[@section="Additional Fields" | "Extraction Data" | "Device Info" ...]/item[@name @sourceExtraction] text
      (older reports wrap these in sections/section/metadata - accepted at any depth outside files and models)
    taggedFiles/file[@fs @fsid @path @size @id @extractionId @deleted @embedded]
      accessInfo/timestamp[@name="CreationTime|ModifyTime|AccessTime"] text
      metadata[@section="File"]/item[@name="Local Path|SHA256|MD5|Tags|..."] text
    decodedData/modelType[@type]/model[@type @id @deleted_state @decoding_confidence @source_index @extractionId]
      field[@name @type]/value text | field/empty
      multiField[@name]/value*
      modelField[@name]/model            (one nested model, e.g. InstantMessage/From -> Party)
      multiModelField[@name]/model*      (e.g. Chat/Messages -> InstantMessage, Call/Parties -> Party)
      jumptargets/targetid[@ismodel]     (links to taggedFiles/file/@id or another model)

Events yielded by :func:`iter_report`:
  ("project", attrs)  ("extraction", attrs)  ("case", name, value)  ("meta", section, name, value, attrs)
  ("file", file_dict)  ("model", model_dict)  ("message", model_dict, chat_ctx)  ("chat", chat_ctx)
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import BinaryIO, Iterator

NS = "http://pa.cellebrite.com/report/2.0"
MESSAGE_LISTS = {"Messages"}


def local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _text(el) -> str | None:
    if el is None:
        return None
    t = "".join(el.itertext())
    t = t.strip()
    return t if t != "" else None


def field_value(el):
    """<field><value>x</value></field> | <field><empty/></field> | <field>x</field>."""
    vals = [c for c in el if local(c.tag) == "value"]
    if vals:
        return _text(vals[0]) if len(vals) == 1 else [_text(v) for v in vals if _text(v) is not None]
    if any(local(c.tag) == "empty" for c in el):
        return None
    return _text(el)


def model_dict(el) -> dict:
    d = {"type": el.get("type") or "", "id": el.get("id"), "deleted_state": el.get("deleted_state"),
         "confidence": el.get("decoding_confidence"), "extraction": el.get("extractionId") or el.get("source_index"),
         "fields": {}, "multi": {}, "models": {}, "jump": []}
    for ch in el:
        t = local(ch.tag)
        name = ch.get("name")
        if t == "field" and name:
            d["fields"][name] = field_value(ch)
        elif t == "multiField" and name:
            d["multi"][name] = [v for v in (_text(x) for x in ch if local(x.tag) == "value") if v is not None]
        elif t in ("modelField", "multiModelField") and name:
            d["models"].setdefault(name, []).extend(model_dict(m) for m in ch if local(m.tag) == "model")
        elif t.lower() == "jumptargets":
            for x in ch:
                v = _text(x)
                if v:
                    d["jump"].append({"id": v, "is_model": (x.get("ismodel") or "").lower() == "true"})
    return d


def file_dict(el) -> dict:
    d = {"id": el.get("id"), "fs": el.get("fs"), "fsid": el.get("fsid"), "path": el.get("path"),
         "size": el.get("size"), "extraction": el.get("extractionId"), "deleted": el.get("deleted"),
         "embedded": el.get("embedded"), "times": {}, "meta": {}}
    for ch in el:
        t = local(ch.tag)
        if t == "accessInfo":
            for ts in ch:
                if local(ts.tag) == "timestamp" and ts.get("name"):
                    v = _text(ts)
                    if v:
                        d["times"][ts.get("name")] = v
        elif t == "metadata":
            for it in ch:
                if local(it.tag) == "item" and it.get("name"):
                    v = _text(it)
                    if v is not None and it.get("name") not in d["meta"]:
                        d["meta"][it.get("name")] = v
    m = d["meta"]
    lp = m.get("Local Path") or m.get("LocalPath")
    d["local_path"] = lp.replace("\\", "/").lstrip("/") if lp else None
    d["md5"] = (m.get("MD5") or m.get("md5") or "").lower() or None
    d["sha256"] = (m.get("SHA256") or m.get("SHA-256") or "").lower() or None
    d["sha1"] = (m.get("SHA1") or m.get("SHA-1") or "").lower() or None
    return d


class _Chat:
    def __init__(self, el):
        self.el = el
        self.id = el.get("id")
        self.deleted_state = el.get("deleted_state")
        self.fields: dict = {}
        self.participants: list = []
        self.photos: list = []
        self.buffer: list = []
        self.count = 0

    @property
    def known(self) -> bool:
        return bool(self.fields or self.participants)

    def public(self) -> dict:
        return {"id": self.id, "deleted_state": self.deleted_state, "fields": dict(self.fields),
                "participants": list(self.participants), "message_count": self.count}


def iter_report(fh: BinaryIO, files: bool = True, models: bool = True,
                stop_after_files: bool = False) -> Iterator[tuple]:
    """Stream the events of a report.xml (see module docstring). ``stop_after_files`` ends the walk at the end of
    ``taggedFiles`` (the container expander needs only the file table)."""
    stack: list = []
    chat: _Chat | None = None
    seen_files = False
    for ev, el in ET.iterparse(fh, events=("start", "end")):
        tag = local(el.tag)
        if ev == "start":
            if tag == "model" and stack and local(stack[-1].tag) == "modelType" and el.get("type") == "Chat" \
                    and models:
                chat = _Chat(el)
            stack.append(el)
            if tag == "project" and len(stack) == 1:
                yield ("project", dict(el.attrib))
            continue
        stack.pop()
        parent = stack[-1] if stack else None
        ptag = local(parent.tag) if parent is not None else ""
        if tag == "model":
            if ptag == "modelType":
                if chat is not None and el is chat.el:
                    for m in chat.buffer:
                        yield ("message", m, chat.public())
                    chat.buffer = []
                    yield ("chat", chat.public())
                    chat = None
                elif models:
                    yield ("model", model_dict(el))
                parent.remove(el)
            elif chat is not None and ptag == "multiModelField" and parent.get("name") in MESSAGE_LISTS \
                    and len(stack) >= 2 and stack[-2] is chat.el:
                m = model_dict(el)
                chat.count += 1
                if chat.known:
                    yield ("message", m, chat.public())
                else:
                    chat.buffer.append(m)
                parent.remove(el)
        elif chat is not None and parent is chat.el:
            name = el.get("name")
            if tag == "field" and name:
                chat.fields[name] = field_value(el)
            elif tag == "multiModelField" and name == "Participants":
                chat.participants.extend(model_dict(m) for m in el if local(m.tag) == "model")
            elif tag == "multiModelField" and name == "Photos":
                chat.photos.extend(model_dict(m) for m in el if local(m.tag) == "model")
            parent.remove(el)
        elif tag == "file" and ptag == "taggedFiles":
            if files:
                yield ("file", file_dict(el))
            parent.remove(el)
        elif tag == "taggedFiles":
            seen_files = True
            if parent is not None:
                parent.remove(el)
            if stop_after_files:
                return
        elif tag == "item" and ptag == "metadata" and not _inside(stack, ("file", "model")):
            yield ("meta", parent.get("section") or "", el.get("name") or "", _text(el), dict(el.attrib))
            parent.remove(el)
        elif tag == "extractionInfo":
            yield ("extraction", dict(el.attrib))
            if parent is not None:
                parent.remove(el)
        elif tag == "field" and ptag == "caseInformation":
            yield ("case", el.get("name") or "", field_value(el))
            parent.remove(el)
        elif tag in ("modelType", "decodedData", "metadata", "sections", "section", "sourceExtractions",
                     "caseInformation", "images") and parent is not None and not _inside(stack, ("file", "model")):
            parent.remove(el)
    _ = seen_files


def _inside(stack: list, tags: tuple) -> bool:
    return any(local(e.tag) in tags for e in stack)
