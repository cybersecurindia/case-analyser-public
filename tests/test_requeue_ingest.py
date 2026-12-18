"""Re-queuing a full ingest of an evidence whose items already exist (analyser/ingest/reingest.py,
Ingestor.purge_previous in analyser/ingest/job.py): FOREIGN-KEY safe purge, refusal when examiner annotations exist,
confirmed re-ingest keeping annotated items (same ids) - folder and single-file evidence."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import time
import zipfile

import pytest

from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import reingest as RI

ACTIVITY = json.dumps([
    {"header": "Search", "title": "Searched for harbour walrus ferry", "time": "2024-01-02T03:04:05.000Z",
     "products": ["Search"]},
    {"header": "Search", "title": "Searched for courier timetable", "time": "2024-01-03T03:04:05.000Z",
     "products": ["Search"]},
])
NOTES = "Contact ravi@example.com about the walrus shipment, call +91 98765 43210."


def _zip(members: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in members.items():
            z.writestr(zipfile.ZipInfo(k, date_time=(2024, 1, 2, 3, 4, 6)), v)
    return b.getvalue()


def _folder(tmp_path):
    root = tmp_path / "ev"
    (root / "Takeout" / "My Activity" / "Search").mkdir(parents=True)
    (root / "notes.txt").write_text(NOTES, encoding="utf-8")
    (root / "other.txt").write_text("nothing of interest here", encoding="utf-8")
    (root / "Takeout" / "My Activity" / "Search" / "MyActivity.json").write_text(ACTIVITY, encoding="utf-8")
    (root / "pack.zip").write_bytes(_zip({"inner.txt": b"zipped walrus note"}))
    return root


def _single_file(tmp_path):
    p = tmp_path / "export.zip"
    p.write_bytes(_zip({"notes.txt": NOTES.encode(), "other.txt": b"nothing of interest here",
                        "Takeout/My Activity/Search/MyActivity.json": ACTIVITY.encode()}))
    return p


SOURCES = {"folder": _folder, "file": _single_file}


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def _ingest(tmp_path, kind):
    src = SOURCES[kind](tmp_path)
    case = Case.create(str(tmp_path / "ws"), f"Requeue {kind}", examiner="tester")
    cp = case.path
    case.db.execute("INSERT INTO keyword_lists(id, name, created_at) VALUES (1, 'kw', ?)", (time.time(),))
    case.db.execute("INSERT INTO keywords(list_id, term) VALUES (1, 'walrus')")
    case.db.commit()
    ev, job = add_evidence(case, str(src), "Exhibit", "Ravi", {"workers": 0}, "tester")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    st = con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
    assert st["status"] == "done", st["message"]
    con.close()
    return cp, ev, job


def _requeue(cp, job):
    """What re-queuing the finished job does: the same job row back to 'queued' and run again."""
    con = _con(cp)
    con.execute("UPDATE jobs SET status='queued', pid=NULL, finished_at=NULL WHERE id=?", (job,))
    con.commit()
    con.close()
    run_job(cp, job)


def _item(con, ev, name):
    return con.execute("SELECT id FROM items WHERE evidence_id=? AND name=? ORDER BY id LIMIT 1", (ev, name)).fetchone()[0]


def _derived_rows(con) -> dict:
    """Row counts of derived tables, incl. ones with FOREIGN KEYs to items (the ones the old purge tripped over)."""
    out = {}
    for t in ("sig_analysis", "entity_hits", "keyword_hits", "artifacts", "emails", "comms"):
        try:
            out[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.OperationalError:
            pass
    return out


def _annotate(con, ev):
    """Tags, a finding, key evidence, a tagged record and review coding - examiner work."""
    notes = _item(con, ev, "notes.txt")
    act = _item(con, ev, "MyActivity.json")
    art = con.execute("SELECT id FROM artifacts WHERE item_id=? ORDER BY id LIMIT 1", (act,)).fetchone()
    assert art is not None, "takeout parser produced no artifacts"
    art = art[0]
    now = time.time()
    con.execute("INSERT INTO tags(id, name) VALUES (1, 'Relevant')")
    con.execute("INSERT INTO item_tags(item_id, tag_id, note, at) VALUES (?, 1, 'examiner note', ?)", (notes, now))
    con.execute("INSERT INTO findings(title, target_kind, item_id, artifact_id, provenance, created_at) "
                "VALUES ('search', 'artifact', ?, ?, '{}', ?)", (act, art, now))
    con.execute("INSERT INTO key_evidence(kind, target_id, item_id, rank, at, snapshot) VALUES ('item', ?, ?, 1, ?, '{}')",
                (notes, notes, now))
    con.execute("INSERT INTO artifact_tags(artifact_id, tag_id, at) VALUES (?, 1, ?)", (art, now))
    con.execute("INSERT INTO review_fields(key, label, kind, created_at) VALUES ('rel', 'Relevance', 'single', ?)",
                (now,))
    con.execute("INSERT INTO review_coding(item_id, field_id, value, updated_at) VALUES (?, 1, '\"Responsive\"', ?)",
                (notes, now))
    con.commit()
    return notes, act, art


# ======================================================================
# bug reproduction: re-queue of a finished ingest (no annotations)
# ======================================================================
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_requeue_finished_ingest_without_annotations_reingests(tmp_path, kind):
    cp, ev, job = _ingest(tmp_path, kind)
    con = _con(cp)
    before_items = sorted(r[0] for r in con.execute("SELECT vpath FROM items WHERE evidence_id=?", (ev,)))
    before = _derived_rows(con)
    assert before.get("sig_analysis") or before.get("entity_hits")   # rows with FKs to items exist
    con.close()
    _requeue(cp, job)
    con = _con(cp)
    st = con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
    assert st["status"] == "done", st["message"]          # was: IntegrityError FOREIGN KEY constraint failed
    assert sorted(r[0] for r in con.execute("SELECT vpath FROM items WHERE evidence_id=?", (ev,))) == before_items
    assert _derived_rows(con) == before                   # derived rows rebuilt, none duplicated
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()


# ======================================================================
# annotations present, not confirmed -> refused, nothing changed
# ======================================================================
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_requeue_with_annotations_is_refused_and_changes_nothing(tmp_path, kind):
    cp, ev, job = _ingest(tmp_path, kind)
    con = _con(cp)
    notes, act, art = _annotate(con, ev)
    items_before = [tuple(r) for r in con.execute("SELECT id, vpath, sha256 FROM items WHERE evidence_id=? ORDER BY id",
                                                  (ev,))]
    derived_before = _derived_rows(con)
    con.close()
    _requeue(cp, job)
    con = _con(cp)
    st = con.execute("SELECT status, message, result FROM jobs WHERE id=?", (job,)).fetchone()
    assert st["status"] == "failed"
    assert "Re-process" in st["message"] and "item tag" in st["message"] and "key-evidence" in st["message"]
    assert json.loads(st["result"])["refused"] is True
    assert [tuple(r) for r in con.execute("SELECT id, vpath, sha256 FROM items WHERE evidence_id=? ORDER BY id",
                                          (ev,))] == items_before
    assert _derived_rows(con) == derived_before
    assert con.execute("SELECT COUNT(*) FROM item_tags WHERE item_id=?", (notes,)).fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM artifact_tags WHERE artifact_id=?", (art,)).fetchone()[0] == 1
    assert con.execute("SELECT artifact_id FROM findings").fetchone()[0] == art
    assert con.execute("SELECT target_id FROM key_evidence").fetchone()[0] == notes
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"   # not 'failed'
    acts = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "ingest.reingest.refused" in acts
    con.close()


# ======================================================================
# confirmed -> annotated items kept with the same ids, rest re-ingested
# ======================================================================
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_confirmed_reingest_keeps_annotations_and_ids(tmp_path, kind):
    cp, ev, _job = _ingest(tmp_path, kind)
    con = _con(cp)
    notes, act, art = _annotate(con, ev)
    other = _item(con, ev, "other.txt")
    vp_before = sorted(r[0] for r in con.execute("SELECT vpath FROM items WHERE evidence_id=?", (ev,)))
    derived_before = _derived_rows(con)
    con.close()
    case = Case(cp)
    with pytest.raises(RI.ReingestRefused) as ei:
        RI.create_reingest_job(case, ev, "tester")             # not confirmed: refused up front
    assert "Re-process" in str(ei.value) and ei.value.counts["item_tags"] == 1
    q = RI.create_reingest_job(case, ev, "tester", confirm=True)
    case.close()
    run_job(cp, q["job_id"])
    con = _con(cp)
    st = con.execute("SELECT status, message FROM jobs WHERE id=?", (q["job_id"],)).fetchone()
    assert st["status"] == "done", st["message"]
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert sorted(r[0] for r in con.execute("SELECT vpath FROM items WHERE evidence_id=?", (ev,))) == vp_before
    # annotated items keep their ids; annotations still attached
    assert _item(con, ev, "notes.txt") == notes and _item(con, ev, "MyActivity.json") == act
    assert con.execute("SELECT note FROM item_tags WHERE item_id=?", (notes,)).fetchone()[0] == "examiner note"
    assert con.execute("SELECT target_id FROM key_evidence").fetchone()[0] == notes
    assert con.execute("SELECT value FROM review_coding WHERE item_id=?", (notes,)).fetchone()[0] == '"Responsive"'
    # the tagged / bookmarked record was produced again -> same id, still tagged, not superseded
    assert tuple(con.execute("SELECT item_id, artifact_id FROM findings").fetchone()) == (act, art)
    assert con.execute("SELECT COUNT(*) FROM artifact_tags WHERE artifact_id=?", (art,)).fetchone()[0] == 1
    assert "_superseded" not in json.loads(con.execute("SELECT data FROM artifacts WHERE id=?", (art,)).fetchone()[0])
    # an unannotated item was re-created (new id); derived data rebuilt without duplicates
    assert _item(con, ev, "other.txt") != other
    assert _derived_rows(con) == derived_before
    assert "walrus" in con.execute("SELECT content FROM fts_items WHERE rowid=?", (notes,)).fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM keyword_hits WHERE item_id=?", (notes,)).fetchone()[0] == 1
    meta = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (notes,)).fetchone()[0] or "{}")
    assert "_superseded" not in meta
    acts = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "ingest.reingest.request" in acts and "ingest.reingest.confirmed" in acts and "ingest.reingest.kept" in acts
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()


def test_confirmed_reingest_marks_items_missing_from_source_superseded(tmp_path):
    cp, ev, _job = _ingest(tmp_path, "folder")
    con = _con(cp)
    notes, act, art = _annotate(con, ev)
    con.close()
    os.remove(tmp_path / "ev" / "notes.txt")            # the source changed: the tagged file is gone
    case = Case(cp)
    q = RI.create_reingest_job(case, ev, "tester", confirm=True)
    case.close()
    run_job(cp, q["job_id"])
    con = _con(cp)
    st = con.execute("SELECT status, message FROM jobs WHERE id=?", (q["job_id"],)).fetchone()
    assert st["status"] == "done", st["message"]
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    row = con.execute("SELECT id, vpath, meta FROM items WHERE id=?", (notes,)).fetchone()
    assert row is not None                               # never deleted
    assert json.loads(row["meta"])["_superseded"]["job_id"] == q["job_id"]
    assert con.execute("SELECT COUNT(*) FROM item_tags WHERE item_id=?", (notes,)).fetchone()[0] == 1
    assert con.execute("SELECT target_id FROM key_evidence").fetchone()[0] == notes
    assert con.execute("SELECT COUNT(*) FROM items WHERE vpath=?", (row["vpath"],)).fetchone()[0] == 1
    con.close()


def test_interrupted_ingest_still_starts_over(tmp_path):
    """A job interrupted before it finished (no annotations) still starts over cleanly."""
    cp, ev, job = _ingest(tmp_path, "folder")
    con = _con(cp)
    n = con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=?", (ev,)).fetchone()[0]
    con.execute("UPDATE jobs SET status='failed', message='interrupted (server restarted)' WHERE id=?", (job,))
    con.execute("UPDATE evidence SET status='failed' WHERE id=?", (ev,))
    con.commit()
    con.close()
    _requeue(cp, job)
    con = _con(cp)
    assert con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "done"
    assert con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=?", (ev,)).fetchone()[0] == n
    con.close()


def test_every_table_referring_to_items_is_classified(tmp_path):
    """A new feature table that refers to items / artifacts must be classified (derived, annotation or record);
    unclassified ones are treated as annotations at run time, which blocks re-ingests needlessly."""
    case = Case.create(str(tmp_path / "ws"), "Classify", examiner="tester")
    known = {(t, c, k) for t, c, k in RI.DERIVED_REFS} | {a[:3] for a in RI.ANNOTATION_REFS}
    unknown = [r for r in RI.item_refs(case.db) if r[0] not in RI.RECORD_TABLES and r not in known]
    case.close()
    assert unknown == []


def test_reingest_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import process as process_routes
    monkeypatch.setattr(process_routes, "spawn_ingest", lambda case_path, job_id: None)
    cp, ev, _job = _ingest(tmp_path, "folder")
    con = _con(cp)
    _annotate(con, ev)
    con.close()
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        r = cl.post(f"/api/cases/{cid}/evidence/{ev}/reingest", json={})
        assert r.status_code == 409, r.text
        assert "Re-process" in r.json()["detail"]
        r = cl.post(f"/api/cases/{cid}/evidence/{ev}/reingest", json={"confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["confirm"] is True and r.json()["annotations"]["item_tags"] == 1
        r = cl.post(f"/api/cases/{cid}/evidence/9999/reingest", json={"confirm": True})
        assert r.status_code == 404
