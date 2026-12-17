"""`CaseProcessor.exe --self-test [OUT.json]` - verifies a (frozen) build without a window: bundled tools are
found, and a tiny ingest runs through the real worker pool (multiprocessing children of the frozen exe).
build.bat runs it after PyInstaller; exit code 0 = healthy."""
from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
import zipfile

from analyser import runtime


def _sample_evidence(root: str):
    os.makedirs(os.path.join(root, "Docs"), exist_ok=True)
    with open(os.path.join(root, "Docs", "note.txt"), "w", encoding="utf-8") as f:
        f.write("Self-test note. Contact alice@example.test about invoice INV-2024-001.\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("inner/readme.txt", "nested member for the self-test\n")
        z.writestr("inner/data.csv", "name,amount\nalpha,10\nbeta,20\n")
    with open(os.path.join(root, "Docs", "bundle.zip"), "wb") as f:
        f.write(buf.getvalue())


def run(out_path: str | None = None) -> int:
    report: dict = {"ok": False, "frozen": runtime.is_frozen(), "executable": sys.executable,
                    "app_dir": runtime.app_dir(), "tools_env": {k: os.environ.get(k) for k in
                                                                ("ANALYSER_TESSERACT", "TESSDATA_PREFIX", "ANALYSER_7Z")}}
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="ca-selftest-")
    try:
        try:
            from analyser.extract.ocr import capabilities
            report["ocr"] = capabilities()
        except Exception as e:  # noqa: BLE001
            report["ocr"] = {"error": str(e)}
        try:
            from analyser.api.routes.system import _archives
            arch = _archives()
            arch.pop("tools", None)
            report["archives"] = arch
        except Exception as e:  # noqa: BLE001
            report["archives"] = {"error": str(e)}
        try:
            importlib.import_module("webview")          # the window component is bundled
            report["webview"] = True
        except Exception as e:  # noqa: BLE001
            report["webview"] = f"missing: {e}"

        from analyser.core.case import Case
        from analyser.ingest import add_evidence, run_job
        ev_dir = os.path.join(tmp, "evidence")
        _sample_evidence(ev_dir)
        case = Case.create(os.path.join(tmp, "cases"), "Self Test", "", "self-test")
        path = case.path
        _, job = add_evidence(case, ev_dir, "Sample", None, {"workers": 2}, "self-test")
        case.close()
        run_job(path, job)
        case = Case(path, readonly=True)
        try:
            j = case.db.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
            n = case.db.execute("SELECT COUNT(*) FROM items WHERE is_dir=0").fetchone()[0]
            nested = case.db.execute("SELECT COUNT(*) FROM items WHERE archive_depth >= 1").fetchone()[0]
            hits = case.db.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'invoice'").fetchone()[0]
        finally:
            case.close()
        report["ingest"] = {"status": j["status"], "message": j["message"], "files": n, "nested": nested,
                            "search_hits": hits}
        report["ok"] = j["status"] == "done" and nested >= 2 and hits >= 1 and report["webview"] is True
    except Exception as e:  # noqa: BLE001
        report["error"] = f"{type(e).__name__}: {e}"
        report["traceback"] = traceback.format_exc()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report["seconds"] = round(time.time() - t0, 1)
    text = json.dumps(report, indent=2, default=str)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        print(text)
    except Exception:  # noqa: BLE001
        pass
    return 0 if report["ok"] else 1
