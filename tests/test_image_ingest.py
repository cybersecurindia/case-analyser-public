"""Disk images as evidence: ingest integration (analyser/ingest/image_ingest.py), system paths, profiles,
verification, resume, retry, API (docs/IMAGES.md).

The image engine is replaced by FakeEngine, an in-memory implementation of the documented `analyser.image`
interface (open_image / Image / Volume / FileSystem / FileEntry / open_locator). The fake "image file" on disk is a
JSON description of the media, so path checks behave as for real images."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import zipfile

import pytest

from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import image_ingest as ii
from analyser.ingest import job as jobmod
from analyser.ingest.system_paths import classify, is_artifact

T0 = 1_700_000_000.0


# ======================================================================
# fake engine
# ======================================================================
class FakeImageError(Exception):
    pass


class FakeEntry:
    def __init__(self, image_path, vol_id, spec, idx):
        self.path = spec["path"]
        self.name = spec.get("name") or self.path.rsplit("/", 1)[-1]
        self.is_dir = bool(spec.get("is_dir"))
        self._data = {None: spec.get("data", "").encode("utf-8") if isinstance(spec.get("data", ""), str)
                      else spec["data"]}
        for s, d in (spec.get("ads") or {}).items():
            self._data[s] = d.encode("utf-8")
        self.size = 0 if self.is_dir else len(self._data[None])
        self.deleted = bool(spec.get("deleted"))
        self.allocated = not self.deleted
        self.times = {"created": T0 + idx, "modified": T0 + idx + 1, "accessed": T0 + idx + 2, "changed": T0 + 3,
                      "fn_created": T0 - 100, "fn_modified": T0 - 99, "fn_accessed": None, "fn_changed": None}
        self.ids = {"mft_entry": 100 + idx, "mft_sequence": 1, "inode": None, "parent_ref": 5}
        self.attributes = ["archive"] if not self.is_dir else ["directory"]
        self.owner_sid = "S-1-5-21-1-2-3-1001"
        self.streams = list((spec.get("ads") or {}).keys())
        self.resident = self.size < 700
        self.locator = {"image": image_path, "volume": vol_id, "path": self.path, "mft_entry": 100 + idx,
                        "stream": None}

    def open(self, stream=None):
        return io.BytesIO(self._data[stream])


class FakeFS:
    def __init__(self, entries):
        self.entries = entries

    def walk(self, include_deleted=True):
        for e in self.entries:
            if e.deleted and not include_deleted:
                continue
            yield e

    def unallocated_ranges(self):
        return iter(())

    def close(self):
        pass


class FakeVolume:
    def __init__(self, image_path, spec):
        self.id = spec["id"]
        self.offset = spec.get("offset", 1048576)
        self.size = spec.get("size", 1 << 30)
        self.scheme = spec.get("scheme", "mbr")
        self.type = "0x07"
        self.guid = None
        self.label = spec.get("label")
        self.encrypted = spec.get("encrypted")
        self.unlocked = bool(spec.get("unlocked", not spec.get("encrypted")))
        self.fs_type = spec.get("fs_type", "ntfs")
        self.created = spec.get("created")
        self._entries = [FakeEntry(image_path, self.id, e, i) for i, e in enumerate(spec.get("entries") or [])]

    def open_fs(self):
        if self.encrypted and not self.unlocked:
            raise FakeImageError("locked")
        return FakeFS(self._entries) if self.fs_type else None

    def close(self):
        pass


class FakeImage:
    def __init__(self, path, spec):
        self.path = path
        self.spec = spec
        self.format = spec.get("format", "ewf")
        self.media = spec.get("media", "MEDIA").encode()
        self.size = len(self.media)
        self.segments = [path]
        self._vols = [FakeVolume(path, v) for v in spec["volumes"]]

    def acquisition(self):
        return dict(self.spec.get("acquisition") or {})

    def read(self, offset, size):
        return self.media[offset:offset + size]

    def hash_stream(self, algos=("md5", "sha1", "sha256"), progress=None, cancel=None):
        if self.spec.get("hash_error"):
            raise FakeImageError("read error at sector 7")
        out = {a: hashlib.new(a, self.media).hexdigest() for a in algos}
        if progress:
            # a real engine throttles its callbacks: the last one may report an intermediate offset
            progress(self.size // 3 if self.spec.get("partial_progress") else self.size, self.size)
        out.update({"bytes": self.size, "read_errors": [], "complete": True})
        return out

    def volumes(self, include_vss=False):
        return [v for v in self._vols if include_vss or v.scheme != "vss"]

    def close(self):
        pass


class FakeEngine:
    ImageError = FakeImageError
    fail_once: set = set()           # fs paths whose first open fails (retry test)
    opened: list = []

    @staticmethod
    def _load(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    @classmethod
    def open_image(cls, path, *, passwords=(), bitlocker_keys=()):
        if not os.path.isfile(path):
            raise FakeImageError(f"not found: {path}")
        try:
            spec = cls._load(path)
        except ValueError as e:
            raise FakeImageError(f"unsupported image: {e}")
        if bitlocker_keys:
            for v in spec["volumes"]:
                if v.get("encrypted") and v.get("key") in bitlocker_keys:
                    v["unlocked"] = True
        return FakeImage(path, spec)

    @classmethod
    def open_locator(cls, loc, **kw):
        cls.opened.append(loc["path"])
        if loc["path"] in cls.fail_once:
            cls.fail_once.discard(loc["path"])
            raise OSError(f"unreadable data run in {loc['path']}")
        img = cls.open_image(loc["image"])
        vol = next(v for v in img._vols if v.id == loc["volume"])
        e = next(e for e in vol._entries if e.path == loc["path"] and e.ids["mft_entry"] == loc["mft_entry"])
        return e.open(loc.get("stream"))


def _zip(members: dict[str, bytes]) -> str:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in members.items():
            z.writestr(zipfile.ZipInfo(k, date_time=(2024, 1, 2, 3, 4, 6)), v)   # deterministic bytes
    return b.getvalue().decode("latin-1")


MEDIA = "FAKE-MEDIA-0123456789" * 10


def spec(**over):
    s = {
        "format": "ewf", "media": MEDIA,
        "acquisition": {"md5": hashlib.md5(MEDIA.encode()).hexdigest(), "case_number": "CR-42/2026",
                        "examiner": "A. Examiner", "acquisition_date": "2026-03-01 10:00:00"},
        "volumes": [
            {"id": "p1", "fs_type": "ntfs", "entries": [
                {"path": "/Users", "is_dir": True},
                {"path": "/Users/Ravi", "is_dir": True},
                {"path": "/Users/Ravi/NTUSER.DAT", "data": "regf hive bytes for ravi"},
                {"path": "/Users/Ravi/notes.txt", "data": "meet the courier at the harbour on friday",
                 "ads": {"Zone.Identifier": "[ZoneTransfer]\nZoneId=3\n"}},
                {"path": "/Users/Ravi/notes.txt", "data": "an older deleted version of the notes", "deleted": True},
                {"path": "/Users/Ravi/old_plan.txt", "data": "deleted plan with pineapple codeword",
                 "deleted": True},
                {"path": "/Users/Ravi/bundle.zip", "data": "__ZIP__"},
                {"path": "/Windows", "is_dir": True},
                {"path": "/Windows/System32", "is_dir": True},
                {"path": "/Windows/System32/kernel32.dll", "data": "MZ fake dll"},
                {"path": "/Windows/System32/config", "is_dir": True},
                {"path": "/Windows/System32/config/SYSTEM", "data": "regf system hive"},
                {"path": "/Windows/Prefetch", "is_dir": True},
                {"path": "/Windows/Prefetch/CALC.EXE-1234.pf", "data": "MAM prefetch"},
                {"path": "/Program Files", "is_dir": True},
                {"path": "/Program Files/App", "is_dir": True},
                {"path": "/Program Files/App/app.exe", "data": "MZ app"},
                {"path": "/pagefile.sys", "data": "PAGE" * 50},
                {"path": "/$Recycle.Bin", "is_dir": True},
                {"path": "/$Recycle.Bin/S-1-5-21", "is_dir": True},
                {"path": "/$Recycle.Bin/S-1-5-21/$IAB12CD.txt", "data": "$I metadata"},
                {"path": "/$Recycle.Bin/S-1-5-21/$RAB12CD.txt", "data": "recycled secret ledger"},
                {"path": "/$OrphanFiles/lost/fragment.txt", "data": "orphaned fragment walrus", "deleted": True},
            ]},
            {"id": "p2", "fs_type": None, "encrypted": "bitlocker", "unlocked": False, "key": "111111-222222"},
            {"id": "vss1", "scheme": "vss", "fs_type": "ntfs", "created": "2024-03-01T08:00:00",
             "entries": [{"path": "/shadow.txt", "data": "shadow copy content"}]},
        ],
    }
    zipdata = _zip({"inner/a.txt": b"zip member alpha text", "inner/b.txt": b"zip member beta text"})
    for e in s["volumes"][0]["entries"]:
        if e.get("data") == "__ZIP__":
            e["data"] = zipdata
    s.update(over)
    return s


# the zip data is carried as latin-1 text in the JSON spec; encode it back to the original bytes
_orig_init = FakeEntry.__init__


def _init(self, image_path, vol_id, sp, idx):
    _orig_init(self, image_path, vol_id, sp, idx)
    if sp["path"].endswith(".zip"):
        self._data[None] = sp["data"].encode("latin-1")
        self.size = len(self._data[None])


FakeEntry.__init__ = _init


@pytest.fixture
def engine():
    ii.set_engine(FakeEngine)
    FakeEngine.fail_once = set()
    FakeEngine.opened = []
    yield FakeEngine
    ii.set_engine(None)


def _image(tmp_path, **over) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    p = tmp_path / "laptop.E01"
    p.write_text(json.dumps(spec(**over)), encoding="utf-8")
    return str(p)


def _ingest(tmp_path, options=None, **over):
    img = _image(tmp_path, **over)
    case = Case.create(str(tmp_path / "ws"), "Image Case", examiner="tester")
    cp = case.path
    ev_id, job_id = add_evidence(case, img, "Laptop", "Ravi", {"workers": 0, **(options or {})}, "tester",
                                 kind="image")
    case.close()
    run_job(cp, job_id)
    return cp, ev_id, job_id


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _items(con) -> dict[str, sqlite3.Row]:
    return {r["vpath"]: r for r in con.execute("SELECT * FROM items")}


def _meta(r) -> dict:
    return json.loads(r["meta"]) if r["meta"] else {}


V = "ev1:/Partition 1 (NTFS)"


# ======================================================================
# system paths table
# ======================================================================
@pytest.mark.parametrize("path,expected", [
    ("/Windows/System32/kernel32.dll", "system"),
    ("/Windows/WinSxS/amd64_x/foo.dll", "system"),
    ("/Windows/System32/DriverStore/FileRepository/x.inf", "system"),
    ("/Program Files (x86)/Vendor/x.exe", "system"),
    ("/ProgramData/Vendor/cache.bin", "system"),
    ("/pagefile.sys", "bulk"),
    ("/hiberfil.sys", "bulk"),
    ("/$MFT", "bulk"),
    ("/Users/Ravi/Documents/plan.docx", "user"),
    ("/$Recycle.Bin/S-1-5-21/$RAB12CD.txt", "user"),
    ("/$Recycle.Bin/S-1-5-21/$IAB12CD.txt", "artifact"),
    ("/Users/Ravi/NTUSER.DAT", "artifact"),
    ("/Users/Ravi/AppData/Local/Microsoft/Windows/UsrClass.dat", "artifact"),
    ("/Windows/System32/config/SYSTEM", "artifact"),
    ("/Windows/System32/config/SOFTWARE", "artifact"),
    ("/Windows/AppCompat/Programs/Amcache.hve", "artifact"),
    ("/Windows/System32/winevt/Logs/Security.evtx", "artifact"),
    ("/Windows/Prefetch/CALC.EXE-1234.pf", "artifact"),
    ("/Windows/System32/sru/SRUDB.dat", "artifact"),
    ("/ProgramData/Microsoft/Windows/Start Menu/Programs/Startup/evil.lnk", "artifact"),
    ("/Users/R/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/1b4dd67f29cb1962.automaticDestinations-ms",
     "artifact"),
    ("/$Extend/$UsnJrnl:$J", "artifact"),
    ("/$LogFile", "artifact"),
    ("/$Extend/$ObjId", "bulk"),
    ("/System/Library/CoreServices/SystemVersion.plist", "artifact"),
    ("/System/Library/Kernels/kernel", "system"),
    ("/Library/Frameworks/x.framework/x", "system"),
    ("/Users/ravi/Library/Mail/V9/x.emlx", "user"),
    ("/usr/bin/ls", "system"),
    ("/var/lib/dpkg/status", "system"),
    ("/var/log/auth.log", "artifact"),
    ("/home/ravi/notes.txt", "user"),
    ("/Windows/System32/kernel32.dll:Zone.Identifier", "system"),
])
def test_system_paths_table(path, expected):
    assert classify(path) == expected


def test_system_paths_case_and_separators():
    assert classify("\\WINDOWS\\system32\\KERNEL32.DLL") == "system"
    assert is_artifact("/users/ravi/ntuser.dat")


# ======================================================================
# scan: vpaths, deleted, orphans, ADS, volumes
# ======================================================================
def test_scan_tree_vpaths_deleted_orphans_ads(tmp_path, engine):
    cp, ev, _ = _ingest(tmp_path)
    con = _con(cp)
    it = _items(con)
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    # volumes: partition 1, locked BitLocker partition 2, no VSS (include_vss default false)
    assert it[V]["is_dir"] == 1 and it[V]["parent_id"] == it["ev1:/"]["id"]
    locked = [vp for vp in it if vp.startswith("ev1:/Partition 2")]
    assert locked == ["ev1:/Partition 2 (BitLocker locked)"]
    assert it[locked[0]]["status"] == "encrypted"
    assert not any("VSS" in vp for vp in it)
    # files and folders
    notes = it[f"{V}/Users/Ravi/notes.txt"]
    assert notes["parent_id"] == it[f"{V}/Users/Ravi"]["id"]
    assert notes["sha256"] == hashlib.sha256(b"meet the courier at the harbour on friday").hexdigest()
    assert notes["ctime"] is not None and notes["mtime"] is not None
    # ADS child
    ads = it[f"{V}/Users/Ravi/notes.txt:Zone.Identifier"]
    assert ads["parent_id"] == notes["id"] and ads["name"] == "notes.txt:Zone.Identifier"
    assert ads["sha256"] == hashlib.sha256(b"[ZoneTransfer]\nZoneId=3\n").hexdigest()
    fs = con.execute("SELECT * FROM fs_meta WHERE item_id=?", (ads["id"],)).fetchone()
    assert fs["stream"] == "Zone.Identifier"
    # deleted entry with the same name as a live one -> variant vpath, same folder, deleted=1
    dv = it[f"{V}/Users/Ravi/notes.txt [deleted]"]
    assert dv["parent_id"] == notes["parent_id"]
    assert con.execute("SELECT deleted FROM fs_meta WHERE item_id=?", (dv["id"],)).fetchone()[0] == 1
    assert dv["sha256"] == hashlib.sha256(b"an older deleted version of the notes").hexdigest()   # recovered
    old = it[f"{V}/Users/Ravi/old_plan.txt"]
    assert con.execute("SELECT deleted FROM fs_meta WHERE item_id=?", (old["id"],)).fetchone()[0] == 1
    # orphan: parent folder not in the tree -> [Orphaned files]
    orph = it[f"{V}/[Orphaned files]/fragment.txt"]
    assert it[f"{V}/[Orphaned files]"]["is_dir"] == 1
    assert orph["parent_id"] == it[f"{V}/[Orphaned files]"]["id"]
    # fs_meta + locator
    f = con.execute("SELECT * FROM fs_meta WHERE item_id=?", (notes["id"],)).fetchone()
    assert f["volume_id"] == "p1" and f["fs_type"] == "ntfs" and f["deleted"] == 0 and f["mft_entry"] is not None
    assert f["fn_created"] == T0 - 100 and f["owner_sid"].startswith("S-1-5-21")
    assert json.loads(f["locator"])["path"] == "/Users/Ravi/notes.txt"
    # container inside the image expanded exactly as for folder files
    a = it[f"{V}/Users/Ravi/bundle.zip!/inner/a.txt"]
    assert a["archive_depth"] == 1 and a["sha256"] == hashlib.sha256(b"zip member alpha text").hexdigest()
    hit = con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH 'courier'").fetchall()
    assert [r[0] for r in hit] == [notes["id"]]
    # acquisition metadata stored
    row = con.execute("SELECT * FROM evidence_image WHERE evidence_id=?", (ev,)).fetchone()
    assert row["format"] == "ewf" and json.loads(row["acquisition"])["case_number"] == "CR-42/2026"
    assert row["verify_status"] == "not_run" and row["profile"] == "user_first" and row["scan_complete"] == 1


def test_include_vss_adds_shadow_volume(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path, {"include_vss": True})
    it = _items(_con(cp))
    assert "ev1:/VSS 1 (NTFS 2024-03-01)/shadow.txt" in it


def test_bitlocker_key_unlocks(tmp_path, engine):
    s = spec()
    s["volumes"][1].update({"fs_type": "ntfs", "entries": [{"path": "/secret.txt", "data": "bitlocker secret"}]})
    p = tmp_path / "bl.E01"
    p.write_text(json.dumps(s))
    case = Case.create(str(tmp_path / "ws"), "BL")
    cp = case.path
    _, job = add_evidence(case, str(p), "BL", None, {"workers": 0, "bitlocker_keys": ["111111-222222"]}, None,
                          kind="image")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    assert "ev1:/Partition 2 (NTFS)/secret.txt" in _items(con)
    # the key is never written to the audit trail
    assert "111111-222222" not in json.dumps([tuple(r) for r in con.execute("SELECT * FROM audit")])


# ======================================================================
# profiles + allow-list
# ======================================================================
def _listed(r) -> bool:
    return _meta(r).get("processing") == "listed_only"


def test_user_first_allow_list_and_listed_only(tmp_path, engine):
    cp, ev, _ = _ingest(tmp_path)
    con = _con(cp)
    it = _items(con)
    ntuser = it[f"{V}/Users/Ravi/NTUSER.DAT"]
    assert not _listed(ntuser) and ntuser["sha256"] and ntuser["stored"] == 1
    for p in ("/Windows/System32/config/SYSTEM", "/Windows/Prefetch/CALC.EXE-1234.pf",
              "/$Recycle.Bin/S-1-5-21/$IAB12CD.txt", "/$Recycle.Bin/S-1-5-21/$RAB12CD.txt"):
        assert not _listed(it[V + p]) and it[V + p]["sha256"], p
    for p in ("/Windows/System32/kernel32.dll", "/Program Files/App/app.exe", "/pagefile.sys"):
        r = it[V + p]
        assert _listed(r), p
        assert r["sha256"] is None and r["stored"] == 0 and r["size"] is not None and r["mtime"] is not None
        assert r["category"]   # name-based type for listing
    assert _meta(it[V + "/Windows/System32/kernel32.dll"])["listed_reason"].startswith("Windows directory")
    # listed-only items are searchable by name, never by content
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'kernel32'").fetchone()[0] == 1
    notes = json.loads(con.execute("SELECT notes FROM evidence_image").fetchone()[0])
    assert notes["scan"]["listed_only_total"] == 3
    assert notes["scan"]["deleted_total"] == 3


def test_triage_profile(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path, {"image_profile": "triage"})
    it = _items(_con(cp))
    assert _listed(it[f"{V}/Users/Ravi/old_plan.txt"])               # deleted: list only
    assert _listed(it[f"{V}/Windows/System32/kernel32.dll"])
    assert not _listed(it[f"{V}/Users/Ravi/NTUSER.DAT"])              # artifacts still processed
    assert not _listed(it[f"{V}/Users/Ravi/notes.txt"]) and it[f"{V}/Users/Ravi/notes.txt"]["sha256"]
    assert sum(1 for r in it.values() if _listed(r)) == 6             # 3 OS + 3 deleted


def test_full_and_full_carve_profiles(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path, {"image_profile": "full"})
    it = _items(_con(cp))
    assert not _listed(it[f"{V}/Windows/System32/kernel32.dll"]) and it[f"{V}/Windows/System32/kernel32.dll"]["sha256"]
    assert _listed(it[f"{V}/pagefile.sys"])                            # bulk OS files: always listed
    cp2, _, _ = _ingest(tmp_path / "c", {"image_profile": "full_carve"})
    con = _con(cp2)
    notes = json.loads(con.execute("SELECT notes FROM evidence_image").fetchone()[0])
    assert notes["carve"]["status"] == "complete"          # carving ran (fake engine: no readable volume)
    assert not _listed(_items(con)[f"{V}/Windows/System32/kernel32.dll"])


def test_hash_system_files_and_store_all(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path, {"hash_system_files": True})
    it = _items(_con(cp))
    k = it[f"{V}/Windows/System32/kernel32.dll"]
    assert _listed(k) and k["sha256"] == hashlib.sha256(b"MZ fake dll").hexdigest() and k["stored"] == 0
    cp2, _, _ = _ingest(tmp_path / "b", {"store_natives_profile": "all"})
    case = Case(cp2)
    k = _items(case.db)[f"{V}/Windows/System32/kernel32.dll"]
    assert _listed(k) and k["stored"] == 1 and case.cas.read(k["sha256"]) == b"MZ fake dll"
    case.close()


def test_store_natives_none(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path, {"store_natives_profile": "none"})
    case = Case(cp)
    n = _items(case.db)[f"{V}/Users/Ravi/notes.txt"]
    assert n["sha256"] and n["stored"] == 0
    assert case.info().get("self_contained") == "0"
    case.close()


# ======================================================================
# verification
# ======================================================================
def _verify(cp, ev):
    case = Case(cp)
    jid = ii.create_verify_job(case, ev, "tester")
    case.close()
    run_job(cp, jid)          # dispatched by kind (own process in production)
    con = _con(cp)
    return con, jid


@pytest.mark.parametrize("over,status", [
    ({}, "match"),
    ({"acquisition": {"md5": "0" * 31 + "1"}}, "mismatch"),
    ({"acquisition": {"case_number": "x"}}, "no_stored_hash"),
    ({"hash_error": True}, "error"),
])
def test_verification_statuses(tmp_path, engine, over, status):
    cp, ev, _ = _ingest(tmp_path, **over)
    con, jid = _verify(cp, ev)
    row = con.execute("SELECT verify_status, verify_result FROM evidence_image").fetchone()
    assert row[0] == status
    res = json.loads(row[1])
    if status in ("match", "mismatch"):
        assert res["stored"]["md5"] and res["computed"]["md5"] == hashlib.md5(MEDIA.encode()).hexdigest()
    a = con.execute("SELECT detail FROM audit WHERE action='image.verify'").fetchone()
    assert json.loads(a[0])["status"] == status
    j = con.execute("SELECT status, done, total FROM jobs WHERE id=?", (jid,)).fetchone()
    assert j[0] == ("failed" if status == "error" else "done")
    if status != "error":                 # finished job shows bytes hashed == media size
        assert j[1] == j[2] == len(MEDIA)
    from analyser.api.insights import insights
    from analyser.features.images import evidence_image_info
    info = evidence_image_info(con, ev)
    assert info["verify_status"] == status and info["acquisition"]
    out = []
    from analyser.features.images import image_insights
    image_insights(con, lambda lvl, t, d, a=None: out.append((lvl, t)))
    if status == "mismatch":
        assert out and out[0][0] == "alert"


def test_verify_option_queues_parallel_job_and_not_run_insight(tmp_path, engine):
    img = _image(tmp_path)
    case = Case.create(str(tmp_path / "ws"), "V")
    ev, job = add_evidence(case, img, "L", None, {"workers": 0, "verify_image": True}, None, kind="image")
    assert ii.queued_verify_jobs(case.db, ev)
    case.close()
    con = _con(case.path)
    from analyser.features.images import evidence_image_info, image_insights
    assert "not re-verified" in evidence_image_info(con, ev)["verification_statement"]
    out = []
    image_insights(con, lambda lvl, t, d, a=None: out.append((lvl, t)))
    assert out == [("info", "1 disk image was not re-verified by this tool")]


# ======================================================================
# resume + retry
# ======================================================================
class Boom(BaseException):
    pass


def test_resume_after_interruption(tmp_path, engine, monkeypatch):
    ref_cp, _, _ = _ingest(tmp_path / "ref")
    ref = {vp: (r["sha256"], r["status"]) for vp, r in _items(_con(ref_cp)).items()}

    monkeypatch.setattr(jobmod, "COMMIT_EVERY_N", 1)
    monkeypatch.setattr(jobmod, "WRITER_GAP_S", 0.0)
    real = jobmod.process_task
    state = {"armed": True}

    def flaky(task):
        if state["armed"] and task["name"] == "b.txt":      # second zip member: container half expanded
            state["armed"] = False
            raise Boom()
        return real(task)

    monkeypatch.setattr(jobmod, "process_task", flaky)
    img = _image(tmp_path)
    case = Case.create(str(tmp_path / "ws"), "Resume")
    cp = case.path
    ev, job = add_evidence(case, img, "Laptop", "Ravi", {"workers": 0}, "tester", kind="image")
    case.close()
    with pytest.raises(Boom):
        run_job(cp, job)
    con = _con(cp)
    done_before = {r[0] for r in con.execute("SELECT vpath FROM items WHERE sha256 IS NOT NULL")}
    assert f"{V}/Users/Ravi/bundle.zip!/inner/a.txt" in done_before      # partial progress was committed
    assert con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "failed"
    ids_before = {r[0]: r[1] for r in con.execute("SELECT vpath, id FROM items WHERE archive_depth=0")}
    con.close()
    # re-run the job (as the Processor does): resumes, nothing purged
    c = Case(cp)
    c.db.execute("UPDATE jobs SET status='queued', pid=NULL WHERE id=?", (job,))
    c.db.commit()
    c.close()
    FakeEngine.opened = []
    run_job(cp, job)
    con = _con(cp)
    got = {vp: (r["sha256"], r["status"]) for vp, r in _items(con).items()}
    assert got == ref
    ids_after = {r[0]: r[1] for r in con.execute("SELECT vpath, id FROM items WHERE archive_depth=0")}
    assert all(ids_after[vp] == i for vp, i in ids_before.items())        # same rows, not re-created
    assert "/Users/Ravi/NTUSER.DAT" not in FakeEngine.opened            # completed items are not read again
    assert con.execute("SELECT COUNT(*) FROM audit WHERE action='ingest.resume'").fetchone()[0] == 1
    assert con.execute("SELECT status FROM evidence").fetchone()[0] == "done"


def test_resume_skips_completed_items(tmp_path, engine):
    cp, ev, job = _ingest(tmp_path)
    c = Case(cp)
    # pretend the process died after the scan + some items: two items not processed yet
    c.db.execute("UPDATE items SET sha256=NULL, md5=NULL, sha1=NULL WHERE vpath IN (?, ?)",
                 (f"{V}/Users/Ravi/notes.txt", f"{V}/Users/Ravi/NTUSER.DAT"))
    c.db.execute("UPDATE jobs SET status='queued', pid=NULL WHERE id=?", (job,))
    c.db.commit()
    n_before = c.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    c.close()
    FakeEngine.opened = []
    run_job(cp, job)
    assert sorted(FakeEngine.opened) == ["/Users/Ravi/NTUSER.DAT", "/Users/Ravi/notes.txt"]
    con = _con(cp)
    assert con.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n_before
    assert con.execute("SELECT sha256 FROM items WHERE vpath=?", (f"{V}/Users/Ravi/notes.txt",)).fetchone()[0]


def test_retry_reopens_image_items_via_locator(tmp_path, engine):
    FakeEngine.fail_once = {"/Users/Ravi/old_plan.txt"}
    cp, ev, _ = _ingest(tmp_path, {"store_natives_profile": "none"})
    con = _con(cp)
    r = con.execute("SELECT id, status, status_detail FROM items WHERE vpath=?",
                    (f"{V}/Users/Ravi/old_plan.txt",)).fetchone()
    assert r["status"] == "error" and "unreadable" in r["status_detail"]
    con.close()
    from analyser.ingest.retry import create_retry_jobs
    case = Case(cp)
    jobs = create_retry_jobs(case, ev, ["error"], None, {}, "tester")
    case.close()
    run_job(cp, jobs[0]["job_id"])
    con = _con(cp)
    r = con.execute("SELECT status, sha256 FROM items WHERE vpath=?", (f"{V}/Users/Ravi/old_plan.txt",)).fetchone()
    assert r["status"] == "ok" and r["sha256"] == hashlib.sha256(b"deleted plan with pineapple codeword").hexdigest()


# ======================================================================
# API
# ======================================================================
@pytest.fixture
def client(tmp_path, engine, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    ws = tmp_path / "ws"
    ws.mkdir()
    app = create_app(str(ws))
    with TestClient(app) as c:
        yield c, ws


def test_api_probe_add_info_fs_tree(tmp_path, client):
    c, ws = client
    img = _image(tmp_path)
    r = c.post("/api/process/image-probe", json={"path": img})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["format"] == "ewf" and p["stored_hashes"]["md5"]
    assert [v["display"] for v in p["volumes"]] == ["Partition 1 (NTFS)", "Partition 2 (BitLocker locked)"]
    assert c.post("/api/process/image-probe", json={"path": str(tmp_path / "nope.E01")}).status_code == 400
    pv = c.post("/api/process/image-probe", json={"path": img, "include_vss": True}).json()
    assert [v["id"] for v in pv["volumes"]] == ["p1", "p2", "vss1"]
    cid = c.post("/api/cases", json={"name": "Img API"}).json()["id"]
    r = c.post(f"/api/cases/{cid}/evidence", json={"kind": "image", "path": img, "label": "Laptop",
                                                   "options": {"workers": 0}})
    assert r.status_code == 200, r.text
    ev, job = r.json()["evidence_id"], r.json()["job_id"]
    case_path = next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
    run_job(case_path, job)
    d = c.get(f"/api/cases/{cid}").json()
    assert d["evidence"][0]["kind"] == "image"
    st = c.get(f"/api/cases/{cid}/process/status").json()
    assert st["evidence"][0]["kind"] == "image"
    info = c.get(f"/api/cases/{cid}/evidence/{ev}/image").json()
    assert info["format"] == "ewf" and info["verify_status"] == "not_run" and info["verify_job"] is None
    con = _con(case_path)
    nid = con.execute("SELECT id FROM items WHERE vpath=?", (f"{V}/Users/Ravi/old_plan.txt",)).fetchone()[0]
    kid = con.execute("SELECT id FROM items WHERE vpath=?", (f"{V}/Windows/System32/kernel32.dll",)).fetchone()[0]
    sys32 = con.execute("SELECT id FROM items WHERE vpath=?", (f"{V}/Windows/System32",)).fetchone()[0]
    ravi = con.execute("SELECT id FROM items WHERE vpath=?", (f"{V}/Users/Ravi",)).fetchone()[0]
    fs = c.get(f"/api/cases/{cid}/items/{nid}/fs").json()
    assert fs["deleted"] is True and fs["volume_id"] == "p1" and fs["volume"]["display"] == "Partition 1 (NTFS)"
    assert "locator" not in fs and fs["fn_created"]
    fs = c.get(f"/api/cases/{cid}/items/{kid}/fs").json()
    assert fs["processing"] == "listed_only"
    tree = {n["name"]: n for n in c.get(f"/api/cases/{cid}/tree", params={"parent_id": sys32}).json()}
    assert tree["kernel32.dll"]["listed_only"] is True and tree["kernel32.dll"]["deleted"] is False
    ch = c.get(f"/api/cases/{cid}/items/{ravi}/children").json()
    kids = {n["name"]: n for n in (ch["items"] if isinstance(ch, dict) else ch)}
    assert kids["old_plan.txt"]["deleted"] is True and kids["old_plan.txt"]["listed_only"] is False
    # verification job via API (process spawn stubbed) then run
    r = c.post(f"/api/cases/{cid}/evidence/{ev}/verify")
    assert r.status_code == 200, r.text
    run_job(case_path, r.json()["id"])
    assert c.get(f"/api/cases/{cid}/evidence/{ev}/image").json()["verify_status"] == "match"
    ov = c.get(f"/api/cases/{cid}/overview").json()
    assert not any("not re-verified" in i["title"] for i in ov["insights"])
    assert c.post(f"/api/cases/{cid}/evidence/{ev}/resume").status_code == 409   # finished: nothing to resume
    cc = Case(case_path)
    cc.db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
    cc.db.commit()
    cc.close()
    r = c.post(f"/api/cases/{cid}/evidence/{ev}/resume")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    n_before = _con(case_path).execute("SELECT COUNT(*) FROM items").fetchone()[0]
    run_job(case_path, job)
    con2 = _con(case_path)
    assert con2.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n_before
    assert con2.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    assert c.get(f"/api/cases/{cid}/items/{ravi}/fs").status_code == 200       # folders have fs_meta too
    assert c.get(f"/api/cases/{cid}/items/1/fs").status_code == 404             # evidence root: no fs_meta


# ======================================================================
# volume selection (Processor wizard: options.volumes) + per-volume counts
# ======================================================================
def test_volume_selection_and_counts(tmp_path, engine):
    cp, ev, _ = _ingest(tmp_path, {"volumes": ["p2", "vss1"]})
    con = _con(cp)
    it = _items(con)
    assert not any(vp.startswith(V) for vp in it)                         # p1 excluded
    assert "ev1:/VSS 1 (NTFS 2024-03-01)/shadow.txt" in it                 # explicitly selected VSS
    vols = {v["id"]: v for v in json.loads(con.execute("SELECT volumes FROM evidence_image").fetchone()[0])}
    assert vols["p1"]["included"] is False and vols["p1"]["status"] == "excluded" and vols["p1"]["items"] == 0
    assert vols["p2"]["included"] is True and vols["p2"]["status"] == "encrypted"
    assert vols["vss1"]["included"] is True and vols["vss1"]["items"] == 1 and vols["vss1"]["status"] == "ok"


def test_volume_counts_default(tmp_path, engine):
    cp, _, _ = _ingest(tmp_path)
    con = _con(cp)
    vols = {v["id"]: v for v in json.loads(con.execute("SELECT volumes FROM evidence_image").fetchone()[0])}
    assert set(vols) == {"p1", "p2"}                                       # VSS not offered unless include_vss
    p1 = vols["p1"]
    assert p1["included"] and p1["status"] == "ok" and p1["listed_only"] == 3 and p1["deleted"] == 3
    assert p1["items"] == con.execute("SELECT COUNT(*) FROM fs_meta WHERE volume_id='p1'").fetchone()[0]


def test_volumes_option_normalised():
    from analyser.ingest.options import normalise_options
    assert normalise_options({})["volumes"] is None
    assert normalise_options({"volumes": ["p1", " p2 ", ""]})["volumes"] == ["p1", "p2"]
    assert normalise_options({"volumes": "p1,vss2"})["volumes"] == ["p1", "vss2"]
    assert normalise_options({"volumes": []})["volumes"] == []


def test_verify_job_done_equals_total_at_completion(tmp_path, engine):
    cp, ev, _ = _ingest(tmp_path, partial_progress=True)
    con, jid = _verify(cp, ev)
    st, done, total = con.execute("SELECT status, done, total FROM jobs WHERE id=?", (jid,)).fetchone()
    assert st == "done" and done == total == len(MEDIA)


# ======================================================================
# real engine + real fixture (tests/fixtures/images, ground truth from the build script)
# ======================================================================
FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")
E01 = os.path.join(FIX, "synth_mbr.E01")


def _real_engine_ok() -> bool:
    try:
        import analyser.image as m
        return os.path.isfile(E01) and m.capabilities().get("ewf", {}).get("available", False)
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _real_engine_ok(), reason="analyser.image / libewf or fixture not available")
@pytest.mark.parametrize("workers", [0, 2])
def test_real_e01_matches_ground_truth(tmp_path, workers):
    ii.set_engine(None)
    truth = json.load(open(os.path.join(FIX, "synth_truth.json"), encoding="utf-8"))["synth_mbr.raw"]
    st0 = os.stat(E01)
    sha0 = hashlib.sha256(open(E01, "rb").read()).hexdigest()
    case = Case.create(str(tmp_path / "ws"), "Real E01")
    cp = case.path
    ev, job = add_evidence(case, E01, "Synth", None, {"workers": workers}, None, kind="image")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    rows = {(r["volume_id"], r["fs_path"]): r for r in con.execute(
        "SELECT f.volume_id, f.fs_path, f.deleted, f.stream, i.* FROM fs_meta f JOIN items i ON i.id=f.item_id")}
    n_checked = 0
    for vid, entries in truth["volumes"].items():
        for t in entries:
            if "*" in t["path"]:
                continue
            r = rows.get((vid, t["path"]))
            assert r is not None, (vid, t["path"])
            assert bool(r["deleted"]) == t["deleted"], t["path"]
            assert r["vpath"].startswith(f"ev{ev}:/Partition {vid[1:]} (")
            if t.get("link_target"):
                assert r["status"] == "unsupported" and "symbolic link" in r["status_detail"]
                continue
            if t.get("sha256") and not t["is_dir"]:
                assert r["sha256"] == t["sha256"], (vid, t["path"])
                n_checked += 1
            for s, h in (t.get("streams") or {}).items():
                a = rows[(vid, f"{t['path']}:{s}")]
                assert a["sha256"] == h and a["parent_id"] == r["id"] and a["vpath"] == f"{r['vpath']}:{s}"
    assert n_checked >= 20
    orphan = rows[("p1", "/[Orphaned files]/orphan_me.txt")]
    assert orphan["vpath"] == f"ev{ev}:/Partition 1 (NTFS)/[Orphaned files]/orphan_me.txt"
    info = json.loads(con.execute("SELECT acquisition FROM evidence_image").fetchone()[0])
    assert info["case_number"] == "CASE-2023-001"
    con.close()
    # verification against the stored MD5 + SHA1
    case = Case(cp)
    vj = ii.create_verify_job(case, ev, None)
    case.close()
    run_job(cp, vj)
    con = _con(cp)
    row = con.execute("SELECT verify_status, verify_result FROM evidence_image").fetchone()
    assert row[0] == "match", row[1]
    assert json.loads(row[1])["computed"]["md5"] == truth["md5"]
    # evidence never modified
    assert os.stat(E01).st_mtime == st0.st_mtime
    assert hashlib.sha256(open(E01, "rb").read()).hexdigest() == sha0
