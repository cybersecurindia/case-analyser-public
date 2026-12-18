"""Installed plugin packages.

  global  <data_dir>/plugins/<id>/      available to every case on this computer (enable per case)
  case    <case folder>/plugins/<id>/   travels with the case; available to that case only

Each installed package folder holds an install record ``.install.json`` (package SHA-256, file list, who / when,
source file name). The record is not part of the package hash. Every load re-hashes the package: a package whose
files changed after installation is reported as TAMPERED and never runs. Global installs / removals are appended to
``<data_dir>/plugins/audit.jsonl``; case installs are written to the case audit trail by the API.

A plugin is addressed as ``<scope>:<id>`` (``global:acme-applog``, ``case:my-tagger``).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import tempfile
import threading
import time

from . import manifest as M

SCOPES = ("global", "case")
AUDIT = "audit.jsonl"
_lock = threading.RLock()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def global_dir(create: bool = True) -> str:
    from analyser.runtime import data_dir
    d = os.path.join(data_dir(create), "plugins")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def case_dir(case_path: str, create: bool = False) -> str:
    d = os.path.join(case_path, "plugins")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def scope_dir(scope: str, case_path: str | None, create: bool = False) -> str:
    if scope == "global":
        return global_dir(create)
    if scope == "case":
        if not case_path:
            raise M.PackageError("case scope needs a case")
        return case_dir(case_path, create)
    raise M.PackageError(f"unknown scope {scope!r} (global | case)")


def audit_global(action: str, actor: str | None, **detail) -> None:
    rec = {"at": now_iso(), "actor": actor, "action": action, **detail}
    with _lock:
        with open(os.path.join(global_dir(), AUDIT), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")


def read_global_audit(limit: int = 500) -> list[dict]:
    p = os.path.join(global_dir(False), AUDIT)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        lines = f.readlines()[-limit:]
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


# ----------------------------------------------------------------------------------------- loading
def _read_manifest(root: str) -> dict:
    try:
        with open(os.path.join(root, M.MANIFEST), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise M.PackageError(f"plugin.json cannot be read: {e}") from None


def load(scope: str, root: str, verify: bool = True) -> dict:
    """Record of one installed package (never raises: problems are reported in ``error`` / ``tampered``)."""
    pid = os.path.basename(root.rstrip("/\\"))
    rec: dict = {"key": f"{scope}:{pid}", "scope": scope, "id": pid, "dir": root, "valid": False, "error": None,
                 "tampered": False}
    try:
        with open(os.path.join(root, M.INSTALL_RECORD), encoding="utf-8") as f:
            inst = json.load(f)
    except (OSError, ValueError):
        inst = {}
    rec["install"] = {k: inst.get(k) for k in ("sha256", "installed_at", "installed_by", "source_name", "files")}
    rec["sha256"] = inst.get("sha256")
    try:
        man, errs, warns = M.validate(_read_manifest(root))
        rec.update(manifest=man, name=man.get("name"), version=man.get("version"), kind=man.get("kind"),
                   author=man.get("author"), description=man.get("description"),
                   permissions=man.get("permissions"), warnings=warns)
        if man.get("id") and man["id"] != pid:
            errs = errs + [f"plugin.json id {man['id']!r} does not match the install folder {pid!r}"]
        if errs:
            rec["error"] = "; ".join(errs)
            return rec
        if verify:
            sha, _files = M.package_sha256(root)
            if not inst.get("sha256"):
                rec["error"] = "install record missing - reinstall the plugin"
                return rec
            if sha != inst.get("sha256"):
                rec["tampered"] = True
                rec["current_sha256"] = sha
                rec["error"] = ("package files changed after installation (SHA-256 differs from the install record) - "
                                "the plugin will not run; reinstall it if the change is intended")
                return rec
        rec["valid"] = True
    except M.PackageError as e:
        rec["error"] = str(e)
    except OSError as e:
        rec["error"] = f"cannot read the package: {e}"
    return rec


def list_scope(scope: str, case_path: str | None = None, verify: bool = True) -> list[dict]:
    try:
        d = scope_dir(scope, case_path)
    except M.PackageError:
        return []
    if not os.path.isdir(d):
        return []
    out = []
    for name in sorted(os.listdir(d)):
        p = os.path.join(d, name)
        if os.path.isdir(p) and M.ID_RE.match(name) and not name.startswith("."):
            out.append(load(scope, p, verify))
    return out


def list_all(case_path: str | None = None, verify: bool = True) -> list[dict]:
    return list_scope("global", None, verify) + (list_scope("case", case_path, verify) if case_path else [])


def get(key: str, case_path: str | None = None, verify: bool = True) -> dict | None:
    scope, _, pid = (key or "").partition(":")
    if scope not in SCOPES or not M.ID_RE.match(pid or ""):
        return None
    try:
        p = os.path.join(scope_dir(scope, case_path), pid)
    except M.PackageError:
        return None
    if not os.path.isdir(p):
        return None
    return load(scope, p, verify)


# ----------------------------------------------------------------------------------------- install
def stage(src: str, tmp_root: str) -> str:
    """Copy / extract ``src`` (folder or .zip) into a fresh staging folder; returns the package root inside it."""
    staged = tempfile.mkdtemp(prefix="stage_", dir=tmp_root)
    if os.path.isdir(src):
        files = M.package_files(src)
        for rel, p in files:
            dst = os.path.join(staged, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(p, dst)
    elif os.path.isfile(src):
        M.safe_extract(src, staged)
    else:
        raise M.PackageError(f"not found: {src}")
    return M.find_root(staged)


def inspect(src: str) -> dict:
    """Validate a package WITHOUT installing it (permissions preview before install)."""
    tmp = tempfile.mkdtemp(prefix="ca_plg_inspect_")
    try:
        root = stage(src, tmp)
        man, errs, warns = M.validate(_read_manifest(root))
        if not errs:
            errs += M.check_sources(root, man["entry"])
        sha, files = M.package_sha256(root)
        return {"manifest": man, "errors": errs, "warnings": warns, "sha256": sha, "files": files}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install(src: str, scope: str, case_path: str | None = None, actor: str | None = None,
            source_name: str | None = None, expect_sha256: str | None = None) -> dict:
    """Install (or upgrade) a package. Raises PackageError with the reasons when it is not acceptable.
    ``expect_sha256``: refuse unless the package hashes to this value (the examiner confirmed what they saw)."""
    base = scope_dir(scope, case_path, create=True)
    tmp = tempfile.mkdtemp(prefix=".staging_", dir=base)
    try:
        root = stage(src, tmp)
        man, errs, warns = M.validate(_read_manifest(root))
        if not errs:
            errs += M.check_sources(root, man["entry"])
        if errs:
            raise M.PackageError("; ".join(errs))
        sha, files = M.package_sha256(root)
        if expect_sha256 and expect_sha256.lower() != sha:
            raise M.PackageError(f"package SHA-256 is {sha}, not the confirmed {expect_sha256} - nothing installed")
        dst = os.path.join(base, man["id"])
        with _lock:
            prev = load(scope, dst, verify=False) if os.path.isdir(dst) else None
            rec = {"sha256": sha, "files": files, "installed_at": now_iso(), "installed_by": actor,
                   "source_name": source_name or os.path.basename(src.rstrip("/\\")), "id": man["id"],
                   "version": man["version"], "kind": man["kind"]}
            with open(os.path.join(root, M.INSTALL_RECORD), "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, indent=1, sort_keys=True)
            old = None
            if os.path.isdir(dst):
                old = os.path.join(base, f".old-{man['id']}-{int(time.time() * 1000)}")
                os.replace(dst, old)
            try:
                os.replace(root, dst)
            except OSError:
                if old:
                    os.replace(old, dst)
                raise
            if old:
                shutil.rmtree(old, ignore_errors=True)
        replaced = {"version": prev.get("version"), "sha256": prev.get("sha256")} if prev else None
        if scope == "global":
            audit_global("install", actor, id=man["id"], version=man["version"], sha256=sha, kind=man["kind"],
                         permissions=man["permissions"], source_name=rec["source_name"], replaced=replaced)
        out = load(scope, dst)
        out["replaced"] = replaced
        out["warnings"] = warns
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def uninstall(key: str, case_path: str | None = None, actor: str | None = None) -> dict:
    rec = get(key, case_path, verify=False)
    if rec is None:
        raise KeyError(key)
    with _lock:
        gone = os.path.join(os.path.dirname(rec["dir"]), f".removed-{rec['id']}-{int(time.time() * 1000)}")
        os.replace(rec["dir"], gone)
        shutil.rmtree(gone, ignore_errors=True)
    if rec["scope"] == "global":
        audit_global("uninstall", actor, id=rec["id"], version=rec.get("version"), sha256=rec.get("sha256"))
    return rec
