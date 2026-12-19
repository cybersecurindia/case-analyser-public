"""Scan-time totals of a disk-image ingest, per category of top-level item, for the exception-report reconciliation
(analyser/features/exceptions.py).

A disk-image evidence holds more than the files of its file systems. Besides the file-system entries the ingest adds
items that are produced by the tool or come from somewhere other than the live file system, and each must be
reconciled on its own line, never counted as "source file bytes":

  file_system       files of the walked file systems (live and deleted entries, orphans, links)
  ads               alternate data streams of those files - counted at scan, but their size is only known once
                    the stream is read (it is measured while hashing), so the scan records no bytes for them
  vss               files of volume shadow copies (an older state of a volume, not the live file system)
  recovered_object  APFS objects recovered from older checkpoints ("[Recovered APFS objects]")
  unallocated       the virtual "[Unallocated clusters]" item of a volume - a read-only view over the unallocated
                    runs, never processed; its size is the sum of the runs, not a file
  carved            files carved from unallocated space / the volume ("[Carved files]")
  slack             data recovered from file slack ("[File slack]")
  metacarved        files recovered by metadata carving ("[Recovered by metadata carving]")

The image ingest records, at scan time, how many items (and bytes) it added per category
(ImageIngestor.scan_totals -> jobs.result["scan_totals"]); the reconciliation compares those numbers with the
manifest, category by category. Carved, file-slack and metadata-carved items are recorded at scan as one group
("carving") because they are added by separate modules; the manifest shows each of them on its own line.
"""
from __future__ import annotations

import json

VERSION = 1

DERIVED = ("vss", "recovered_object", "unallocated", "carved", "slack", "metacarved")
CARVING = ("carved", "slack", "metacarved")
SCAN_KEYS = ("file_system", "ads", "vss", "recovered_object", "unallocated", "carving")

LABELS = {
    "file_system": "File-system entries",
    "ads": "Alternate data streams",
    "vss": "Volume shadow copy files",
    "recovered_object": "Recovered APFS objects",
    "unallocated": "Unallocated clusters (virtual items)",
    "carved": "Carved files",
    "slack": "File slack",
    "metacarved": "Recovered by metadata carving",
    "carving": "Carved files + file slack + metadata carving",
}

EXPLAIN = {
    "vss": "Files of volume shadow copies: an earlier state of a volume, reconciled separately from the live "
           "file system.",
    "recovered_object": "APFS file-system objects recovered from older checkpoints; not part of the current "
                        "file-system tree.",
    "unallocated": "One virtual item per volume: a read-only view over the volume's unallocated clusters (its "
                   "size is the sum of the unallocated runs). It is not a file and is not processed; it is listed "
                   "as 'not supported' and opened in the hex viewer. Carving recovers files from this space.",
    "carved": "Files recovered by signature carving from unallocated space (or the whole volume). Original names "
              "and paths are unknown; sizes are the carved lengths.",
    "slack": "Data recovered from file slack (the unused tail of the last cluster of a file).",
    "metacarved": "Files recovered from orphaned file-system records (metadata carving); sizes are the sizes "
                  "recorded in those records.",
}

REC_ROOT = "[Recovered APFS objects]"


def category(vpath: str | None, virtual, carved_source, metacarved, volume_id, stream) -> str:
    """Category of one top-level, non-folder item. ``carved_source`` is None for items that were not carved."""
    if virtual:
        return "unallocated"
    if carved_source is not None:
        return "slack" if carved_source == "slack" else "carved"
    if metacarved:
        return "metacarved"
    if f"/{REC_ROOT}/" in (vpath or ""):
        return "recovered_object"
    if volume_id is not None and str(volume_id).lower().startswith("vss"):
        return "vss"
    if stream:
        return "ads"
    return "file_system"


def scan_key(cat: str) -> str:
    return "carving" if cat in CARVING else cat


# SQL twin of category() over items i (computed by SQLite, compared with the per-item classification)
SQL_CATEGORY = (
    "CASE WHEN json_valid(i.meta) AND json_extract(i.meta, '$.virtual') IS NOT NULL THEN 'unallocated' "
    "WHEN json_valid(i.meta) AND json_extract(i.meta, '$.carved') IS NOT NULL THEN "
    "  CASE WHEN json_extract(i.meta, '$.carved.source') = 'slack' THEN 'slack' ELSE 'carved' END "
    "WHEN json_valid(i.meta) AND json_extract(i.meta, '$.metacarved') IS NOT NULL THEN 'metacarved' "
    "WHEN instr(i.vpath, '/[Recovered APFS objects]/') > 0 THEN 'recovered_object' "
    "WHEN lower(COALESCE((SELECT f.volume_id FROM fs_meta f WHERE f.item_id = i.id), '')) LIKE 'vss%' THEN 'vss' "
    "WHEN (SELECT f.stream FROM fs_meta f WHERE f.item_id = i.id) IS NOT NULL "
    "  AND (SELECT f.stream FROM fs_meta f WHERE f.item_id = i.id) <> '' THEN 'ads' "
    "ELSE 'file_system' END")

