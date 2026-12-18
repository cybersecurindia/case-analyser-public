"""Single source of the tool version (docs/RELEASE.md).

    __version__      semantic version of this source tree (MAJOR.MINOR.PATCH[-PRERELEASE]); bumped only by the
                     release procedure in docs/RELEASE.md, together with the git tag v<__version__>.
    build_info()     {"version", "git_sha", "git_dirty", "build_date", "source"} - see build_info() for where the
                     build identifiers come from (environment, git checkout, _build_info.json, installer source.json).
    TOOL_VERSION     "<__version__>" or "<__version__>+<git_sha>" when the commit is known (semver build metadata).
                     This is the string printed in the UI, reports, manifests and audit rows.

Nothing here makes a network call; the git probe is a local `git rev-parse` with a short timeout and is cached.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from functools import lru_cache

__version__ = "1.0.0"
TOOL_NAME = "Case Analyser"

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
BUILD_INFO_FILE = os.path.join(_HERE, "_build_info.json")


def _git(*args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", _ROOT, *args], capture_output=True, text=True, timeout=3,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=1)
def build_info() -> dict:
    """Build identifiers, first match wins:
    1. environment CA_BUILD_SHA / CA_BUILD_DATE (set by a build pipeline)
    2. a git checkout of the source (.git present): live `git rev-parse`, dirty flag, commit date
    3. analyser/core/_build_info.json (written by a release build, e.g. for a frozen PyInstaller build)
    4. source.json in the installation folder (written by windows/install.ps1 / update.ps1: the commit installed)
    5. unknown"""
    info = {"version": __version__, "git_sha": "", "git_dirty": None, "build_date": "", "source": "unknown"}
    frozen = bool(getattr(__import__("sys"), "frozen", False))
    if os.environ.get("CA_BUILD_SHA"):
        d = os.environ.get("CA_BUILD_DIRTY")
        info.update(git_sha=os.environ["CA_BUILD_SHA"], build_date=os.environ.get("CA_BUILD_DATE", ""),
                    git_dirty=None if d is None else d == "1", source=os.environ.get("CA_BUILD_SOURCE", "environment"))
    elif not frozen and os.path.isdir(os.path.join(_ROOT, ".git")) and _git("rev-parse", "--short=7", "HEAD"):
        info.update(git_sha=_git("rev-parse", "--short=7", "HEAD"), source="git checkout",
                    git_dirty=bool(_git("status", "--porcelain", "--untracked-files=no")),
                    build_date=_git("log", "-1", "--format=%cI", "HEAD"))
    elif _json(BUILD_INFO_FILE):
        b = _json(BUILD_INFO_FILE)
        info.update({k: b[k] for k in ("git_sha", "git_dirty", "build_date", "tag") if k in b})
        info["source"] = "build-info"
    elif _json(os.path.join(_ROOT, "source.json")):
        s = _json(os.path.join(_ROOT, "source.json"))
        info.update(git_sha=str(s.get("sha") or "")[:7], build_date=str(s.get("installed_at") or ""),
                    source=f"installer ({s.get('mode') or '?'} install of {s.get('ref') or '?'})")
    if info["git_sha"]:
        info["git_sha"] = str(info["git_sha"])[:12]
        if not os.environ.get("CA_BUILD_SHA"):     # child processes (ingest jobs, workers) skip the git probe
            os.environ.update(CA_BUILD_SHA=info["git_sha"], CA_BUILD_DATE=str(info["build_date"] or ""),
                              CA_BUILD_SOURCE=str(info["source"]))
            if info["git_dirty"] is not None:
                os.environ["CA_BUILD_DIRTY"] = "1" if info["git_dirty"] else "0"
    return info


def full_version() -> str:
    b = build_info()
    if not b["git_sha"]:
        return __version__
    return f"{__version__}+{b['git_sha']}{'.dirty' if b.get('git_dirty') else ''}"


def describe() -> dict:
    """Everything the UI About box / reports show about this build."""
    b = dict(build_info())
    b.update(tool=TOOL_NAME, full_version=full_version(), semver=__version__, queried_at=time.time())
    return b


TOOL_VERSION = full_version()
