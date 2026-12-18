"""Validate Case Analyser against public forensic reference images (docs/validation/reference-datasets.md).

    python tools/validate_reference.py --list
    python tools/validate_reference.py --dataset dftt-07-ntfs-undelete --image D:\\refdata\\7-undel-ntfs.zip
    python tools/validate_reference.py --dataset dftt-10-ntfs-autodetect --image disk=10-ntfs-disk.dd --image part1=...
    python tools/validate_reference.py --dataset all --download-dir D:\\refdata          # every dataset found there
    python tools/validate_reference.py --dataset dftt-06-fat-undelete --download --download-dir D:\\refdata
    python tools/validate_reference.py --check-definitions                               # lint datasets/*.yaml

--image accepts the image file, the folder it was extracted to, or the downloaded .zip (the image is extracted to a
temporary folder; the original is never modified). Reports (JSON + HTML + PDF) go to --out
(default validation/reports). Exit code 0 when no check FAILED, 1 otherwise, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main(argv=None) -> int:
    from validation.reference import harness as H
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="list the dataset definitions")
    ap.add_argument("--check-definitions", action="store_true", help="validate every dataset definition and exit")
    ap.add_argument("--dataset", help="dataset id (see --list), path to a .yaml definition, or 'all'")
    ap.add_argument("--image", action="append", default=[],
                    help="image file / folder / .zip; KEY=PATH for datasets with several images (repeatable)")
    ap.add_argument("--download", action="store_true", help="download the dataset into --download-dir first")
    ap.add_argument("--download-dir", help="folder with (or for) the downloaded reference data")
    ap.add_argument("--out", default=os.path.join(ROOT, "validation", "reports"))
    ap.add_argument("--examiner", help="name recorded as 'run by'")
    ap.add_argument("--workers", type=int, default=0,
                    help="processing worker processes (default 0 = in-process, deterministic order)")
    ap.add_argument("--formats", default="json,html,pdf")
    ap.add_argument("--force", action="store_true", help="process even if the image hash differs from the published")
    ap.add_argument("--keep", action="store_true", help="keep the temporary case / workspace")
    a = ap.parse_args(argv)

    if a.list or a.check_definitions:
        bad = 0
        for d in H.list_datasets():
            invalid = str(d.get("title") or "").startswith("INVALID")
            bad += invalid
            print(f"{d['id']:34s} {str(d.get('status') or ''):24s} {d['checks']:3d} checks  {d.get('title')}")
        if a.check_definitions:
            print("definitions:", "OK" if not bad else f"{bad} INVALID")
            return 1 if bad else 0
        return 0
    if not a.dataset:
        ap.print_usage()
        print("error: --dataset is required (or --list)", file=sys.stderr)
        return 2

    def progress(phase, msg):
        print(f"[{phase}] {msg}", flush=True)

    formats = tuple(f.strip() for f in a.formats.split(",") if f.strip())
    ids = [d["id"] for d in H.list_datasets()] if a.dataset == "all" else [a.dataset]
    worst = 0
    for ds_id in ids:
        ds = H.load_dataset(ds_id)
        keys = list(ds["images"])
        images, search = {}, []
        for v in a.image:
            k, sep, p = v.partition("=")
            if sep and k in keys:
                images[k] = p
            elif len(keys) == 1:
                images[keys[0]] = v
            else:
                search.append(v)     # folder / zip searched for every image of the dataset
        if a.dataset == "all":
            if ds.get("status") == "answer-key-pending":
                print(f"[skip] {ds_id}: answer key not transcribed yet (run it by name)")
                continue
            dirs = search + ([a.download_dir] if a.download_dir else [])
            if not all(H.locate_image(spec, images.get(k), dirs + ([os.path.join(ROOT, spec["repo_dir"])]
                                                                    if spec.get("repo_dir") else []))
                       for k, spec in ds["images"].items()):
                print(f"[skip] {ds_id}: image not found locally")
                continue
        rep = H.run(ds, images, out_dir=os.path.abspath(a.out), search_dirs=search, download_dir=a.download_dir,
                    do_download=a.download, workers=a.workers, examiner=a.examiner, keep=a.keep, force=a.force,
                    formats=formats, progress=progress)
        print()
        print(H.markdown_summary(rep))
        for f in rep.get("files", []):
            print(f"  {f['path']}  sha256 {f['sha256']}")
        if rep["summary"]["counts"].get("FAIL"):
            worst = 1
    return worst


if __name__ == "__main__":
    sys.exit(main())