# extra item columns needed by category() (appended to the exception-report item query)
SQL_COLUMNS = (
    "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.virtual') END, "
    "CASE WHEN json_valid(i.meta) AND json_extract(i.meta, '$.carved') IS NOT NULL "
    "THEN COALESCE(json_extract(i.meta, '$.carved.source'), 'unallocated') END, "
    "CASE WHEN json_valid(i.meta) AND json_extract(i.meta, '$.metacarved') IS NOT NULL THEN 1 END, "
    "(SELECT f.volume_id FROM fs_meta f WHERE f.item_id = i.id), "
    "(SELECT f.stream FROM fs_meta f WHERE f.item_id = i.id)")
COLUMN_KEYS = ("c_virtual", "c_carved", "c_metacarved", "c_volume", "c_stream")


def row_category(r: dict) -> str:
    return category(r.get("vpath"), r.get("c_virtual"), r.get("c_carved"), r.get("c_metacarved"),
                    r.get("c_volume"), r.get("c_stream"))


def manifest_by_category(db, ev_id: int) -> dict:
    """{category: {'items', 'bytes'}} of the top-level, non-folder items of an evidence (SQL)."""
    out = {}
    for cat, n, b in db.execute(
            f"SELECT {SQL_CATEGORY} AS cat, COUNT(*), COALESCE(SUM(i.size), 0) FROM items i WHERE i.evidence_id=? "
            "AND i.is_dir=0 AND i.archive_depth=0 GROUP BY cat", (ev_id,)):
        out[cat] = {"items": n, "bytes": b}
    return out


# ---------------------------------------------------------------------------------------------- scan side
class Tally:
    """Per-category counters kept by ImageIngestor during the scan phase."""

    def __init__(self, ing, complete: bool):
        self.ing = ing
        self.complete = complete
        self.cats: dict[str, dict] = {k: {"items": 0, "bytes": 0} for k in SCAN_KEYS}
        self.carried: dict | None = None
        self.files0 = ing.counts.get("files", 0)
        self.bytes0 = ing.bytes_real
        self.walk_items = 0
        self.walk_bytes = 0

    def carry_over(self) -> None:
        """Resumed / re-walking job: top-level items already in the case when the scan starts (an interrupted
        attempt of this job, or the quick-triage items an upgrade re-uses) are not counted again by the walk."""
        db = self.ing.db
        self.carried = {}
        for cat, v in manifest_by_category(db, self.ing.ev_id).items():
            k = scan_key(cat)
            self.carried[k] = {"items": self.carried.get(k, {}).get("items", 0) + v["items"],
                               "bytes": self.carried.get(k, {}).get("bytes", 0) + v["bytes"]}
        for k, v in self.carried.items():
            self.cats.setdefault(k, {"items": 0, "bytes": 0})
            self.cats[k]["items"] += v["items"]
            self.cats[k]["bytes"] += v["bytes"]

    def entry(self, cat: str, size) -> None:
        """A file-system entry added by the walk (ImageIngestor._entry_item)."""
        c = self.cats[cat]
        c["items"] += 1
        self.walk_items += 1
        if size and cat != "ads":
            c["bytes"] += int(size)
            self.walk_bytes += int(size)

    def unallocated(self, size: int) -> None:
        c = self.cats["unallocated"]
        c["items"] += 1
        c["bytes"] += int(size or 0)

    def result(self) -> dict:
        """Carving group = everything the scan counted that the walk did not (carved, file slack and metadata
        carving add to the same file / byte counters)."""
        ing = self.ing
        files = ing.counts.get("files", 0) - self.files0
        byts = ing.bytes_real - self.bytes0
        cv = self.cats["carving"]
        cv["items"] += max(0, files - self.walk_items)
        cv["bytes"] += max(0, byts - self.walk_bytes)
        cats = {k: dict(v) for k, v in self.cats.items() if v["items"] or v["bytes"] or k == "file_system"}
        if "ads" in cats:
            cats["ads"]["bytes"] = None       # measured when the stream is read, not at scan
        return {"version": VERSION, "complete": self.complete, "categories": cats, "carried_over": self.carried}


def job_scan_totals(result) -> dict | None:
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (TypeError, ValueError):
            return None
    st = (result or {}).get("scan_totals") if isinstance(result, dict) else None
    return st if isinstance(st, dict) and isinstance(st.get("categories"), dict) else None
