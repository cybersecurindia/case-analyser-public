"""Manifest of a data export: manifest.csv (UTF-8 with BOM), manifest.json and manifest.xlsx at the export root,
one row per planned entry (exported, manifest-only, skipped, failed) plus one row per file written by the app-data /
database-record renderers, and export_log.txt.

manifest.csv and manifest.json are deterministic: the same case and request give the same content (no run times
in them; those are in export_log.txt). The SHA-256 of manifest.csv is "the manifest SHA-256" recorded in the audit
trail (data_export.done) and in the history.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from datetime import datetime, timezone

COLUMNS = [
    ("seq", "Seq"), ("entry_type", "Entry type"), ("status", "Planned status"), ("result", "Result"),
    ("export_path", "Export path"), ("item_id", "Item ID"), ("original_vpath", "Original path (virtual)"),
    ("evidence", "Evidence"), ("item_class", "Item class"), ("group", "Group"), ("category", "Category"),
    ("detected_type", "Detected type"), ("deleted_status", "Deleted status"),
    ("overwritten_ranges", "Overwritten ranges [offset, length]"), ("reason", "Reason / note"),
    ("size", "Size"), ("exported_bytes", "Exported bytes"), ("md5", "MD5 (case)"), ("sha1", "SHA-1 (case)"),
    ("sha256", "SHA-256 (case)"), ("exported_sha256", "SHA-256 (exported)"), ("exported_md5", "MD5 (exported)"),
    ("hash_check", "Hash check"), ("created_utc", "Created (UTC)"), ("modified_utc", "Modified (UTC)"),
    ("accessed_utc", "Accessed (UTC)"), ("modified_local", "Modified (local)"), ("carve_offset", "Carve offset"),
    ("carve_sector", "Carve sector"), ("carve_method", "Carve method"), ("carve_complete", "Carve complete"),
    ("carve_fragments", "Carve fragments"), ("duplicate_of", "Duplicate of"), ("volume", "ZIP volume"),
]
KEYS = [k for k, _ in COLUMNS]
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _utc(t) -> str:
    if t is None or t == "":
        return ""
    try:
        return datetime.fromtimestamp(float(t), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError, TypeError):
        return ""


def _local(t, tz) -> str:
    if t is None or t == "" or tz is None:
        return ""
    try:
        d = datetime.fromtimestamp(float(t), tz)
        return d.strftime("%Y-%m-%d %H:%M:%S %z")
    except (ValueError, OverflowError, OSError, TypeError):
        return ""


def zone(name: str | None):
    if not name or name.upper() == "UTC":
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return timezone.utc


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True, ensure_ascii=False)
    s = str(v)
    if s.startswith(_FORMULA) and not s.lstrip("+-").replace(".", "", 1).isdigit():
        return "'" + s
    return s


def entry_row(e: dict, r: dict | None, tz, prefix_volume: dict | None = None) -> dict:
    """Manifest row from a state 'entries' row (+ its 'results' row)."""
    r = r or {}
    carve = json.loads(e["carve"]) if e.get("carve") else None
    kind = {"file": "file", "dir": "folder", "app_data": "app data (renderer job)",
            "db_records": "deleted database records (renderer job)"}.get(e["kind"], e["kind"])
    result = r.get("result") or ("not exported" if e["status"] == "export" else
                                 "manifest only" if e["status"] == "manifest_only" else "skipped")
    return {
        "seq": e["seq"], "entry_type": kind, "status": e["status"], "result": result,
        "export_path": e["rel"] or "", "item_id": e["item_id"], "original_vpath": e["vpath"],
        "evidence": e["evidence"], "item_class": e["ikind"], "group": e["grp"], "category": e["category"],
        "detected_type": e["dtype"], "deleted_status": e["dstatus"],
        "overwritten_ranges": e["ranges"] if e.get("dstatus") in ("partially_overwritten", "overwritten") else None,
        "reason": "; ".join(x for x in (e["reason"], r.get("note")) if x) or None,
        "size": e["size"], "exported_bytes": r.get("bytes"), "md5": e["md5"], "sha1": e["sha1"],
        "sha256": e["sha256"], "exported_sha256": r.get("out_sha256"), "exported_md5": r.get("out_md5"),
        "hash_check": r.get("verified"), "created_utc": _utc(e["ctime"]), "modified_utc": _utc(e["mtime"]),
        "accessed_utc": _utc(e["atime"]), "modified_local": _local(e["mtime"], tz),
        "carve_offset": (carve or {}).get("source_offset"), "carve_sector": (carve or {}).get("sector"),
        "carve_method": (carve or {}).get("method") or (carve or {}).get("validation"),
        "carve_complete": None if carve is None else bool(carve.get("complete")),
        "carve_fragments": json.dumps(carve.get("runs")) if carve and carve.get("runs") else None,
        "duplicate_of": e["dup_of"], "volume": r.get("volume_name"),
    }


def extra_row(x: dict) -> dict:
    return {"seq": f"{x['seq']}.{x['n']}", "entry_type": x["kind"], "status": "export",
            "result": x.get("result") or "exported", "export_path": x["rel"], "item_id": x.get("item_id"),
            "original_vpath": x.get("vpath"), "reason": x.get("note"), "exported_bytes": x.get("bytes"),
            "exported_sha256": x.get("sha256"), "sha256": x.get("case_sha256"), "hash_check": x.get("verified"),
            "group": x.get("section"), "volume": x.get("volume_name")}


class ManifestWriter:
    def __init__(self, root: str, header: dict, xlsx: bool = True):
        self.root = root
        self.header = header
        self.csv_path = os.path.join(root, "manifest.csv")
        self.json_path = os.path.join(root, "manifest.json")
        self.xlsx_path = os.path.join(root, "manifest.xlsx")
        self.fc = open(self.csv_path, "w", encoding="utf-8-sig", newline="")
        self.w = csv.writer(self.fc)
        self.w.writerow([lab for _, lab in COLUMNS])
        self.fj = open(self.json_path, "w", encoding="utf-8", newline="\n")
        self.fj.write(json.dumps(header, sort_keys=True, ensure_ascii=False, indent=1)[:-2] + ',\n "entries": [\n')
        self.first = True
        self.n = 0
        self.wb = self.ws = None
        if xlsx:
            try:
                from openpyxl import Workbook
                self.wb = Workbook(write_only=True)
                self.ws = self.wb.create_sheet("Manifest")
                self.ws.append([lab for _, lab in COLUMNS])
            except Exception:  # noqa: BLE001
                self.wb = None

    def add(self, row: dict):
        vals = [row.get(k) for k in KEYS]
        self.w.writerow([_cell(v) for v in vals])
        self.fj.write(("" if self.first else ",\n") + "  " + json.dumps({k: row.get(k) for k in KEYS},
                                                                       ensure_ascii=False, sort_keys=False))
        self.first = False
        self.n += 1
        if self.ws is not None:
            if self.n <= 1_048_000:
                self.ws.append([_cell(v) if isinstance(v, str) else v if not isinstance(v, (dict, list))
                                else json.dumps(v) for v in vals])

    def close(self, info_rows: list[tuple[str, str]]) -> dict:
        self.fc.close()
        self.fj.write("\n ]\n}\n")
        self.fj.close()
        out = {"manifest_csv": "manifest.csv", "manifest_sha256": _sha(self.csv_path),
               "manifest_json_sha256": _sha(self.json_path), "rows": self.n}
        if self.wb is not None:
            try:
                ws = self.wb.create_sheet("Source & integrity")
                for k, v in info_rows + [("manifest.csv SHA-256", out["manifest_sha256"]),
                                         ("manifest.json SHA-256", out["manifest_json_sha256"]),
                                         ("Rows", str(self.n)),
                                         ("Note", "Rows beyond 1,048,000 are only in manifest.csv / manifest.json"
                                          if self.n > 1_048_000 else "")]:
                    ws.append([k, _cell(v)])
                self.wb.save(self.xlsx_path)
                out["manifest_xlsx_sha256"] = _sha(self.xlsx_path)
            except Exception as e:  # noqa: BLE001
                out["xlsx_error"] = f"{type(e).__name__}: {e}"
        return out


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_log(path: str, header_lines: list[str], log_rows) -> None:
    buf = io.StringIO()
    for line in header_lines:
        buf.write(line + "\n")
    buf.write("\n--- log ---\n")
    for at, level, msg in log_rows:
        buf.write(f"{_utc(at)}  {level.upper():5s}  {msg}\n")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(buf.getvalue())
