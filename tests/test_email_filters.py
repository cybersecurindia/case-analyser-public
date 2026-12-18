"""E-mail sender / recipient filters, facets, sort and the address typeahead (docs/API.md)."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app

from test_api import T0, build_case

C = "Operation-Test"

# id, from_addr, from_name, to, cc, bcc
MAILS = [
    (20, "dave@z.test", "Dave Dodd", ["erin@z.test"], [], []),
    (21, "erin@z.test", "Erin E", ["dave@z.test", "frank@z.test"], ["bob@x.test"], []),
    (22, "frank@z.test", None, ["alice@x.test"], [], ["dave@z.test"]),
    (23, "dave.dodd@home.test", "Dave Dodd", ["frank@z.test"], [], []),
    (24, "bob@x.test", "Bob Builder", ["erin@z.test"], ["frank@z.test"], ["alice@x.test"]),
]


@pytest.fixture()
def client(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    db = sqlite3.connect(os.path.join(path, "case.db"))
    for n, (iid, fa, fn, to, cc, bcc) in enumerate(MAILS):
        db.execute("INSERT INTO items(id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, is_container,"
                   " archive_depth, size, mime, category, ext_mismatch, mtime, doc_time, status, is_duplicate, text_len,"
                   " evidence_id, meta) VALUES (?,1,?,1,?,?,'eml',0,0,0,100,'message/rfc822','Email',0,?,?,'ok',0,10,1,'{}')",
                   (iid, iid, f"ev1:/m{iid}.eml", f"m{iid}.eml", T0 + 1000 + n, T0 + 1000 + n))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (iid, f"m{iid}.eml", "hello", ""))
        db.execute("INSERT INTO emails(item_id, subject, from_addr, from_name, to_addrs, cc_addrs, bcc_addrs, sent_at)"
                   " VALUES (?,?,?,?,?,?,?,?)", (iid, f"Mail {iid}", fa, fn, json.dumps(to), json.dumps(cc),
                                                 json.dumps(bcc), T0 + 1000 + n))
        for a in to + cc + bcc:
            db.execute("INSERT INTO comms(item_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?)",
                       (iid, "email", fa, a, T0 + 1000 + n))
    db.commit()
    db.close()
    with TestClient(create_app(ws)) as cl:
        yield cl


def search(cl, **body):
    r = cl.post(f"/api/cases/{C}/search", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def ids(cl, filters=None, **body):
    return sorted(i["id"] for i in search(cl, filters=filters or {}, page_size=1000, **body)["items"])


def test_from_multi_select_is_or(client):
    assert ids(client, {"from": ["dave@z.test"]}) == [20]
    assert ids(client, {"from": ["dave@z.test", "frank@z.test"]}) == [20, 22]
    assert ids(client, {"from": ["DAVE@Z.TEST", "bob@x.test"]}) == [4, 20, 24]


def test_to_defaults_to_cc_and_bcc(client):
    # alice@x.test: To on 4 and 22, Bcc on 24
    assert ids(client, {"to": ["alice@x.test"]}) == [4, 22, 24]
    assert ids(client, {"to": ["alice@x.test"], "recipient_fields": ["to"]}) == [4, 22]
    assert ids(client, {"to": ["alice@x.test"], "recipient_fields": ["bcc"]}) == [24]
    assert ids(client, {"to": ["frank@z.test"], "recipient_fields": ["to", "cc"]}) == [21, 23, 24]
    assert ids(client, {"to": ["frank@z.test", "dave@z.test"], "recipient_fields": ["to"]}) == [21, 23]
    r = client.post(f"/api/cases/{C}/search", json={"filters": {"to": ["x@y"], "recipient_fields": ["xx"]}})
    assert r.status_code == 400


def test_from_and_to_combine_with_and(client):
    assert ids(client, {"from": ["erin@z.test", "bob@x.test"], "to": ["frank@z.test"]}) == [21, 24]
    assert ids(client, {"from": ["dave@z.test"], "to": ["frank@z.test"]}) == []
    # to_mode all: every listed recipient present
    assert ids(client, {"to": ["dave@z.test", "frank@z.test"], "to_mode": "all"}) == [21]


def test_participant_either_side(client):
    assert ids(client, {"participant": ["dave@z.test"]}) == [20, 21, 22]
    assert ids(client, {"participant": ["dave@z.test"], "recipient_fields": ["to", "cc"]}) == [20, 21]
    assert ids(client, {"participant": ["dave@z.test", "alice@x.test"], "from": ["frank@z.test"]}) == [22]


def test_merge_identities(client):
    # "Dave Dodd" sends as dave@z.test and dave.dodd@home.test -> same person
    assert ids(client, {"from": ["dave@z.test"]}) == [20]
    r = search(client, filters={"from": ["dave@z.test"], "merge_identities": True}, page_size=100)
    assert sorted(i["id"] for i in r["items"]) == [20, 23]
    assert "dave.dodd@home.test" in r["address_aliases"]["dave@z.test"]
    al = client.get(f"/api/cases/{C}/email-addresses/aliases", params={"addr": ["dave@z.test"]}).json()
    assert "dave.dodd@home.test" in al["dave@z.test"]


def test_sort_by_sender_and_recipient(client):
    def order(field, dir_):
        r = search(client, filters={"category": ["Email"]}, sort={"field": field, "dir": dir_}, page_size=100)
        return [i["id"] for i in r["items"]]
    asc = order("from", "asc")
    # addresses: alice(14) bob(4,24) dave.dodd(23) dave(20) erin(21) frank(22); bob ties -> same name -> id
    assert asc == [14, 4, 24, 23, 20, 21, 22]
    assert order("from", "desc")[:3] == [22, 21, 20]
    to_asc = order("to", "asc")   # first To: alice(4,22) bob(14) dave(21) erin(20,24) frank(23)
    assert to_asc == [4, 22, 14, 21, 20, 24, 23]
    # non-email items sort last either way
    r = search(client, sort={"field": "from", "dir": "desc"}, page_size=100)
    assert r["items"][0]["email"] is not None and r["items"][-1]["email"] is None


def test_address_facets(client):
    r = search(client, filters={"category": ["Email"]})
    snd = {f["value"]: f for f in r["facets"]["sender"]}
    assert snd["bob@x.test"]["count"] == 2 and snd["bob@x.test"]["label"] == "Bob Builder"
    assert snd["dave@z.test"]["label"] == "Dave Dodd"
    assert r["facets"]["sender"][0]["value"] == "bob@x.test"
    rcp = {f["value"]: f["count"] for f in r["facets"]["recipient"]}
    assert rcp["frank@z.test"] == 3 and rcp["alice@x.test"] == 3 and rcp["dave@z.test"] == 2
    assert r["facet_totals"] == {"sender": 6, "recipient": 6}
    # recipient_fields narrows the recipient facet
    r2 = search(client, filters={"category": ["Email"], "recipient_fields": ["to"]})
    rcp2 = {f["value"]: f["count"] for f in r2["facets"]["recipient"]}
    assert rcp2["alice@x.test"] == 2 and rcp2["frank@z.test"] == 2
    # a facet ignores its own filter (multi-select) but honours the others
    r3 = search(client, filters={"from": ["dave@z.test"]})
    assert len(r3["facets"]["sender"]) == 6
    assert {f["value"] for f in r3["facets"]["recipient"]} == {"erin@z.test"}
    # facet_limit
    assert len(search(client, filters={"category": ["Email"]}, facet_limit=2)["facets"]["sender"]) == 2
    # no e-mails in the result -> no address facets
    assert "sender" not in search(client, filters={"category": ["PDF"]})["facets"]


def test_query_language_comma_lists_and_participant(client):
    def q(s):
        return sorted(i["id"] for i in search(client, q=s, page_size=100)["items"])
    assert q("from:dave@z.test,frank@z.test") == [20, 22]
    assert q("to:alice@x.test") == [4, 22, 24]          # To + Cc + Bcc
    assert q("participant:dave@z") == [20, 21, 22]
    assert q("participant:erin,frank cat:email") == [20, 21, 22, 23, 24]
    assert q("-participant:dave@z cat:email") == [4, 14, 23, 24]


def test_typeahead_endpoint(client):
    url = f"/api/cases/{C}/email-addresses"
    r = client.get(url, params={"role": "sender"}).json()
    assert r["total"] == 6 and r["items"][0] == {"value": "bob@x.test", "count": 2, "label": "Bob Builder"}
    r = client.get(url, params={"role": "sender", "q": "dodd"}).json()   # by display name
    assert {i["value"] for i in r["items"]} == {"dave@z.test", "dave.dodd@home.test"}
    r = client.get(url, params={"role": "recipient", "q": "alice", "recipient_fields": "to"}).json()
    assert r["items"] == [{"value": "alice@x.test", "count": 2, "label": "Alice A"}]
    within = json.dumps({"filters": {"from": ["dave@z.test"], "to": ["erin@z.test"]}})
    r = client.get(url, params={"role": "recipient", "within": within}).json()
    assert {i["value"] for i in r["items"]} == {"erin@z.test"}          # own to[] ignored, from[] honoured
    r = client.get(url, params={"role": "sender", "within": within, "limit": 1}).json()
    assert r["total"] == 2 and len(r["items"]) == 1   # senders to erin: dave, bob (own from[] ignored)
    assert client.get(url, params={"role": "nobody"}).status_code == 400
    assert client.get(url, params={"within": "{bad"}).status_code == 400
