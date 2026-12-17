"""CLI: python -m analyser <command> ...

  serve       --workspace DIR [--host 127.0.0.1] [--port 8765]
  create-case --workspace DIR --name NAME [--examiner X] [--description D]
  ingest      --workspace DIR --case ID --path FOLDER [--label L] [--custodian C] [--no-natives] [--password P ...]
  ingest-job  --case CASE_PATH --job JOB_ID          (internal: used by the API)
  demo-data   --out DIR [--scale N]
  processor   [CASE] [--debug]                       desktop app Case Processor (pywebview window)
  examiner    [CASE] [--debug]                       desktop app Case Examiner

Internal form used by frozen builds (analyser/runtime.py): --ingest-job CASE_PATH JOB_ID
"""
from __future__ import annotations

import argparse
import os
import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    from analyser import runtime
    code = runtime.run_internal(argv)          # --ingest-job CASE JOB (frozen dispatch form)
    if code is not None:
        return code
    if argv and argv[0] in ("processor", "examiner"):
        runtime.setup_tools_env()
        from analyser.desktop.shell import main as desktop_main
        return desktop_main(argv[0], argv[1:])

    p = argparse.ArgumentParser(prog="analyser")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve")
    s.add_argument("--workspace", default="./cases")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)

    s = sub.add_parser("create-case")
    s.add_argument("--workspace", default="./cases")
    s.add_argument("--name", required=True)
    s.add_argument("--examiner", default="")
    s.add_argument("--description", default="")

    s = sub.add_parser("ingest")
    s.add_argument("--workspace", default="./cases")
    s.add_argument("--case", required=True, help="case id (folder name without .case)")
    s.add_argument("--path", required=True)
    s.add_argument("--label")
    s.add_argument("--custodian")
    s.add_argument("--no-natives", action="store_true")
    s.add_argument("--password", action="append", default=[])
    s.add_argument("--workers", type=int)
    s.add_argument("--no-ocr", action="store_true", help="do not OCR scanned PDFs/TIFFs")
    s.add_argument("--ocr-images", action="store_true", help="also OCR pictures/screenshots")
    s.add_argument("--ocr-langs", help='Tesseract languages, e.g. "eng+hin"')

    s = sub.add_parser("ingest-job")
    s.add_argument("--case", required=True)
    s.add_argument("--job", type=int, required=True)

    s = sub.add_parser("demo-data")
    s.add_argument("--out", default="./demo_data")
    s.add_argument("--scale", type=int, default=1)

    for name, hlp in (("processor", "desktop app: Case Processor"), ("examiner", "desktop app: Case Examiner")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("case", nargs="?")
        s.add_argument("--debug", action="store_true")

    a = p.parse_args(argv)

    if a.cmd == "serve":
        from analyser.api.app import serve
        serve(os.path.abspath(a.workspace), a.host, a.port)
    elif a.cmd == "create-case":
        from analyser.core.case import Case
        c = Case.create(os.path.abspath(a.workspace), a.name, a.description, a.examiner)
        print(c.id)
    elif a.cmd == "ingest":
        from analyser.core.case import CASE_SUFFIX, Case
        from analyser.ingest import add_evidence, run_job
        path = os.path.join(os.path.abspath(a.workspace), a.case + CASE_SUFFIX)
        c = Case(path)
        opts = {"store_natives": not a.no_natives, "passwords": a.password}
        if a.workers:
            opts["workers"] = a.workers
        opts["ocr"] = not a.no_ocr
        opts["ocr_images"] = a.ocr_images
        if a.ocr_langs:
            opts["ocr_langs"] = a.ocr_langs
        ev, job = add_evidence(c, os.path.abspath(a.path), a.label or os.path.basename(os.path.abspath(a.path)),
                               a.custodian, opts, actor=os.environ.get("USERNAME") or os.environ.get("USER"))
        c.close()
        run_job(path, job)
    elif a.cmd == "ingest-job":
        # started windowless (pythonw / desktop app): never write to a None stdout
        runtime.ensure_stdio(os.path.join(a.case, "logs", f"ingest-{a.job}.log"))
        from analyser.ingest import run_job
        run_job(a.case, a.job)
    elif a.cmd == "demo-data":
        from demo.make_demo_data import generate
        generate(os.path.abspath(a.out), a.scale)


if __name__ == "__main__":
    from analyser import runtime as _rt
    _rt.freeze_support()
    _code = main()
    if sys.argv[1:2] in (["processor"], ["examiner"]):
        _rt.exit_process(_code, hard=True)     # a GUI toolkit thread must not keep the process alive
    sys.exit(_code)
