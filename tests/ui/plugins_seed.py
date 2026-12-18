"""Seed a SYNTHETIC case with the three example plugins for the Plugins UI test (tests/ui/plugins.spec.js).

    ANALYSER_DATA_DIR=<appdata> .venv/bin/python tests/ui/plugins_seed.py <workspace>   -> prints "Plugins-Demo"

Ingests a few synthetic files, installs docs/plugins/examples/* globally, enables the parser, the enricher and the
report plugin for the case and runs the parser + enricher once so the page has results and a run log."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from analyser.core.case import Case  # noqa: E402
from analyser.plugins import runner as R  # noqa: E402
from analyser.plugins import store as S  # noqa: E402

APPLOG = [
    {"time": "2024-03-05T10:15:02Z", "event": "message", "from": "asha", "to": ["bob"], "chat": "c1", "text": "meet at the dock"},
    {"time": 1709633760, "event": "login", "user": "asha", "ip": "192.0.2.10", "device": "Pixel Fict"},
    {"time": "2024-03-05T10:17:00Z", "event": "message", "from": "bob", "to": "asha", "chat": "c1", "text": "ok"},
    {"time": "2024-03-05T10:19:00Z", "event": "message", "from": "asha", "to": ["bob", "carol"], "chat": "g1", "text": "all set"},
]


def main(ws: str) -> str:
    os.makedirs(ws, exist_ok=True)
    for d in os.listdir(ws):
        if d.startswith("Plugins-Demo"):
            shutil.rmtree(os.path.join(ws, d))
    src = tempfile.mkdtemp(prefix="plg_seed_")
    os.makedirs(os.path.join(src, "Phone"))
    with open(os.path.join(src, "Phone", "fict_applog_2024.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(json.dumps(x) for x in APPLOG) + "\n")
    for n, t in (("invoice_march.txt", "synthetic invoice"), ("bank_statement_q1.txt", "synthetic statement"),
                 ("notes.txt", "nothing here")):
        with open(os.path.join(src, "Phone", n), "w", encoding="utf-8") as f:
            f.write(t + "\n")

    def run(*a):
        r = subprocess.run([sys.executable, "-m", "analyser", *a], cwd=ROOT, capture_output=True, text=True, env=os.environ)
        if r.returncode:
            raise SystemExit(r.stderr[-3000:])
        return r.stdout
    cid = run("create-case", "--workspace", ws, "--name", "Plugins Demo").strip().splitlines()[-1]
    run("ingest", "--workspace", ws, "--case", cid, "--path", src, "--custodian", "Asha Fict", "--no-ocr")
    shutil.rmtree(src, ignore_errors=True)
    ex = os.path.join(ROOT, "docs", "plugins", "examples")
    recs = [S.install(os.path.join(ex, n), "global", actor="DC Demo") for n in ("applog-parser", "name-tagger", "top-senders")]
    case = Case(os.path.join(ws, cid + ".case"))
    try:
        for rec in recs:
            case.db.execute("INSERT OR REPLACE INTO plugin_case_state(plugin_key, enabled, package_sha256, version, "
                            "permissions, settings, by_user, at) VALUES (?,?,?,?,?,?,?,?)",
                            (rec["key"], 1, rec["sha256"], rec["version"], json.dumps(rec["permissions"]), "{}",
                             "DC Demo", time.time()))
        case.db.commit()
        for key in ("global:example-applog-parser", "global:example-name-tagger"):
            rec, params = R.resolve(case, key)
            if rec["kind"] == "parser":
                R.run_parser(case, rec, params, "DC Demo", "manual")
            else:
                R.run_enricher(case, rec, params, "DC Demo", "manual")
    finally:
        case.close()
    return cid


if __name__ == "__main__":
    print(main(sys.argv[1]))
