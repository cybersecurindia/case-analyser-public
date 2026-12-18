"""iOS Contacts: AddressBook.sqlitedb (/private/var/mobile/Library/AddressBook/).

ABPerson       ROWID, First, Middle, Last, Prefix, Suffix, Nickname, DisplayName, Organization, Department,
               JobTitle, Note, Birthday, CreationDate / ModificationDate (Cocoa s), StoreID
ABMultiValue   record_id -> ABPerson.ROWID, property (3 phone, 4 e-mail, 5 postal address, 13 instant message,
               22 URL, 23 related name, 46 social profile), label -> ABMultiValueLabel.value ("_$!<Mobile>!$_"),
               value, UID (parent of ABMultiValueEntry key/value rows for addresses, IM, profiles)
ABGroup / ABGroupMembers, ABStore (MeIdentifier = the device owner's own card)

Schema reference: iLEAPP addressBook.py (MIT). Contact images (AddressBookImages.sqlitedb) are not read.
"""
from __future__ import annotations

import datetime as _dt

from .. import sqlite_decoder
from ._common import cocoa, cols, mk, party, pick, result, text, utc_keys

_EPOCH = _dt.datetime(2001, 1, 1)
PROPS = {3: "phone", 4: "email", 5: "address", 13: "instant_message", 22: "url", 23: "related_name",
         46: "social_profile"}


def clean_label(s) -> str | None:
    s = text(s)
    return s.replace("_$!<", "").replace(">!$_", "") if s else None


def _match(tables: set, conn, ctx) -> bool:
    return {"ABPerson", "ABMultiValue"} <= tables


@sqlite_decoder("ios.addressbook", "ios", _match)
def parse(conn, tables: set, limit: int, ctx):
    pc = cols(conn, "ABPerson")
    labels = {}
    if "ABMultiValueLabel" in tables:
        labels = {r[0]: clean_label(r[1]) for r in conn.execute("SELECT ROWID, value FROM ABMultiValueLabel")}
    entry_keys = {}
    if "ABMultiValueEntryKey" in tables:
        entry_keys = {r[0]: text(r[1]) for r in conn.execute("SELECT ROWID, value FROM ABMultiValueEntryKey")}
    entries: dict = {}
    if "ABMultiValueEntry" in tables:
        for pid, k, v in conn.execute("SELECT parent_id, key, value FROM ABMultiValueEntry ORDER BY parent_id, key"):
            entries.setdefault(pid, {})[entry_keys.get(k, str(k))] = text(v)
    mv: dict = {}
    mc = cols(conn, "ABMultiValue")
    uid = pick(mc, "", "UID")
    for rid, prop, lab, val, u in conn.execute(f"SELECT record_id, property, label, value, {uid} FROM ABMultiValue"):
        kind = PROPS.get(prop, f"property_{prop}")
        sub = entries.get(u) if u is not None else None
        value = text(val)
        if sub and not value:
            if kind == "address":
                value = ", ".join(x for x in (sub.get(k) for k in ("Street", "City", "State", "ZIP", "Country"))
                                  if x) or ", ".join(x for x in sub.values() if x)
            else:
                value = " ".join(f"{k}: {x}" for k, x in sub.items() if x)
        mv.setdefault(rid, []).append({"kind": kind, "category": labels.get(lab), "value": value,
                                       "fields": sub or None})
    groups: dict = {}
    if {"ABGroup", "ABGroupMembers"} <= tables:
        for mid, name in conn.execute("SELECT m.member_id, g.Name FROM ABGroupMembers m "
                                      "LEFT JOIN ABGroup g ON g.ROWID = m.group_id"):
            if name:
                groups.setdefault(mid, []).append(text(name))
    me_ids = set()
    if "ABStore" in tables and "MeIdentifier" in cols(conn, "ABStore"):
        me_ids = {r[0] for r in conn.execute("SELECT MeIdentifier FROM ABStore") if r[0] not in (None, -1)}
    names = ("Prefix", "First", "Middle", "Last", "Suffix", "Nickname", "DisplayName", "Organization", "Department",
             "JobTitle", "Note", "Birthday", "CreationDate", "ModificationDate", "FirstPhonetic", "LastPhonetic")
    sel = ", ".join(pick(pc, "", n) for n in names)
    arts = []
    for row in conn.execute(f"SELECT ROWID, {sel} FROM ABPerson ORDER BY ROWID"):
        if len(arts) >= limit:
            break
        rid = row[0]
        v = dict(zip(names, row[1:]))
        full = " ".join(x for x in (text(v[k]) for k in ("Prefix", "First", "Middle", "Last", "Suffix")) if x)
        name = full or text(v["DisplayName"]) or text(v["Organization"]) or text(v["Nickname"])
        es = mv.get(rid, [])
        phones = [e["value"] for e in es if e["kind"] == "phone" and e["value"]]
        emails = [e["value"] for e in es if e["kind"] == "email" and e["value"]]
        created = cocoa(v["CreationDate"])
        modified = cocoa(v["ModificationDate"])
        bday = None
        if v["Birthday"] not in (None, ""):
            try:   # Cocoa seconds, negative before 2001; the date part is what Contacts shows
                bday = (_EPOCH + _dt.timedelta(seconds=float(v["Birthday"]))).strftime("%Y-%m-%d")
            except (TypeError, ValueError, OverflowError):
                bday = text(v["Birthday"])
        data = {"name": name, "phones": phones, "phones_normalised": [party(p) for p in phones if party(p)],
                "emails": emails, "entries": es, "org": text(v["Organization"]),
                "department": text(v["Department"]), "job_title": text(v["JobTitle"]),
                "nickname": text(v["Nickname"]), "notes": text(v["Note"]), "birthday": bday,
                "group": ", ".join(groups.get(rid, [])) or None, "created_ts": created, "modified_ts": modified,
                "is_owner_card": True if rid in me_ids else None, "record_id": rid, **utc_keys(v["CreationDate"],
                                                                                               created)}
        title = (name or (phones or emails or ["(no name)"])[0]) + (" · my card" if rid in me_ids else "")
        arts.append(mk("contact", created, title, data, "Contacts", f"table=ABPerson;rowid={rid}",
                       slug="addressbook"))
    return result(arts, [], "Contacts (iOS AddressBook)", contacts=len(arts))
