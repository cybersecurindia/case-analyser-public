"""Analyse search filter `filters.key_evidence` (analyser/api/search.py build_where): an item matches when it is starred
itself OR any of its artifacts (chat message, call...) is starred - i.e. it has a key_evidence row whose item_id is
the item. Synthetic case from tests/test_key_evidence.py."""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from test_key_evidence import H, _build


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("ke_filter_ws")
    path = _build(ws)
    cid = os.path.basename(path)[: -len(".case")]
    with TestClient(create_app(str(ws))) as client:
        yield client, f"/api/cases/{cid}"


def _ids(client, base, **filters):
    r = client.post(f"{base}/search", json={"q": "", "filters": filters, "page_size": 100}, headers=H)
    assert r.status_code == 200, r.text
    return sorted(i["id"] for i in r.json()["items"])


def test_key_evidence_filter_items_and_artifacts(env):
    client, base = env
    assert _ids(client, base, key_evidence=True) == []
    assert client.post(f"{base}/key-evidence", headers=H, json={"targets": [{"kind": "item", "id": 12}]}).status_code == 200
    assert _ids(client, base, key_evidence=True) == [12]
    # a starred chat message (artifact 101 of item 13) brings its source item in
    assert client.post(f"{base}/key-evidence", headers=H, json={"targets": [{"kind": "artifact", "id": 101}]}).status_code == 200
    assert _ids(client, base, key_evidence=True) == [12, 13]
    # combines with other filters; false / absent = no restriction
    assert _ids(client, base, key_evidence=True, category=["Pictures"]) == [12]
    assert len(_ids(client, base, key_evidence=False)) == len(_ids(client, base)) == 5
    assert client.post(f"{base}/key-evidence/remove", headers=H,
                       json={"targets": [{"kind": "item", "id": 12}, {"kind": "artifact", "id": 101}]}).status_code == 200
    assert _ids(client, base, key_evidence=True) == []
